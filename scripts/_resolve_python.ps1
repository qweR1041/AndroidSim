<#
.SYNOPSIS
    Shared helper to locate a working Python 3.10+ interpreter on Windows 11
    (ignoring the Microsoft Store WindowsApps stub).
#>
function Resolve-AndroidSimPython {
    param([string]$Preferred = "")

    if ($Preferred -and (Test-Path $Preferred)) {
        return (Resolve-Path $Preferred).Path
    }
    if ($env:ANDROIDSIM_PYTHON -and (Test-Path $env:ANDROIDSIM_PYTHON)) {
        return $env:ANDROIDSIM_PYTHON
    }
    $RootDir = Split-Path -Parent $PSScriptRoot
    $venvPy = Join-Path $RootDir ".venv\Scripts\python.exe"
    if (Test-Path $venvPy) {
        return $venvPy
    }
    $cmdPy = Get-Command python -ErrorAction SilentlyContinue
    if ($cmdPy -and $cmdPy.Source -and ($cmdPy.Source -notlike "*\WindowsApps\python.exe")) {
        return $cmdPy.Source
    }
    $candidates = @(
        "$env:CONDA_PREFIX\python.exe",
        "$env:USERPROFILE\anaconda3\python.exe",
        "$env:USERPROFILE\miniconda3\python.exe",
        "C:\ProgramData\anaconda3\python.exe",
        "D:\Anacode\python.exe",
        "D:\Anaconda3\python.exe"
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) {
            return $c
        }
    }
    return $null
}
