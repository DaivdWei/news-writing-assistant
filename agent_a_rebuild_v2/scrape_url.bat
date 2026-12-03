@echo off
REM ============================================================
REM  Deep-link launcher: open a news/video URL directly in the app
REM  Usage:  scrape_url.bat "https://..."
REM  - Double-click a Windows shortcut whose target ends with the URL
REM  - Or drag a URL file / text onto this .bat
REM  Backend must be running; this script auto-starts start.bat if
REM  no port (8000/8001/8002) is responding, then opens the browser
REM  prefilled with the URL and auto-starts scraping (?autostart=1).
REM  Port is auto-detected to match start.bat's fallback.
REM ============================================================
setlocal
set "URL=%~1"
if "%URL%"=="" set /p URL= Paste news/video URL:
if "%URL%"=="" goto :eof

REM Detect which port the backend is on (8000/8001/8002)
set "PORT="
for %%P in (8000 8001 8002) do (
  powershell -NoProfile -Command "try{(Invoke-WebRequest -Uri http://127.0.0.1:%%P/api/health -UseBasicParsing -TimeoutSec 2).StatusCode}catch{exit 1}" >nul 2>&1
  if not errorlevel 1 (set "PORT=%%P" & goto :found_port)
)
:found_port
if not defined PORT (
  echo Backend not running, starting start.bat ...
  start "" "%~dp0start.bat"
  echo Waiting for backend ...
  for %%P in (8000 8001 8002) do (
    powershell -NoProfile -Command "for($i=0;$i -lt 40;$i++){try{if((Invoke-WebRequest -Uri http://127.0.0.1:%%P/api/health -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200){exit 0}}catch{sleep 1}};exit 1}" >nul 2>&1
    if not errorlevel 1 (set "PORT=%%P" & goto :found_port2)
  )
  :found_port2
)
if not defined PORT (
  echo ERROR: backend did not start. Try running start.bat manually.
  pause
  exit /b 1
)

REM Open browser with the URL prefilled + auto-scrape on the detected port
powershell -NoProfile -Command "$u=[System.Uri]::EscapeDataString($env:URL); Start-Process ('http://localhost:%PORT%/?url='+$u+'&autostart=1')"
endlocal
