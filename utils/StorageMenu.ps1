$ErrorActionPreference = 'Stop'

if ($PSScriptRoot -notmatch '^[A-Z]:\\') { throw 'Open Wsl-Storage.bat from the utils directory on a local Windows drive.' }
$distro = if ($env:CODEX_SESSIONS_DISTRO) { $env:CODEX_SESSIONS_DISTRO } else { 'Ubuntu' }
$docker = Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'Docker\wsl\disk\docker_data.vhdx') -PathType Leaf
$measure = Join-Path $PSScriptRoot 'Measure-WslStorage.ps1'
$compact = Join-Path $PSScriptRoot 'Compact-WslStorage.ps1'

function Invoke-WslStorage {
    param([string[]]$StorageArguments)

    & wsl.exe --distribution $distro --cd $PSScriptRoot --exec /usr/bin/python3 -B wsl-storage.py @StorageArguments
    if ($LASTEXITCODE -ne 0) { throw "WSL storage command failed with exit code $LASTEXITCODE." }
}

try {
    & $measure -Distro $distro -Docker:$docker
} catch {
    Write-Warning $_.Exception.Message
}

do {
    Write-Host @'

1  Measure a WSL directory
2  Create a Docker cleanup plan
3  Review or apply a Docker cleanup plan
4  Preview VHDX compaction
5  Compact VHDX files
6  Move a WSL path or send it to Trash
7  Purge one WSL Trash entry
0  Exit
'@
    $choice = Read-Host 'Select'
    try {
        switch ($choice) {
            '1' {
                $directory = Read-Host 'Linux directory to measure'
                if ($directory) { Invoke-WslStorage @('report', '--', $directory) }
            }
            '2' {
                $plan = @(Invoke-WslStorage @('docker-plan', '--days', '14'))
                $folder = Join-Path $env:LOCALAPPDATA 'codex-sessions\maintenance'
                New-Item -ItemType Directory -Path $folder -Force | Out-Null
                $file = Join-Path $folder ('docker-cleanup-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '.json')
                [IO.File]::WriteAllLines($file, [string[]]$plan, [Text.UTF8Encoding]::new($false))
                Write-Host "Review the plan at $file"
            }
            '3' {
                $file = (Read-Host 'Windows path of your reviewed cleanup plan').Trim().Trim('"')
                if (-not $file) { break }
                $file = (Get-Item -LiteralPath $file).FullName
                $planHash = (Get-FileHash -LiteralPath $file).Hash
                $linuxFile = & wsl.exe --distribution $distro --exec /usr/bin/wslpath -a $file
                if ($LASTEXITCODE -ne 0) { throw 'Could not open the plan from WSL.' }
                Invoke-WslStorage @('docker-cleanup', $linuxFile)
                if ((Read-Host 'Type DELETE to apply these IDs') -ceq 'DELETE') {
                    if ((Get-FileHash -LiteralPath $file).Hash -ne $planHash) { throw 'The plan changed. Preview it again.' }
                    Invoke-WslStorage @('docker-cleanup', $linuxFile, '--apply')
                }
            }
            '4' { & $compact -Distro $distro -Docker:$docker }
            '5' {
                & $compact -Distro $distro -Docker:$docker
                Write-Host 'Finish active work and save sessions with saveSessions --kill before proceeding.'
                if ((Read-Host 'Type COMPACT when ready to stop the displayed services') -cne 'COMPACT') { break }
                $launch = @('-NoLogo', '-NoProfile', '-NoExit')
                if (-not (Get-ExecutionPolicy -List | Where-Object {
                    $_.Scope -ne 'Process' -and $_.ExecutionPolicy -ne 'Undefined'
                })) {
                    $launch += @('-ExecutionPolicy', 'RemoteSigned')
                }
                $launch += @('-File', ('"{0}"' -f $compact), '-Apply', '-Distro', ('"{0}"' -f $distro))
                if ($docker) { $launch += '-Docker' }
                Start-Process -FilePath (Get-Command powershell.exe).Source -Verb RunAs -ArgumentList $launch
            }
            '6' {
                $source = Read-Host 'Absolute Linux source path'
                if (-not $source.StartsWith('/')) { break }
                $destination = Read-Host 'Absolute Linux destination, or Enter for Trash'
                if ($destination -and -not $destination.StartsWith('/')) { break }
                $paths = @($source)
                if ($destination) { $paths += $destination }
                Invoke-WslStorage (@('organize', '--') + $paths)
                if ((Read-Host 'Type MOVE to apply') -ceq 'MOVE') {
                    Invoke-WslStorage (@('organize', '--apply', '--') + $paths)
                }
            }
            '7' {
                $entry = Read-Host 'Exact entry name in WSL Trash'
                if (-not $entry) { break }
                Invoke-WslStorage @('purge-trash', '--', $entry)
                if ((Read-Host 'Type DELETE to permanently remove this entry') -ceq 'DELETE') {
                    Invoke-WslStorage @('purge-trash', '--apply', '--', $entry)
                }
            }
        }
    } catch {
        Write-Warning $_.Exception.Message
    }
} while ($choice -and $choice -ne '0')
