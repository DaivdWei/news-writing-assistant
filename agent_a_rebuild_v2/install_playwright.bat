@echo off
REM One-click: install Playwright into the backend Python.
REM The .ps1 auto-detects the correct interpreter (the one that owns uvicorn),
REM so you never install to the wrong Python by mistake.
set PYTHONIOENCODING=utf-8
cd /d %~dp0
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_playwright.ps1"
echo.
pause
