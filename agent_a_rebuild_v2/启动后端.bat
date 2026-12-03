@echo off
setlocal
set "HERE=%~dp0"
cd /d "%HERE%"
REM 自动探测 Python 解释器：优先用 PATH 里的 python，其次 py 启动器
set "PY="
where python >nul 2>&1 && set "PY=python"
if not defined PY (
  where py >nul 2>&1 && set "PY=py -3"
)
set "LOG=%HERE%startup.log"
echo [%date% %time%] === backend launcher start === >> "%LOG%"

if not defined PY (
  echo Python not found in PATH. Install Python 3.10+ and add it to PATH. >> "%LOG%"
  echo Python not found in PATH. Install Python 3.10+ and add it to PATH.
  pause
  exit /b 1
)

REM Free port 8000 if an old backend is still occupying it
for /f "tokens=5" %%p in ('netstat -ano 2^>nul ^| findstr ":8000 " ^| findstr "LISTENING"') do (
  echo Killing old process on port 8000: PID %%p >> "%LOG%"
  taskkill /PID %%p /F >> "%LOG%" 2>&1
)

REM Open browser after a short delay (async; failure is harmless)
start "" cmd /c "timeout /t 4 /nobreak >nul && start "" http://localhost:8000"

echo Starting uvicorn on port 8000 ... >> "%LOG%"
echo ============================================================
echo  Backend starting. KEEP THIS WINDOW OPEN while using the app.
echo  Site: http://localhost:8000
echo  Log file: %LOG%
echo  To stop: close this window.
echo ============================================================
%PY% -m uvicorn backend.main:app --port 8000 >> "%LOG%" 2>&1
echo uvicorn exited with code %errorlevel% >> "%LOG%"
echo.
echo Backend stopped. See %LOG% for details.
pause
