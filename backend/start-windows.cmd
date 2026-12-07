@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Missing Python environment. Run uv sync --python 3.12 in backend first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" "src\windows_server.py" %*
if errorlevel 1 pause
