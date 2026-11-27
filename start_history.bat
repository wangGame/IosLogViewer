@echo off
chcp 65001 >nul
cd /d "%~dp0"
if "%~1"=="" (
    ".venv\Scripts\python.exe" history_tool.py --help
) else (
    ".venv\Scripts\python.exe" history_tool.py %*
)
pause
