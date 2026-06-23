@echo off
chcp 65001 >nul
title TG Auto Ad v6.2 - 升级向导

echo.
echo ============================================================
echo   TG Auto Ad v6.2 - 升级向导
echo ============================================================
echo.
echo   此向导会帮你把旧版数据迁移到 user_data/ 目录。
echo   迁移后：
echo     [OK] 账号信息、session、群组数据 -> user_data/
echo     [OK] 广告文案和配置 -> user_data/ads/
echo     [OK] 发送日志 -> user_data/logs/
echo     [OK] 定时任务 -> user_data/schedules.json
echo     [OK] 程序文件已在根目录更新
echo.
echo   后续再升级时，user_data/ 目录完全不受影响！
echo.
echo ============================================================
echo.

cd /d "%~dp0"

:: ==========================================
:: 检查是否已升级
:: ==========================================
if exist "user_data" (
    echo [INFO] 已检测到 user_data/ 目录
    echo        你的数据已经迁移过，无需重复操作。
    echo.
    dir /b user_data\ 2>nul
    echo.
    echo ============================================================
    echo   [OK] 你的系统已经是 v6.2 版本
    echo   请双击 start.bat 启动控制面板
    echo ============================================================
    pause
    exit /b
)

:: ==========================================
:: 检查 migrate_data.py
:: ==========================================
if not exist "migrate_data.py" (
    echo [ERROR] 缺少 migrate_data.py 迁移脚本！
    echo.
    echo 请确认已将所有更新文件解压到 TG_AUTO_ADS 目录。
    echo （.py 文件、templates/、*.bat 应与旧文件在同一目录）
    echo.
    pause
    exit /b 1
)

:: ==========================================
:: 预览待迁移数据
:: ==========================================
echo [1/3] 扫描旧版数据...
echo.
set HAS_DATA=0
if exist "accounts.json"   (echo   [OK] accounts.json   - 账号信息 & set HAS_DATA=1)
if exist "schedules.json"  (echo   [OK] schedules.json  - 定时任务 & set HAS_DATA=1)
if exist "data"            (echo   [OK] data/           - session/群组 & set HAS_DATA=1)
if exist "ads"             (echo   [OK] ads/            - 广告文案 & set HAS_DATA=1)
if exist "logs"            (echo   [OK] logs/           - 发送日志 & set HAS_DATA=1)
if exist "config.json"     (echo   [OK] config.json     - 旧配置 & set HAS_DATA=1)
echo.

if "%HAS_DATA%"=="0" (
    echo [INFO] 未检测到旧版数据（可能是全新安装）
    echo        将创建空的 user_data/ 目录结构
    echo.
)

:: ==========================================
:: 确认执行
:: ==========================================
echo [2/3] 即将执行数据迁移
echo.
echo   迁移后，你的所有数据会从根目录移动到 user_data/ 
echo   数据完全保留，不会丢失任何内容。
echo.
set /p CONFIRM="   确认执行？(Y/N): "
if /i not "%CONFIRM%"=="Y" (
    echo.
    echo   已取消。你可以稍后重新运行此脚本。
    pause
    exit /b
)

:: ==========================================
:: 执行迁移
:: ==========================================
echo.
echo [3/3] 执行迁移...
echo.

python migrate_data.py
if %errorlevel% neq 0 (
    echo.
    echo [ERROR] 迁移失败！请截图上方错误信息反馈。
    echo         你的数据未被移动，可以重试。
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   [OK] 升级完成！你的数据已迁移至 user_data/
echo.
echo   目录结构:
echo     user_data/
echo       accounts.json    账号信息
echo       data/            session/群组/黑名单
echo       ads/             广告文案和配置
echo       logs/            发送日志
echo       schedules.json   定时任务
echo.
echo   下次升级只需覆盖根目录程序文件即可。
echo ============================================================
echo.
echo   现在请双击 start.bat 启动控制面板。
echo.

pause
