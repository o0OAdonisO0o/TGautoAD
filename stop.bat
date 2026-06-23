@echo off
title TG Auto Ad v4 - Stop Panel

echo.
echo ====================
echo   Stop TG Auto Ad Panel
echo ====================
echo.

cd /d "%~dp0"

:: Method 1: find by port 5000
set PID=
for /f "tokens=5 delims= " %%a in ('netstat -ano 2^>nul ^| findstr ":5000" ^| findstr "LISTENING"') do set PID=%%a

if defined PID (
    echo Found process listening on port 5000: PID=%PID%
    taskkill /f /pid %PID% >nul 2>&1
    if %errorlevel% equ 0 (
        echo [OK] Stopped (PID=%PID%)
    ) else (
        echo [WARN] Failed to kill process
    )
    goto done
)

:: Method 2: find pythonw.exe
tasklist | findstr /i "pythonw.exe" >nul 2>&1
if %errorlevel% equ 0 (
    echo Found pythonw.exe, terminating...
    taskkill /f /im pythonw.exe >nul 2>&1
    echo [OK] pythonw.exe stopped
    goto done
)

echo [INFO] No running control panel process found.

:done
echo.
pause
