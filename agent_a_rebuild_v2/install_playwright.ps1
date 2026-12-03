# Install Playwright into the SAME Python that runs the backend (uvicorn).
# Running `python -m pip install playwright` in a random shell installs into
# the wrong interpreter and the backend never sees it.
$ErrorActionPreference = 'Stop'

# Locate the backend python via the uvicorn it owns.
$uv = (Get-Command uvicorn -ErrorAction SilentlyContinue).Source
if (-not $uv) {
    Write-Host "ERROR: 'uvicorn' not found in PATH. Run start.bat once, or install uvicorn first."
    exit 1
}
# uvicorn.exe lives in <py>/Scripts/uvicorn.exe -> python is <py>/python.exe
$py = Join-Path (Split-Path (Split-Path $uv)) 'python.exe'
if (-not (Test-Path $py)) {
    Write-Host "ERROR: backend python not found at: $py"
    exit 1
}

Write-Host "Backend Python detected:"
Write-Host "  $py"
Write-Host ""

Write-Host "[1/2] Installing playwright package (needs internet) ..."
& $py -m pip install --upgrade pip
& $py -m pip install playwright
if ($LASTEXITCODE -ne 0) {
    Write-Host "pip install FAILED. Check your internet connection and re-run."
    exit 1
}

Write-Host ""
Write-Host "[2/2] Downloading chromium engine (needs internet, ~150MB) ..."
& $py -m playwright install chromium
if ($LASTEXITCODE -ne 0) {
    Write-Host "chromium download FAILED. Check your internet connection and re-run."
    exit 1
}

Write-Host ""
Write-Host "============================================================"
Write-Host " SUCCESS. Playwright + chromium installed for the backend."
Write-Host " Next: CLOSE the backend window, then double-click start.bat."
Write-Host "============================================================"
