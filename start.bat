@echo off
cd /d "%~dp0"

set "PY=%~dp0venv\Scripts\python.exe"

if not exist "%PY%" (
  echo The virtual environment was not found. Follow Phase 1, Step 4 first.
  pause
  exit /b 1
)

"%PY%" -c "import flask, playwright" 2>nul
if errorlevel 1 (
  echo Flask or Playwright is missing from the virtual environment.
  echo Run:  venv\Scripts\python.exe -m pip install -r requirements.txt
  pause
  exit /b 1
)

"%PY%" init_db.py
if errorlevel 1 (
  echo Database setup failed. See the message above.
  pause
  exit /b 1
)

REM Open the browser a few seconds after the server starts.
start "" cmd /c "timeout /t 3 /nobreak >nul && start http://127.0.0.1:5000/"

"%PY%" run.py
pause