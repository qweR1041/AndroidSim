<#
.SYNOPSIS
    Optimize Windows 11 host performance for AndroidSim:
    1. Exclude AndroidSim runtime/sdk virtual disk folders from Windows Defender real-time scanning
       (eliminates severe userdata-qemu.img disk I/O stutter).
    2. Pin emulator.exe & qemu-system-x86_64.exe to High-Performance discrete GPU (NVIDIA RTX 4060)
       in Windows Graphics Settings so hybrid iGPU laptops never throttle QEMU.
.DESCRIPTION
    Run in an Administrator PowerShell window.
#>
$ErrorActionPreference = "Continue"
$RootDir = Split-Path -Parent $PSScriptRoot
$RuntimeDir = Join-Path $RootDir "runtime"
$SdkDir = Join-Path $RootDir "sdk"

Write-Host "=== AndroidSim Windows 11 宿主机性能优化 ===" -ForegroundColor Cyan

# 1. Windows Defender Exclusions (requires Administrator)
try {
    Add-MpPreference -ExclusionPath $RuntimeDir -ErrorAction Stop
    Add-MpPreference -ExclusionPath $SdkDir -ErrorAction Stop
    Add-MpPreference -ExclusionProcess "qemu-system-x86_64.exe" -ErrorAction Stop
    Add-MpPreference -ExclusionProcess "emulator.exe" -ErrorAction Stop
    Write-Host "[OK] 已将 runtime / sdk 及模拟器进程加入 Windows Defender 排除列表（消除虚拟磁盘扫描卡顿）" -ForegroundColor Green
} catch {
    Write-Host "[跳过] 添加 Defender 排除项失败（请以管理员身份运行 PowerShell）: $_" -ForegroundColor Yellow
}

# 2. Force High-Performance Discrete GPU (GpuPreference=2) in Windows 11 Graphics Settings
$gpuRegPath = "HKCU:\Software\Microsoft\DirectX\UserGpuPreferences"
if (-not (Test-Path $gpuRegPath)) {
    New-Item -Path $gpuRegPath -Force | Out-Null
}
$binaries = @(
    (Join-Path $SdkDir "emulator\emulator.exe"),
    (Join-Path $SdkDir "emulator\qemu\windows-x86_64\qemu-system-x86_64.exe")
)
foreach ($bin in $binaries) {
    if (Test-Path $bin) {
        Set-ItemProperty -Path $gpuRegPath -Name $bin -Value "GpuPreference=2;"
        Write-Host "[OK] 已将显卡高性能模式 (独显直出) 绑定到: $bin" -ForegroundColor Green
    }
}

Write-Host ""
Write-Host "优化完成！请回到 AndroidSim 桌面窗口点击【重启应用GPU】即可体验优化效果。" -ForegroundColor Cyan
