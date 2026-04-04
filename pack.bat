@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo [%TIME%] 安裝打包依賴 requirements-build.txt ...
python -m pip install -r requirements-build.txt -q
if errorlevel 1 (
    echo pip 安裝失敗，請確認已安裝 Python 並可在命令列執行 python。
    pause
    exit /b 1
)

echo [%TIME%] 執行 PyInstaller ^(release.spec^) ...
python -m PyInstaller --noconfirm release.spec
if errorlevel 1 (
    echo 打包失敗。
    pause
    exit /b 1
)

echo.
echo 完成。產物目錄："%~dp0dist\Auto_POE2"
echo 主程式：Auto_POE2.exe
pause
endlocal
