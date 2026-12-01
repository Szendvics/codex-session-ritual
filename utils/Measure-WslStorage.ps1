[CmdletBinding()]
param(
    [string]$Distro = $(if ($env:CODEX_SESSIONS_DISTRO) { $env:CODEX_SESSIONS_DISTRO } else { 'Ubuntu' }),
    [switch]$Docker
)

. (Join-Path $PSScriptRoot 'WslStorage.ps1')
$targets = @(Get-WslStorageTargets -Distro $Distro -Docker:$Docker)
[ordered]@{
    MeasuredAt = (Get-Date).ToString('o')
    Distribution = $Distro
    HostFreeBytes = Get-WslHostFreeBytes -Paths $targets
    Disks = @($targets | ForEach-Object { Get-WslVhdUsage -Path $_ })
} | ConvertTo-Json -Depth 5
