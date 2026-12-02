@echo off
cd /d "%~dp0"
call venv\Scripts\activate.bat
echo This deletes ALL bookings, passengers and bot attempts.
choice /m "Continue"
if errorlevel 2 exit /b 0
python init_db.py --reset
pause