@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv-win\Scripts\python.exe" (
    echo Creating Windows virtual environment...
    python -m venv .venv-win
    if errorlevel 1 (
        echo Failed to create virtual environment. Ensure Python 3.10+ is installed and on PATH.
        pause
        exit /b 1
    )
    echo Installing dependencies...
    ".venv-win\Scripts\python.exe" -m pip install --upgrade pip
    ".venv-win\Scripts\pip.exe" install -r requirements-windows.txt
    if errorlevel 1 (
        echo Failed to install dependencies.
        pause
        exit /b 1
    )
)

start "" ".venv-win\Scripts\pythonw.exe" run_windows.py
endlocal
