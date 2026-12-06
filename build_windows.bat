@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv-win\Scripts\python.exe" (
    python -m venv .venv-win
)

".venv-win\Scripts\python.exe" -m pip install --upgrade pip
".venv-win\Scripts\pip.exe" install -r requirements-windows.txt pyinstaller
if errorlevel 1 (
    echo Dependency installation failed.
    pause
    exit /b 1
)

".venv-win\Scripts\pyinstaller.exe" --noconfirm --clean SteamSaveFinder.spec
if errorlevel 1 (
    echo PyInstaller build failed.
    pause
    exit /b 1
)

echo.
echo Build complete! Output: dist\SteamSaveFinder\SteamSaveFinder.exe
pause
endlocal
