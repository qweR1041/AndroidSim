<#
.SYNOPSIS
    Automated Windows 11 setup for AndroidSim:
    - Installs Android SDK Command-Line Tools
    - Installs emulator, platform-tools, android-34 platform & x86_64 system image
    - Installs local androidsim Python package (editable)
    - Creates isolated AndroidSim_Phone AVD inside runtime/avd
#>
param(
    [string]$PythonExe = "",
    [string]$CmdlineToolsUrl = "https://dl.google.com/android/repository/commandlinetools-win-11076708_latest.zip",
    [string]$SystemImage = "system-images;android-34;google_apis;x86_64",
    [string]$Platform = "platforms;android-34",
    [switch]$ForceAvd
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
. "$PSScriptRoot\_resolve_python.ps1"

$SdkRoot = Join-Path $RootDir "sdk"
$RuntimeDir = Join-Path $RootDir "runtime"
$CmdLatestDir = Join-Path $SdkRoot "cmdline-tools\latest"
$TmpZip = Join-Path $RuntimeDir "commandlinetools-win.zip"

$PythonExe = Resolve-AndroidSimPython -Preferred $PythonExe
if (-not $PythonExe) {
    throw "未找到 Python 3.10+，请先安装 Python 或通过 -PythonExe 指定路径。"
}

New-Item -ItemType Directory -Force -Path $SdkRoot, $RuntimeDir, (Join-Path $RootDir "shared") | Out-Null

# 1. Install editable python package
Write-Host "[1/5] 安装 androidsim Python 依赖与本地包..." -ForegroundColor Cyan
& $PythonExe -m pip install -e $RootDir

# 2. Download & extract Android Command-Line Tools
$SdkManager = Join-Path $CmdLatestDir "bin\sdkmanager.bat"
if (-not (Test-Path $SdkManager)) {
    Write-Host "[2/5] 下载 Android Command-Line Tools..." -ForegroundColor Cyan
    Invoke-WebRequest -Uri $CmdlineToolsUrl -OutFile $TmpZip -UseBasicParsing
    $ExtractTmp = Join-Path $RuntimeDir "_cmdline_extract"
    if (Test-Path $ExtractTmp) { Remove-Item -Recurse -Force $ExtractTmp }
    Expand-Archive -Path $TmpZip -DestinationPath $ExtractTmp -Force

    New-Item -ItemType Directory -Force -Path (Join-Path $SdkRoot "cmdline-tools") | Out-Null
    $InnerDir = Join-Path $ExtractTmp "cmdline-tools"
    if (Test-Path $CmdLatestDir) { Remove-Item -Recurse -Force $CmdLatestDir }
    Move-Item -Path $InnerDir -Destination $CmdLatestDir
    Remove-Item -Recurse -Force $ExtractTmp, $TmpZip -ErrorAction SilentlyContinue
} else {
    Write-Host "[2/5] 已检测到 sdkmanager: $SdkManager" -ForegroundColor Green
}

# 3. Configure isolated environment variables for SDK & AVD
$env:ANDROID_SDK_ROOT = $SdkRoot
$env:ANDROID_HOME = $SdkRoot
$env:ANDROID_EMULATOR_HOME = Join-Path $RuntimeDir "emulator_home"
$env:ANDROID_AVD_HOME = Join-Path $RuntimeDir "avd"
New-Item -ItemType Directory -Force -Path $env:ANDROID_EMULATOR_HOME, $env:ANDROID_AVD_HOME | Out-Null

# 4. Accept licenses & install SDK components
Write-Host "[3/5] 安装 emulator / platform-tools / 系统镜像 ($SystemImage)..." -ForegroundColor Cyan
1..30 | ForEach-Object { "y" } | & $SdkManager --sdk_root="$SdkRoot" --licenses | Out-Null
& $SdkManager --sdk_root="$SdkRoot" "platform-tools" "emulator" $Platform $SystemImage

# 5. Create isolated AVD
Write-Host "[4/5] 创建沙箱隔离的 AndroidSim_Phone 虚拟手机..." -ForegroundColor Cyan
$env:PYTHONPATH = Join-Path $RootDir "src"
if ($ForceAvd) {
    & $PythonExe -m androidsim.cli setup-avd --force
} else {
    & $PythonExe -m androidsim.cli setup-avd
}

Write-Host "[5/5] 完成！请双击 scripts\launch_gui.bat 或运行 scripts\start_emulator.ps1 启动模拟器。" -ForegroundColor Green
