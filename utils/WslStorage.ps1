$ErrorActionPreference = 'Stop'

function Get-WslStorageTargets {
    param([string]$Distro, [switch]$Docker)

    $registration = @(Get-ChildItem 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss' |
        ForEach-Object { Get-ItemProperty -LiteralPath $_.PSPath } |
        Where-Object { $_.DistributionName -ceq $Distro -and $_.Version -eq 2 })
    if ($registration.Count -ne 1 -or $Distro -like 'docker-desktop*') {
        throw "Choose an installed WSL 2 distribution: $Distro"
    }
    $vhdName = $registration[0].VhdFileName
    if (-not $vhdName) { $vhdName = 'ext4.vhdx' }
    $wslPath = Join-Path ($registration[0].BasePath -replace '^\\\\\?\\', '') $vhdName
    $paths = @($wslPath)
    if ($Docker) {
        $paths += Join-Path $env:LOCALAPPDATA 'Docker\wsl\disk\docker_data.vhdx'
    }
    foreach ($path in $paths) {
        $disk = Get-Item -LiteralPath $path
        if ($disk.PSIsContainer -or $disk.Extension -ine '.vhdx' -or $disk.FullName -notmatch '^[A-Z]:\\') {
            throw "Expected a VHDX on a local Windows drive: $path"
        }
        $disk.FullName
    }
}

function Get-WslVhdUsage {
    param([string]$Path)

    if (-not ('RitualDiskSize' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

public static class RitualDiskSize {
    [DllImport("kernel32.dll")]
    private static extern void SetLastError(uint error);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern uint GetCompressedFileSize(string path, out uint high);

    public static ulong AllocatedBytes(string path) {
        uint high;
        SetLastError(0);
        uint low = GetCompressedFileSize(path, out high);
        int error = Marshal.GetLastWin32Error();
        if (low == UInt32.MaxValue && error != 0) throw new Win32Exception(error);
        return ((ulong)high << 32) | low;
    }
}
'@
    }
    $disk = Get-Item -LiteralPath $Path
    [ordered]@{
        Path = $disk.FullName
        FileBytes = $disk.Length
        AllocatedBytes = [RitualDiskSize]::AllocatedBytes($disk.FullName)
    }
}

function Get-WslHostFreeBytes {
    param([string[]]$Paths)

    $free = [ordered]@{}
    foreach ($path in $Paths) {
        $drive = [IO.Path]::GetPathRoot($path)
        $free[$drive] = [IO.DriveInfo]::new($drive).AvailableFreeSpace
    }
    $free
}
