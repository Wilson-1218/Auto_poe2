@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" main.py
    exit /b 0
)
if exist "venv\Scripts\pythonw.exe" (
    start "" "venv\Scripts\pythonw.exe" main.py
    exit /b 0
)
where pythonw >nul 2>nul
if not errorlevel 1 (
    start "" pythonw main.py
    exit /b 0
)
where pyw >nul 2>nul
if not errorlevel 1 (
    start "" pyw -3 main.py
    exit /b 0
)
where python >nul 2>nul
if not errorlevel 1 (
    start "" python main.py
    exit /b 0
)

echo.
echo [ERROR] Python 3.10+ was not found in PATH.
echo Please install Python from https://www.python.org/ and check "Add Python to PATH",
echo then run: pip install -r requirements.txt
echo.
pause
exit /b 1
