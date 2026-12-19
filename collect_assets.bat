@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" scripts\asset_collector.py
    exit /b 0
)
if exist "venv\Scripts\pythonw.exe" (
    start "" "venv\Scripts\pythonw.exe" scripts\asset_collector.py
    exit /b 0
)
where pythonw >nul 2>nul
if not errorlevel 1 (
    start "" pythonw scripts\asset_collector.py
    exit /b 0
)
where pyw >nul 2>nul
if not errorlevel 1 (
    start "" pyw -3 scripts\asset_collector.py
    exit /b 0
)
where python >nul 2>nul
if not errorlevel 1 (
    start "" python scripts\asset_collector.py
    exit /b 0
)

echo.
echo [ERROR] Python 3.10+ was not found in PATH.
pause
exit /b 1
