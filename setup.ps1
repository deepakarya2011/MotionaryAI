# motionaryAI - one-time setup (Windows 10/11)
# Creates .venv with Python 3.10/3.11, installs dependencies and the Chromium browser.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Find-Python {
    $candidates = @(
        @("py", "-3.10", "-c", "import sys; print(sys.executable)"),
        @("py", "-3.11", "-c", "import sys; print(sys.executable)"),
        @("python", "-c", "import sys; print(sys.executable)")
    )
    foreach ($c in $candidates) {
        try {
            $exe = & $c[0] $c[1] $c[2] $c[3] $c[4] 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe) {
                $ver = & $exe -c "import sys; print('%d.%d' % sys.version_info[:2])"
                if ($ver -match '^3\.(10|11)$') {
                    return @{ Exe = $exe.Trim(); Version = $ver }
                }
            }
        } catch { }
    }
    # Fall back to a known per-user install location.
    $known = "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe"
    if (Test-Path $known) { return @{ Exe = $known; Version = "3.10" } }
    return $null
}

$py = Find-Python
if (-not $py) {
    Write-Host "Python 3.10 or 3.11 is required." -ForegroundColor Red
    Write-Host "Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then re-run setup.ps1."
    exit 1
}
Write-Host "Using Python $($py.Version): $($py.Exe)" -ForegroundColor Cyan

if (-not (Test-Path ".\.venv\Scripts\python.exe")) {
    Write-Host "Creating virtual environment .venv ..."
    & $py.Exe -m venv .venv
}
$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

Write-Host "Installing Python dependencies ..."
& $venvPy -m pip install --upgrade pip | Out-Null
& $venvPy -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { Write-Host "pip install failed." -ForegroundColor Red; exit 1 }

Write-Host "Installing Chromium for Playwright (one-time download) ..."
& $venvPy -m playwright install chromium
if ($LASTEXITCODE -ne 0) { Write-Host "Playwright browser install failed. Run: .venv\Scripts\python.exe -m playwright install chromium" -ForegroundColor Yellow }

Write-Host "Checking FFmpeg ..."
& $venvPy -c "from utils.ffmpeg_utils import detect_ffmpeg; i = detect_ffmpeg(); print(i.status_text()); print('ffmpeg :', i.ffmpeg); print('ffprobe:', i.ffprobe)"

Write-Host ""
Write-Host "Setup complete. Start the app with:  .\run.ps1" -ForegroundColor Green
