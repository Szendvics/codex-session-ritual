[CmdletBinding()]
param(
    [string]$Distro = $(if ($env:CODEX_SESSIONS_DISTRO) { $env:CODEX_SESSIONS_DISTRO } else { 'Ubuntu' }),
    [switch]$Docker,
    [switch]$Apply
)

. (Join-Path $PSScriptRoot 'WslStorage.ps1')

function Invoke-MaintenanceCommand {
    param([string]$Program, [string[]]$Arguments)

    & $Program @Arguments | Write-Host
    if ($LASTEXITCODE -ne 0) { throw "$Program $($Arguments -join ' ') failed with exit code $LASTEXITCODE." }
}

function Test-DockerDesktopRunning {
    return [bool](Get-Process -Name 'Docker Desktop', 'com.docker.backend' -ErrorAction SilentlyContinue)
}

$targets = @(Get-WslStorageTargets -Distro $Distro -Docker:$Docker)
$before = @($targets | ForEach-Object { Get-WslVhdUsage -Path $_ })
if (-not $Apply) {
    $impact = if ($Docker) { 'Stop Docker Desktop if running and shut down WSL' } else { "Terminate WSL distribution $Distro" }
    [ordered]@{ Would = $impact; Disks = $before } | ConvertTo-Json -Depth 5
    return
}

$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run -Apply from an elevated Windows PowerShell.'
}
if ($PSScriptRoot -notmatch '^[A-Z]:\\') { throw 'Run a copy stored on a local Windows drive.' }
Set-Location -LiteralPath $PSScriptRoot
Get-Command Get-VHD, Mount-VHD, Optimize-VHD, Dismount-VHD -ErrorAction Stop | Out-Null
$wsl = (Get-Command wsl.exe).Source
$dockerWasRunning = $Docker -and (Test-DockerDesktopRunning)
if ($dockerWasRunning) {
    $dockerCli = (Get-Command docker.exe).Source
    & $dockerCli desktop stop --help | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Docker Desktop CLI is required.' }
}

$ritual = Join-Path $env:LOCALAPPDATA 'codex-sessions'
$receiptDir = Join-Path $ritual ('maintenance\' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $receiptDir | Out-Null
$receipt = Join-Path $receiptDir 'compaction-result.json'
$stateLock = $null
$result = [ordered]@{
    Status = 'starting'
    Started = (Get-Date).ToString('o')
    Finished = $null
    HostFreeBytesBefore = Get-WslHostFreeBytes -Paths $targets
    HostFreeBytesAfter = $null
    Before = $before
    Compacted = @()
    After = @()
    Error = $null
}
Start-Transcript -LiteralPath (Join-Path $receiptDir 'compaction.log') | Out-Null
try {
    $lockPath = Join-Path $ritual 'sessions.lock'
    # Hold the same byte lock as saveSessions and its autosaver.
    $stateLock = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'ReadWrite')
    $stateLock.Lock(0, 1)
    $running = @(& $wsl --list --running --quiet | ForEach-Object { ($_ -replace '\x00', '').Trim() })
    if ($LASTEXITCODE -ne 0) { throw 'Unable to read running WSL distributions.' }
    $distroWasRunning = $running -ccontains $Distro
    if ($Docker) {
        $others = @($running | Where-Object { $_ -and $_ -cne $Distro -and $_ -cne 'docker-desktop' })
        if ($others) { throw "Stop the other WSL distributions before combined compaction: $($others -join ', ')" }
    }
    $result.Status = 'trimming'
    Invoke-MaintenanceCommand $wsl @('--distribution', $Distro, '--user', 'root', '--cd', '/',
        '--exec', '/usr/sbin/fstrim', '-v', '/')
    if ($dockerWasRunning) {
        Invoke-MaintenanceCommand $wsl @('--distribution', 'docker-desktop', '--user', 'root', '--cd', '/',
            '--exec', '/sbin/fstrim', '-v', '/mnt/docker-desktop-disk')
        # A synchronous Desktop stop can wait on live Ubuntu terminals.
        Invoke-MaintenanceCommand $dockerCli @('desktop', 'stop', '--detach')
    }
    if ($Docker) {
        Invoke-MaintenanceCommand $wsl @('--shutdown')
        $deadline = (Get-Date).AddSeconds(60)
        while (Test-DockerDesktopRunning) {
            if ((Get-Date) -ge $deadline) { throw 'Docker Desktop still running after WSL shutdown.' }
            Start-Sleep -Seconds 1
        }
    } else {
        Invoke-MaintenanceCommand $wsl @('--terminate', $Distro)
    }

    $result.Status = 'compacting'
    foreach ($path in $targets) {
        $vhd = Get-VHD -Path $path
        if ($vhd.Attached -or $vhd.VhdType -ne 'Dynamic') {
            throw "VHDX must be detached and dynamic: $path"
        }
        Mount-VHD -Path $path -ReadOnly -NoDriveLetter
        try {
            Optimize-VHD -Path $path -Mode Full
        } finally {
            Dismount-VHD -Path $path
        }
        $result.Compacted += $path
        $result.After += Get-WslVhdUsage -Path $path
        $result | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $receipt -Encoding UTF8
    }

    $result.Status = 'restarting'
    if ($distroWasRunning) {
        Invoke-MaintenanceCommand $wsl @('--distribution', $Distro, '--cd', '/', '--exec', '/bin/true')
    }
    if ($dockerWasRunning) {
        Invoke-MaintenanceCommand $dockerCli @('desktop', 'start', '--timeout', '120')
    }
    $result.Status = 'completed'
} catch {
    $result.Error = $_.Exception.Message
    $result.Status = 'failed'
    throw
} finally {
    if ($stateLock) { $stateLock.Dispose() }
    $result.Finished = (Get-Date).ToString('o')
    $result.HostFreeBytesAfter = Get-WslHostFreeBytes -Paths $targets
    $result | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $receipt -Encoding UTF8
    Write-Host "Result: $receipt"
    Stop-Transcript | Out-Null
}
