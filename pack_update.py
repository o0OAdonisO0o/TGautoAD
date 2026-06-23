#!/usr/bin/env python3
"""
v6.2 升级包打包工具
====================
将当前 v6.2 程序文件打包成 update.zip，不含任何用户数据。
老用户只需将此 ZIP 解压到自己的 TG_AUTO_ADS 目录即可升级。
"""
import shutil
import sys
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).parent.resolve()
OUT_DIR = Path.home() / "Desktop" / "TG_AUTO_ADS_v6.2_Update"

# === 需要打包的程序文件（不含 user_data/） ===
INCLUDE_FILES = [
    "control_panel.py",
    "tg_sender.py",
    "manage.py",
    "login.py",
    "randomizer.py",
    "device_manager.py",
    "ad_analyzer.py",
    "clean_for_share.py",
    "migrate_data.py",      # ← 关键：迁移脚本
    "requirements.txt",
    "start.bat",
    "stop.bat",
    "setup.bat",
    "update.bat",
]

INCLUDE_DIRS = [
    "templates",   # Web 页面
    "docs",        # 文档
]

# === 不需要的文件（检查遗漏） ===
EXCLUDE_NAMES = {
    "__pycache__", ".workbuddy", "user_data",
    "accounts.json", "config.json", "schedules.json", "ads.txt",
    "send_history.json", "banned_groups.json", "state.json",
    "*.session", "*.jsonl", "*.zip",
}

def pack():
    print(f"\n{'='*55}")
    print(f"  打包 v6.2 升级包")
    print(f"  源目录: {BASE_DIR}")
    print(f"  输出: {OUT_DIR}")
    print(f"{'='*55}\n")

    # 清理并重建输出目录
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    OUT_DIR.mkdir(parents=True)

    copied = 0

    # 复制文件
    for fn in INCLUDE_FILES:
        src = BASE_DIR / fn
        if src.exists():
            dst = OUT_DIR / fn
            shutil.copy2(src, dst)
            print(f"  [OK] {fn}")
            copied += 1
        else:
            print(f"  [WARN] 文件不存在: {fn}")

    # 复制目录
    for dn in INCLUDE_DIRS:
        src = BASE_DIR / dn
        if src.exists():
            dst = OUT_DIR / dn
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(
                src, dst,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            print(f"  [OK] {dn}/")
            copied += 1
        else:
            print(f"  [WARN] 目录不存在: {dn}")

    # 创建 ZIP
    zip_path = str(OUT_DIR) + ".zip"
    if Path(zip_path).exists():
        Path(zip_path).unlink()

    shutil.make_archive(
        str(OUT_DIR), "zip",
        root_dir=str(OUT_DIR.parent),
        base_dir=OUT_DIR.name,
    )

    # 清理临时目录
    shutil.rmtree(OUT_DIR)

    zip_size = Path(zip_path).stat().st_size
    print(f"\n{'='*55}")
    print(f"  [OK] 升级包已生成: {zip_path}")
    print(f"  大小: {zip_size/1024:.1f} KB")
    print(f"  包含: {copied} 个程序文件/目录")
    print(f"{'='*55}")
    print(f"\n  使用方法：")
    print(f"  1. 将此 ZIP 发送给老用户")
    print(f"  2. 老用户解压到自己的 TG_AUTO_ADS 目录（覆盖旧文件）")
    print(f"  3. 双击 start.bat 启动（自动执行数据迁移）")
    print(f"\n  或先运行 update.bat 查看迁移详情，再启动。")
    print()

if __name__ == "__main__":
    pack()
