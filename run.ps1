# Launches motionaryAI using the project virtual environment.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "Virtual environment not found. Running setup first ..." -ForegroundColor Yellow
    & (Join-Path $PSScriptRoot "setup.ps1")
    if ($LASTEXITCODE -ne 0) { exit 1 }
}
$args_ = $args
if ($args_.Count -eq 0) { $args_ = @("--demo") }
& $venvPy (Join-Path $PSScriptRoot "main.py") @args_
