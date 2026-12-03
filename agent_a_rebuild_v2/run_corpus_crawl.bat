@echo off
REM 自动探测 Python 解释器：优先用 PATH 里的 python，其次 py 启动器
setlocal
set "HERE=%~dp0"
cd /d "%HERE%"

set "PY="
where python >nul 2>&1 && set "PY=python"
if not defined PY (
  where py >nul 2>&1 && set "PY=py -3"
)
if not defined PY (
  echo Python not found in PATH. Please install Python 3.10+ and add it to PATH.
  pause
  exit /b 1
)

%PY% "%HERE%tools\build_summary_corpus.py"
pause
