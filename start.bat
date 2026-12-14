@echo off
cd /d "%~dp0"
rem Close any older copy of Sur Mesure still running on port 8765
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /r /c:":8765 .*LISTENING"') do taskkill /PID %%a /F >nul 2>&1
python app.py
pause
