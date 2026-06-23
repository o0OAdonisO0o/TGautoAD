#!/usr/bin/env python3
"""
v6.2 数据迁移脚本 — 将旧目录结构迁移到 user_data/
==================================================
将根目录下的用户数据文件移动到 user_data/ 子目录，程序文件保持不变。
运行后原有文件会被移动（非复制），确保数据不丢失。

使用方式：
  python migrate_data.py          迁移当前目录
  python migrate_data.py --dry    预览模式（不执行实际操作）
"""

import shutil
import sys
from pathlib import Path

# Windows UTF-8
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).parent.resolve()
USER_DATA_DIR = BASE_DIR / "user_data"

# 需要迁移的文件/目录映射: (源路径, 目标路径)
MIGRATIONS = [
    # (源相对路径, 目标路径)
    ("accounts.json", USER_DATA_DIR / "accounts.json"),
    ("config.json", USER_DATA_DIR / "config.json"),
    ("schedules.json", USER_DATA_DIR / "schedules.json"),
    ("data", USER_DATA_DIR / "data"),
    ("logs", USER_DATA_DIR / "logs"),
    ("ads", USER_DATA_DIR / "ads"),
]


def migrate(dry_run: bool = False):
    print(f"\n{'='*55}")
    print(f"  📦 TG Auto Ad v6.2 — 数据迁移到 user_data/")
    print(f"  📁 根目录: {BASE_DIR}")
    print(f"  📂 数据目录: {USER_DATA_DIR}")
    print(f"  {'🔍 预览模式' if dry_run else '🔨 执行模式'}")
    print(f"{'='*55}\n")

    # 确保 user_data 目录存在
    if not dry_run:
        USER_DATA_DIR.mkdir(exist_ok=True)
    print(f"  ✅ user_data/ 目录{'已' if USER_DATA_DIR.exists() else '将'}创建")

    migrated = 0
    skipped = 0

    for src_rel, dst in MIGRATIONS:
        src = BASE_DIR / src_rel
        if not src.exists():
            print(f"  ⏭️  跳过（不存在）: {src_rel}")
            continue

        if dst.exists():
            print(f"  ⚠️  目标已存在，跳过: {src_rel} → {dst}")
            skipped += 1
            continue

        if dry_run:
            print(f"  📋 将移动: {src_rel} → user_data/{src_rel}")
            migrated += 1
        else:
            try:
                shutil.move(str(src), str(dst))
                print(f"  ✅ 已移动: {src_rel} → user_data/{src_rel}")
                migrated += 1
            except Exception as e:
                print(f"  ❌ 移动失败: {src_rel}: {e}")

    print(f"\n{'='*55}")
    print(f"  📊 迁移完成: {migrated} 项移动, {skipped} 项跳过")
    if not dry_run:
        print(f"\n  💡 提示:")
        print(f"     - 程序文件保持不变")
        print(f"     - 用户数据已移至 user_data/")
        print(f"     - 后续更新可直接覆盖程序文件，user_data/ 不受影响")
    print(f"{'='*55}\n")


if __name__ == "__main__":
    dry_run = "--dry" in sys.argv or "--preview" in sys.argv
    migrate(dry_run=dry_run)
