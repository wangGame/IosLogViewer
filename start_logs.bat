@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" python -m venv .venv
".venv\Scripts\python.exe" -c "import pymobiledevice3" >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        pause
        exit /b 1
    )
)
if "%~1"=="" (
    start "" ".venv\Scripts\pythonw.exe" ios_logs_gui.py
) else (
    ".venv\Scripts\python.exe" ios_logs.py %*
    pause
)
