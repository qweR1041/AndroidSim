<#
.SYNOPSIS
    Check Windows 11 host readiness for AndroidSim.
#>
param([string]$PythonExe = "")

$ErrorActionPreference = "Continue"
$RootDir = Split-Path -Parent $PSScriptRoot
. "$PSScriptRoot\_resolve_python.ps1"

Write-Host "=== AndroidSim Windows 11 环境体检 ===" -ForegroundColor Cyan
Write-Host "Workspace: $RootDir"

# 1. Python
$pythonPath = Resolve-AndroidSimPython -Preferred $PythonExe
if ($pythonPath) {
    $pyVer = (& $pythonPath --version 2>&1) -join " "
    Write-Host "Python: $pythonPath / $pyVer"
} else {
    Write-Host "Python: NOT FOUND (请安装 Python 3.10+ 或通过 -PythonExe 指定路径)" -ForegroundColor Red
}

# 2. Java (required by Android sdkmanager / avdmanager)
$java = Get-Command java -ErrorAction SilentlyContinue
Write-Host ("Java:   " + ($(if ($java) { $java.Source } else { "NOT FOUND (需 JDK 17+)" })))

# 3. Hyper-V / WHPX
try {
    $whpx = Get-WindowsOptionalFeature -Online -FeatureName HypervisorPlatform -ErrorAction Stop
    Write-Host ("WHPX:   " + $whpx.State)
    if ($whpx.State -ne "Enabled") {
        Write-Host "  [提示] 请在管理员 PowerShell 中运行以下命令开启 WHPX 后重启电脑：" -ForegroundColor Yellow
        Write-Host "         Enable-WindowsOptionalFeature -Online -FeatureName HypervisorPlatform -All" -ForegroundColor Yellow
    }
} catch {
    Write-Host "WHPX:   无法直接查询（可能需要管理员权限运行 PowerShell）" -ForegroundColor Yellow
}

# 4. SDK Emulator
$emuExe = Join-Path $RootDir "sdk\emulator\emulator.exe"
Write-Host ("Emulator: " + ($(if (Test-Path $emuExe) { $emuExe } else { "未安装（请运行 scripts\setup_sdk.ps1）" })))

# 5. Python doctor
if ($pythonPath) {
    $env:PYTHONPATH = Join-Path $RootDir "src"
    & $pythonPath -m androidsim.cli doctor
}
