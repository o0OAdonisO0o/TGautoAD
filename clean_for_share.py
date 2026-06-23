#!/usr/bin/env python3
"""
TG_AUTO_ADS 分享版隐私清理脚本
===============================
用途：打包分享前，自动清除所有敏感数据（session、账号凭据、发送日志等），
      只保留代码和配置模板。

使用方式：
  python clean_for_share.py <源目录> <输出目录>

示例：
  python clean_for_share.py C:/Users/Administrator/Desktop/TG_AUTO_ADS C:/Users/Administrator/Desktop/TG_AUTO_ADS_SHARE

清理内容：
  1. user_data/data/*/session.session — Telegram 登录 session
  2. user_data/accounts.json 中的 phone/api_id/api_hash — 替换为占位符
  3. user_data/logs/*.jsonl — 发送日志（含群名、广告内容）
  4. send_history.json / banned_groups.json — 运行时数据
  5. __pycache__/ — 编译缓存
  6. *.session — 残留 session
  7. 保留 user_data/ 目录结构，但清除敏感数据
"""

import os
import sys
import json
import shutil
import fnmatch
from pathlib import Path

# ── 清理规则 ──

# 需要删除的文件（完全移除）
DELETE_FILES = [
    "**/session.session",
    "**/*.session",
    "**/send_history.json",
    "**/banned_groups.json",
    "**/state.json",
    "**/send_log_*.jsonl",
    "**/schedules.json",
    "**/accounts.json.bak",
    "**/*.log",
]

# 需要删除的目录（完全移除）
DELETE_DIRS = [
    "**/__pycache__",
    "**/.workbuddy",
]

# 需要清空内容的文件（保留文件但内容替换为占位符）
CLEAR_CONTENT = [
    "**/logs/*.jsonl",
    "**/logs/*.log",
]

# 需要清理敏感字段的 JSON 文件
SANITIZE_JSON = {
    "accounts.json": {
        "remove_fields": [],  # 不删除字段，而是替换值
        "replace_values": {
            "phone": "PHONE_PLACEHOLDER",
            "api_id": 0,
            "api_hash": "API_HASH_PLACEHOLDER",
        },
        "replace_stats": True,  # 清空 stats
    }
}

# 需要保留的空目录结构
KEEP_EMPTY_DIRS = [
    "user_data",
    "user_data/data",
    "user_data/logs",
    "user_data/ads",
]


def clean_directory(src_dir: str, dst_dir: str, dry_run: bool = False):
    """清理源目录并复制到目标目录"""
    src = Path(src_dir)
    dst = Path(dst_dir)

    if not src.exists():
        print(f"❌ 源目录不存在: {src}")
        sys.exit(1)

    if dst.exists():
        print(f"⚠️  目标目录已存在，将先删除: {dst}")
        if not dry_run:
            shutil.rmtree(dst)

    print(f"\n📂 源目录: {src}")
    print(f"📂 输出目录: {dst}")
    print(f"{'🔍 预览模式' if dry_run else '🔨 执行模式'}")
    print("=" * 60)

    # 收集所有文件
    all_files = list(src.rglob("*"))
    total = len(all_files)
    deleted = 0
    sanitized = 0
    copied = 0

    # Step 1: 计算要删除的文件
    to_delete = set()
    to_sanitize = set()

    for f in all_files:
        if not f.is_file():
            continue
        rel_path = str(f.relative_to(src))

        # 检查是否匹配删除规则
        for pattern in DELETE_FILES:
            if fnmatch.fnmatch(rel_path, pattern) or fnmatch.fnmatch(f.name, pattern):
                to_delete.add(f)
                break

        # 检查是否匹配清空规则
        for pattern in CLEAR_CONTENT:
            if fnmatch.fnmatch(rel_path, pattern) or fnmatch.fnmatch(f.name, pattern):
                to_sanitize.add(f)
                break

        # 检查是否为需要清理的 JSON
        if f.name in SANITIZE_JSON:
            to_sanitize.add(f)

    # Step 2: 执行清理
    if not dry_run:
        # 创建目标目录
        dst.mkdir(parents=True, exist_ok=True)

        # 复制非敏感文件
        for f in all_files:
            rel = f.relative_to(src)

            # 跳过要删除的文件
            if f in to_delete:
                deleted += 1
                print(f"  🗑️  删除: {rel}")
                continue

            # 跳过要删除的目录
            skip = False
            for d in DELETE_DIRS:
                for part in rel.parts:
                    if fnmatch.fnmatch(part, d.replace("**/", "")):
                        skip = True
                        break
                if skip:
                    break
            if skip:
                deleted += 1
                print(f"  🗑️  跳过目录内容: {rel}")
                continue

            # 复制文件/目录
            target = dst / rel
            if f.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)

                if f in to_sanitize:
                    sanitized += 1
                    if f.name in SANITIZE_JSON:
                        _sanitize_json(f, target, SANITIZE_JSON[f.name])
                        print(f"  ✏️  清理: {rel}")
                    else:
                        # 清空内容
                        target.write_text("", encoding="utf-8")
                        print(f"  📝 清空: {rel}")
                else:
                    shutil.copy2(f, target)
                    copied += 1

        # 确保必要目录存在
        for d in KEEP_EMPTY_DIRS:
            (dst / d).mkdir(parents=True, exist_ok=True)

    else:
        # 预览模式
        for f in sorted(to_delete, key=lambda x: str(x)):
            print(f"  🗑️  [预览] 将删除: {f.relative_to(src)}")
            deleted += 1
        for f in sorted(to_sanitize, key=lambda x: str(x)):
            print(f"  ✏️  [预览] 将清理: {f.relative_to(src)}")
            sanitized += 1

    print("\n" + "=" * 60)
    print(f"📊 统计:")
    print(f"  总文件数: {total}")
    print(f"  删除: {deleted}")
    print(f"  清理: {sanitized}")
    print(f"  保留: {total - deleted - sanitized}")
    print()

    if not dry_run:
        print(f"✅ 清理完成！安全版本已生成: {dst}")
        print()
        print("⚠️  注意事项:")
        print("  1. user_data/accounts.json 中的账号凭据已替换为占位符")
        print("  2. 所有 session 文件已删除（需在新电脑重新登录）")
        print("  3. 发送日志和历史记录已清除")
        print("  4. 请勿将此目录中的占位符凭据用于实际发送")
    else:
        print(f"✅ 预览完成。添加 --execute 参数执行实际清理。")


def _sanitize_json(src_path: Path, dst_path: Path, rules: dict):
    """清理 JSON 文件中的敏感字段"""
    try:
        with open(src_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        shutil.copy2(src_path, dst_path)
        return

    replace_values = rules.get("replace_values", {})
    replace_stats = rules.get("replace_stats", False)

    def _recursive_replace(obj):
        if isinstance(obj, dict):
            for key, val in obj.items():
                if key in replace_values:
                    obj[key] = replace_values[key]
                elif replace_stats and key == "stats":
                    obj[key] = {"total_sent": 0, "last_run": None}
                elif isinstance(val, (dict, list)):
                    _recursive_replace(val)
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, (dict, list)):
                    _recursive_replace(item)

    _recursive_replace(data)

    with open(dst_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def main():
    # Fix Windows GBK encoding issue with emoji output
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

    dry_run = "--dry" in sys.argv or "--preview" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")]

    if len(args) < 1:
        print("用法: python clean_for_share.py <源目录> [输出目录] [--dry]")
        print()
        print("示例:")
        print("  python clean_for_share.py C:\\Users\\Administrator\\Desktop\\TG_AUTO_ADS")
        print("  python clean_for_share.py C:\\Users\\Administrator\\Desktop\\TG_AUTO_ADS C:\\Users\\Administrator\\Desktop\\TG_AUTO_ADS_SHARE")
        print("  python clean_for_share.py C:\\Users\\Administrator\\Desktop\\TG_AUTO_ADS --dry  # 预览模式")
        sys.exit(1)

    src_dir = args[0]
    dst_dir = args[1] if len(args) > 1 else src_dir + "_SHARE"

    clean_directory(src_dir, dst_dir, dry_run=dry_run)


if __name__ == "__main__":
    main()
