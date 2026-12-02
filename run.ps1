# ClipForge launcher (Windows PowerShell)
# Usage:
#   .\run.ps1                 start the app on port 8765 and open the browser
#   .\run.ps1 -Port 9000      different port
#   .\run.ps1 -Doctor         print hardware and encoder readiness, then exit
#   .\run.ps1 -NoBrowser      start without opening a browser tab

[CmdletBinding()]
param(
    [int]$Port = 8765,
    [switch]$Doctor,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$root = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
Set-Location $root

$venv = Join-Path $root ".venv"
$python = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Host "Creating virtual environment..." -ForegroundColor Cyan
    $base = Get-Command python -ErrorAction SilentlyContinue
    if (-not $base) {
        throw "Python 3.10+ was not found on PATH. Install Python, then run this script again."
    }
    & $base.Source -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment." }
}

# Install dependencies only when a required import is missing.
$check = & $python -c "import numpy, cv2, faster_whisper; print('ok')" 2>$null
if ($check -ne "ok") {
    Write-Host "Installing dependencies (first run only)..." -ForegroundColor Cyan
    & $python -m pip install --upgrade pip --quiet
    & $python -m pip install -r (Join-Path $root "requirements.txt")
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
}

if ($Doctor) {
    & $python -m clipforge --doctor
    exit $LASTEXITCODE
}

$args = @("-m", "clipforge", "--port", "$Port")
if ($NoBrowser) { $args += "--no-browser" }

Write-Host ""
Write-Host "  ClipForge" -ForegroundColor Magenta
Write-Host "  http://127.0.0.1:$Port/" -ForegroundColor White
Write-Host "  Press Ctrl+C to stop." -ForegroundColor DarkGray
Write-Host ""

& $python @args
