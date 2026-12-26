<#
.SYNOPSIS
    Launch the AndroidSim Desktop Graphical Window (PyQt5) for live preview and mouse/keyboard control.
#>
param(
    [string]$PythonExe = "",
    [switch]$AutoStart
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
. "$PSScriptRoot\_resolve_python.ps1"

$PythonExe = Resolve-AndroidSimPython -Preferred $PythonExe
if (-not $PythonExe) {
    throw "未找到 Python 3.10+，请通过 -PythonExe 指定路径。"
}

$env:PYTHONPATH = Join-Path $RootDir "src"
if ($AutoStart) {
    & $PythonExe -m androidsim.cli gui --auto-start
} else {
    & $PythonExe -m androidsim.cli gui
}
