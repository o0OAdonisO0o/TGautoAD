@echo off
chcp 65001 >nul
title TG Auto Ad v4 - 环境安装

echo.
echo ============================================================
echo   TG Auto Ad v4 - 一键环境安装
echo ============================================================
echo.

:: 切换到脚本所在目录
cd /d "%~dp0"

:: =============================================
:: 第1步：检查 / 自动安装 Python
:: =============================================
echo [1/3] 检查 Python 环境...

python --version >nul 2>&1
if %errorlevel% equ 0 (
    :: Python 已安装
    for /f "tokens=2" %%v in ('python --version 2^>^&1') do echo    ✅ Python %%v 已安装
    goto :install_pip
)

:: Python 未安装，尝试自动安装
echo    ⚠️  未检测到 Python，尝试自动安装...
echo.

:: 查找同目录下的 Python 安装包
set "PYTHON_INSTALLER="
if exist "%~dp0python-3.11.0rc2-amd64.exe" (
    set "PYTHON_INSTALLER=%~dp0python-3.11.0rc2-amd64.exe"
) else if exist "%~dp0python-*.exe" (
    for %%f in ("%~dp0python-*.exe") do set "PYTHON_INSTALLER=%%f"
)

if not defined PYTHON_INSTALLER (
    echo    ❌ 未找到 Python 安装包！
    echo.
    echo    请将 python-3.11.0rc2-amd64.exe 放到本目录
    echo    或手动安装 Python 3.11+，并勾选 "Add Python to PATH"
    echo.
    pause
    exit /b 1
)

echo    找到安装包: %PYTHON_INSTALLER%
echo    正在启动安装程序...
echo.
echo    ⚠️  请在安装界面勾选 "Add Python to PATH"
echo    ⚠️  安装完成后，本脚本会自动继续
echo.
pause

:: 启动安装程序，等待完成
start "" /wait "%PYTHON_INSTALLER%" /passive PrependPath=1 Include_pip=1

:: 刷新环境变量（让新安装的 Python 立即可用）
set "PATH=C:\Python311;%LOCALAPPDATA%\Programs\Python\Python311;%PATH%"
set "PATH=%APPDATA%\Programs\Python\Python311;%PATH%"
:: 尝试刷新
call refreshenv.cmd 2>nul

:: 再次检查 Python
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo.
    echo    ❌ Python 安装后仍未检测到！
    echo    可能原因：安装时未勾选 "Add Python to PATH"
    echo    请手动重新安装，并务必勾选该选项
    echo.
    pause
    exit /b 1
)

for /f "tokens=2" %%v in ('python --version 2^>^&1') do echo    ✅ Python %%v 安装成功

:install_pip
echo.

:: =============================================
:: 第2步：升级 pip
:: =============================================
echo [2/3] 升级 pip...
python -m pip install --upgrade pip -q 2>nul
if %errorlevel% neq 0 (
    echo    ⚠️  pip 升级失败，尝试继续...
) else (
    echo    ✅ pip 已升级
)
echo.

:: =============================================
:: 第3步：安装项目依赖
:: =============================================
echo [3/3] 安装项目依赖...
echo    （Flask + Telethon + Cryptg + PySocks）
echo.

python -m pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo.
    echo    ⚠️  自动安装失败，尝试单独安装...
    python -m pip install flask telethon cryptg pysocks
)

:: 验证
python -c "import flask, telethon, cryptg" 2>nul
if %errorlevel% neq 0 (
    echo.
    echo    ❌ 依赖验证失败！
    echo    请检查网络连接，或手动执行：
    echo      python -m pip install flask telethon cryptg pysocks
    echo.
    pause
    exit /b 1
)

echo.
echo    ✅ 所有依赖已安装

:: =============================================
:: 完成
:: =============================================
echo.
echo ============================================================
echo   ✅ 环境安装完成！
echo.
echo   下一步：双击 start.bat 启动控制面板
echo   控制面板地址：http://127.0.0.1:5000
echo ============================================================
echo.
pause
