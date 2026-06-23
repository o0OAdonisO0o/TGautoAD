@echo off
title TG Auto Ad v4 - Control Panel

echo.
echo ====================
echo   TG Auto Ad v6.2 - Start Panel
echo ====================
echo.

cd /d "%~dp0"

:: Check Python
: migrate old data
if not exist "user_data" (
    echo [0/3] Migrating old data to user_data/...
    python migrate_data.py 2>nul
    if exist "user_data" (
        echo    [OK] Data migrated to user_data/
    ) else (
        echo    [INFO] No old data to migrate or migration skipped
    )
)

echo [1/3] Checking Python...
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python not found!
    echo.
    echo Please run setup.bat first to install the environment.
    echo.
    pause
    exit /b 1
)
for /f "tokens=2" %%v in ('python --version 2^>^&1') do echo    [OK] Python %%v ready

:: Check deps
echo [2/3] Checking dependencies...
python -c "import flask; import telethon; import cryptg" 2>nul
if %errorlevel% neq 0 (
    echo    [WARN] Dependencies missing, auto-installing...
    echo.
    python -m pip install --upgrade pip -q 2>nul
    python -m pip install -r requirements.txt
    if %errorlevel% neq 0 (
        echo    [FAIL] Auto-install failed. Please run setup.bat manually.
        echo.
        pause
        exit /b 1
    )
    echo    [OK] Dependencies installed
) else (
    echo    [OK] Dependencies ready
)

:: Launch foreground
echo [3/3] Starting control panel (foreground)...
echo.
echo    Ctrl+Click to open:
echo.
echo.            http://127.0.0.1:5000
echo.
echo    Stop: Press Ctrl+C
echo.
echo ====================
echo.

python control_panel.py --port 5000 --host 127.0.0.1

if %errorlevel% neq 0 (
    echo.
    echo ====================
    echo [ERROR] Startup failed
    echo ====================
    pause
)
