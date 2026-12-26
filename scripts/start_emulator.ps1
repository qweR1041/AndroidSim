<#
.SYNOPSIS
    Launch the sandboxed AndroidSim Emulator + Shared Folder Sync + HTTP/WS Agent Control API.
#>
param(
    [string]$PythonExe = "",
    [switch]$Headless,
    [switch]$ApiOnly
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
. "$PSScriptRoot\_resolve_python.ps1"

$PythonExe = Resolve-AndroidSimPython -Preferred $PythonExe
if (-not $PythonExe) {
    throw "未找到 Python 3.10+，请通过 -PythonExe 指定路径。"
}

$env:PYTHONPATH = Join-Path $RootDir "src"

if (-not $ApiOnly) {
    Write-Host "正在启动沙箱安卓模拟器..." -ForegroundColor Cyan
    if ($Headless) {
        & $PythonExe -m androidsim.cli start --headless
    } else {
        & $PythonExe -m androidsim.cli start
    }
}

Write-Host "正在启动 Agent 控制接口与双向共享文件夹守护进程 (http://127.0.0.1:8765)..." -ForegroundColor Green
& $PythonExe -m androidsim.cli serve
