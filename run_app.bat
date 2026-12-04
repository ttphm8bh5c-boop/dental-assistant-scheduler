@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [錯誤] 找不到虛擬環境 .venv\Scripts\python.exe
    echo 請先建立虛擬環境並安裝 requirements.txt 套件。
    pause
    exit /b 1
)

".venv\Scripts\python.exe" main.py
if errorlevel 1 (
    echo.
    echo [提示] 程式已結束（錯誤代碼：%errorlevel%）。
    pause
)
