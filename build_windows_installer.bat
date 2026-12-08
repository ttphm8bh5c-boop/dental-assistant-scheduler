@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [錯誤] 找不到 .venv\Scripts\python.exe，請先建立虛擬環境。
    exit /b 1
)

echo [1/2] 正在使用 PyInstaller 打包離線執行檔...
".venv\Scripts\python.exe" -m PyInstaller --clean --noconfirm packaging\windows\DentalScheduler.spec
if errorlevel 1 (
    echo [錯誤] PyInstaller 打包失敗。
    exit /b 1
)
if exist "C:\Windows\System32\msvcp140.dll" (
    copy /Y "C:\Windows\System32\msvcp140.dll" "dist\DentalScheduler\_internal\" >nul
)
if exist "dist\DentalScheduler\data" (
    rmdir /S /Q "dist\DentalScheduler\data"
)

set "ISCC_EXE="
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" set "ISCC_EXE=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE if exist "C:\Program Files\Inno Setup 6\ISCC.exe" set "ISCC_EXE=C:\Program Files\Inno Setup 6\ISCC.exe"

if not defined ISCC_EXE (
    echo [錯誤] 找不到 Inno Setup 6 ISCC.exe。
    exit /b 1
)

echo [2/2] 正在使用 Inno Setup 6 封裝 Windows 安裝檔...
"%ISCC_EXE%" packaging\windows\DentalScheduler.iss
if errorlevel 1 (
    echo [錯誤] Inno Setup 封裝失敗。
    exit /b 1
)

echo.
echo [完成] 已產生離線安裝檔：dist\installer\牙科助理排版安裝檔_v1.4.1.exe
endlocal
