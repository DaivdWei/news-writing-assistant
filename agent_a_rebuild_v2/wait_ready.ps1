# ============================================================
# Wait for the backend to respond on /api/health
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File wait_ready.ps1 -Port 8000
# Exit 0 if ready, 1 if timed out
# ============================================================
param(
    [int]$Port = 8000,
    [int]$MaxTries = 40,
    [int]$IntervalSec = 1
)

$uri = "http://127.0.0.1:$Port/api/health"
for ($i = 0; $i -lt $MaxTries; $i++) {
    try {
        $resp = Invoke-WebRequest -Uri $uri -UseBasicParsing -TimeoutSec 2
        if ($resp.StatusCode -eq 200) {
            Write-Host "Backend ready on port $Port (after $i tries)"
            exit 0
        }
    } catch {
        # not ready yet; ignore and retry
    }
    Start-Sleep -Seconds $IntervalSec
}
Write-Host "Backend did NOT become ready on port $Port within $MaxTries seconds"
exit 1
