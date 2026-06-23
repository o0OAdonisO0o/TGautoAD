#!/usr/bin/env python3
"""
TG Auto Ad - 多账号管理工具 v3
===============================
自由增删账号、登录认证、连接测试、状态查看

用法:
  python manage.py list                    列出所有账号
  python manage.py add                      交互式添加账号
  python manage.py remove <名称>            删除账号
  python manage.py login <名称>             登录指定账号
  python manage.py login --all              登录所有未登录账号
  python manage.py test <名称>              测试账号连接
  python manage.py enable <名称>            启用账号
  python manage.py disable <名称>           禁用账号
  python manage.py status                   查看所有账号状态
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

# Windows UTF-8
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).parent.resolve()
USER_DATA_DIR = BASE_DIR / "user_data"
ACCOUNTS_FILE = USER_DATA_DIR / "accounts.json"
DATA_DIR = USER_DATA_DIR / "data"

# ============================================================
# 配置加载/保存
# ============================================================
def load_accounts():
    if not ACCOUNTS_FILE.exists():
        return {"_version": 3, "global": {}, "accounts": []}
    with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_accounts(data):
    with open(ACCOUNTS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def ensure_data_dir(name):
    """确保账号数据目录存在"""
    d = DATA_DIR / name
    d.mkdir(parents=True, exist_ok=True)
    return d


# ============================================================
# 命令: list
# ============================================================
def cmd_list():
    data = load_accounts()
    accounts = data.get("accounts", [])
    if not accounts:
        print("📭 暂无账号，请使用 add 添加")
        return

    print(f"\n{'='*65}")
    print(f"  📋 账号列表（共 {len(accounts)} 个）")
    print(f"{'='*65}")
    for i, acc in enumerate(accounts):
        status = "✅ 启用" if acc.get("enabled", True) else "⏸️  禁用"
        session_ok = (DATA_DIR / acc["name"] / "session.session").exists()
        login_status = "🔑 已登录" if session_ok else "❌ 未登录"
        stats = acc.get("stats", {})
        total = stats.get("total_sent", 0)
        last = stats.get("last_run", "从未")
        if last and last != "从未":
            try:
                last = last[:19].replace("T", " ")
            except Exception:
                pass
        print(f"  {i+1}. {acc['name']}  |  {status}  |  {login_status}")
        print(f"     📱 {acc.get('phone', 'N/A')}  |  📤 累计发送: {total}  |  🕐 上次: {last}")
        if acc.get("note"):
            print(f"     📝 {acc['note']}")
    print(f"{'='*65}\n")


# ============================================================
# 命令: add
# ============================================================
def cmd_add(args):
    data = load_accounts()
    global_cfg = data.get("global", {})

    print("\n" + "="*55)
    print("  ➕ 添加新账号")
    print("="*55)

    # 名称
    name = args.name
    if not name:
        while True:
            name = input("  账号名称 (如 DAYU-2): ").strip()
            if not name:
                print("  ⚠️  名称不能为空")
                continue
            if any(a["name"] == name for a in data.get("accounts", [])):
                print(f"  ⚠️  账号 [{name}] 已存在！")
                continue
            break

    # 已存在检查
    if any(a["name"] == name for a in data.get("accounts", [])):
        print(f"  ❌ 账号 [{name}] 已存在！")
        return

    # 手机号
    phone = args.phone
    if not phone:
        while True:
            phone = input("  手机号 (国际格式 +1xxx): ").strip()
            if phone.startswith("+") and len(phone) > 6:
                break
            print("  ⚠️  请输入国际格式手机号，如 +19109360031")

    # API 凭据（v4: 每账号必须独立申请，不允许共用）
    api_id = args.api_id
    api_hash = args.api_hash
    if not api_id:
        while True:
            try:
                api_id = int(input("  API ID (每个账号独立申请): ").strip())
                break
            except ValueError:
                print("  ⚠️  API ID 必须是数字，请从 my.telegram.org 获取")
    if not api_hash:
        while True:
            api_hash = input("  API Hash: ").strip()
            if len(api_hash) >= 20:
                break
            print("  ⚠️  API Hash 长度不正确，请从 my.telegram.org 获取")

    # 代理（可选）
    use_global_proxy = True
    if global_cfg.get("proxy"):
        ans = input("  使用全局代理？(Y/n): ").strip().lower()
        use_global_proxy = ans != "n"

    proxy = args.proxy
    if not use_global_proxy:
        if not proxy:
            proxy = input("  代理地址 (socks5://ip:port): ").strip()

    # 备注
    note = args.note or input("  备注 (可选): ").strip()

    # 构建账号
    account = {
        "name": name,
        "phone": phone,
        "enabled": True,
        "api_id": api_id or None,
        "api_hash": api_hash or None,
        "proxy": proxy or None,
        "note": note,
        "stats": {
            "total_sent": 0,
            "last_run": None,
        }
    }

    # 去 None
    account = {k: v for k, v in account.items() if v is not None or k in ("api_id", "api_hash", "proxy", "note")}

    data.setdefault("accounts", []).append(account)
    save_accounts(data)

    # 创建数据目录
    ensure_data_dir(name)

    print(f"\n  ✅ 账号 [{name}] 添加成功！")
    print(f"  📱 手机号: {phone}")
    print(f"  💡 下一步: python manage.py login {name}")
    print()


# ============================================================
# 命令: remove
# ============================================================
def cmd_remove(args):
    data = load_accounts()
    name = args.name
    accounts = data.get("accounts", [])

    target = next((a for a in accounts if a["name"] == name), None)
    if not target:
        print(f"  ❌ 账号 [{name}] 不存在")
        return

    # 确认
    confirm = input(f"  ⚠️  确定要删除账号 [{name}] ({target['phone']})？此操作不可撤销！(yes/no): ").strip().lower()
    if confirm != "yes":
        print("  已取消")
        return

    data["accounts"] = [a for a in accounts if a["name"] != name]
    save_accounts(data)

    # 删除数据目录
    import shutil
    acc_dir = DATA_DIR / name
    if acc_dir.exists():
        shutil.rmtree(str(acc_dir))
        print(f"  🗑️  已删除数据目录: {acc_dir}")

    print(f"  ✅ 账号 [{name}] 已删除")


# ============================================================
# 命令: login
# ============================================================
def cmd_login(args):
    if args.all:
        # 登录所有未登录的账号
        data = load_accounts()
        for acc in data.get("accounts", []):
            if not acc.get("enabled", True):
                continue
            session_file = DATA_DIR / acc["name"] / "session.session"
            if session_file.exists():
                print(f"  ⏭️  [{acc['name']}] 已登录，跳过")
                continue
            asyncio.run(_do_login(acc["name"]))
        return

    name = args.name
    data = load_accounts()
    target = next((a for a in data.get("accounts", []) if a["name"] == name), None)
    if not target:
        print(f"  ❌ 账号 [{name}] 不存在")
        return

    asyncio.run(_do_login(name))


async def _do_login(name):
    """登录指定账号"""
    from telethon import TelegramClient

    data = load_accounts()
    account = next((a for a in data.get("accounts", []) if a["name"] == name), None)
    if not account:
        print(f"  ❌ 账号 [{name}] 不存在")
        return

    global_cfg = data.get("global", {})
    api_id = account.get("api_id")
    api_hash = account.get("api_hash")
    phone = account["phone"]
    proxy_url = account.get("proxy") or global_cfg.get("proxy")

    if not api_id or not api_hash:
        print(f"  ❌ 缺少独立的 API 凭据（v4 要求每账号必须有自己的 api_id/api_hash）")
        print(f"     💡 请到 https://my.telegram.org 为该账号单独申请")
        return

    # 解析代理
    proxy = None
    if proxy_url:
        parsed = urlparse(proxy_url)
        if parsed.scheme in ("socks5", "socks5h"):
            proxy = ("socks5", parsed.hostname, parsed.port)
        elif parsed.scheme in ("http", "https"):
            proxy = ("http", parsed.hostname, parsed.port)

    session_path = str(DATA_DIR / name / "session")

    print(f"\n  🔐 正在登录: {name} ({phone})")
    print(f"  🌐 代理: {proxy_url or '无'}")

    async with TelegramClient(session_path, api_id, api_hash,
                               proxy=proxy, system_lang_code="en") as client:
        try:
            await client.connect()

            if await client.is_user_authorized():
                me = await client.get_me()
                print(f"  ✅ 已是登录状态！用户: {me.first_name} (@{me.username}) ID: {me.id}")
                return

            # 发送验证码
            sent = await client.send_code_request(phone)
            print(f"  ✉️  验证码已发送到 Telegram App，请查收")

            code = input(f"  ⌨️  请输入 [{name}] 的验证码: ").strip()
            if not code:
                print("  ❌ 未输入验证码，已取消")
                return

            try:
                await client.sign_in(phone=phone, code=code,
                                     phone_code_hash=sent.phone_code_hash)
            except Exception as sign_err:
                err_str = str(sign_err).lower()
                if "password" in err_str or "2fa" in err_str:
                    password = input("  🔒 需要两步验证密码: ").strip()
                    await client.sign_in(password=password)
                else:
                    raise

            me = await client.get_me()
            print(f"  ✅ 登录成功！用户: {me.first_name} (@{me.username}) ID: {me.id}")
            print(f"  💾 Session 已保存到: {session_path}.session")

        except Exception as e:
            print(f"  ❌ 登录失败: {e}")


# ============================================================
# 命令: test
# ============================================================
def cmd_test(args):
    asyncio.run(_do_test(args.name))


async def _do_test(name):
    """测试账号连接"""
    from telethon import TelegramClient

    data = load_accounts()
    account = next((a for a in data.get("accounts", []) if a["name"] == name), None)
    if not account:
        print(f"  ❌ 账号 [{name}] 不存在")
        return

    global_cfg = data.get("global", {})
    api_id = account.get("api_id")
    api_hash = account.get("api_hash")
    proxy_url = account.get("proxy") or global_cfg.get("proxy")

    if not api_id or not api_hash:
        print(f"  ❌ 缺少独立的 API 凭据（v4 要求每账号必须有自己的 api_id/api_hash）")
        return

    proxy = None
    if proxy_url:
        parsed = urlparse(proxy_url)
        if parsed.scheme in ("socks5", "socks5h"):
            proxy = ("socks5", parsed.hostname, parsed.port)
        elif parsed.scheme in ("http", "https"):
            proxy = ("http", parsed.hostname, parsed.port)

    session_path = str(DATA_DIR / name / "session")

    print(f"\n  🔍 测试账号: {name}")

    async with TelegramClient(session_path, api_id, api_hash,
                               proxy=proxy, system_lang_code="en") as client:
        try:
            await client.connect()
            print(f"  ✅ 连接成功")

            if not await client.is_user_authorized():
                print(f"  ⚠️  未登录！请先运行: python manage.py login {name}")
                return

            me = await client.get_me()
            print(f"  ✅ 已登录: {me.first_name} (ID: {me.id})")

            # 获取群组统计
            from telethon.tl.types import Chat, Channel
            group_count = 0
            async for dialog in client.iter_dialogs():
                if isinstance(dialog.entity, (Chat, Channel)):
                    group_count += 1
            print(f"  📊 群组/频道数: {group_count}")

            # 加载黑名单
            banned_file = DATA_DIR / name / "banned_groups.json"
            banned_count = 0
            if banned_file.exists():
                with open(banned_file, "r", encoding="utf-8") as f:
                    banned_count = len(json.load(f))

            # 加载状态
            state_file = DATA_DIR / name / "state.json"
            total_sent = 0
            if state_file.exists():
                with open(state_file, "r", encoding="utf-8") as f:
                    total_sent = json.load(f).get("total_sent", 0)

            print(f"  📤 累计发送: {total_sent}")
            print(f"  🚫 黑名单群组: {banned_count}")
            print(f"  🎯 实际可发送: ~{group_count - banned_count}")
            print(f"  ✅ 测试通过！\n")

        except Exception as e:
            print(f"  ❌ 连接失败: {e}\n")


# ============================================================
# 命令: enable / disable
# ============================================================
def cmd_enable(args):
    _toggle_account(args.name, True)


def cmd_disable(args):
    _toggle_account(args.name, False)


def _toggle_account(name, enabled):
    data = load_accounts()
    for acc in data.get("accounts", []):
        if acc["name"] == name:
            acc["enabled"] = enabled
            save_accounts(data)
            status = "启用 ✅" if enabled else "禁用 ⏸️"
            print(f"  账号 [{name}] 已{status}")
            return
    print(f"  ❌ 账号 [{name}] 不存在")


# ============================================================
# 命令: status
# ============================================================
def cmd_status():
    """查看所有账号详细状态"""
    data = load_accounts()
    accounts = data.get("accounts", [])
    global_cfg = data.get("global", {})

    print(f"\n{'='*65}")
    print(f"  📊 系统状态")
    print(f"{'='*65}")
    print(f"  🌐 全局代理: {global_cfg.get('proxy', '未设置')}")
    print(f"  🔑 全局 API ID: {global_cfg.get('api_id', '未设置')}")
    print(f"  📡 发送间隔: {global_cfg.get('send_interval_seconds', 3)}秒/条")
    print(f"  🔄 账号间隔: {global_cfg.get('account_interval_seconds', 5)}秒/账号")
    print(f"  ⏱️  去重窗口: {global_cfg.get('dedup_minutes', 60)}分钟")

    if not accounts:
        print(f"\n  📭 暂无账号")
        print(f"{'='*65}\n")
        return

    print(f"\n  📋 账号详情（共 {len(accounts)} 个）")
    print(f"  {'─'*60}")

    total_all_sent = 0
    for i, acc in enumerate(accounts):
        name = acc["name"]
        enabled = acc.get("enabled", True)
        phone = acc.get("phone", "N/A")
        session_ok = (DATA_DIR / name / "session.session").exists()

        state_file = DATA_DIR / name / "state.json"
        total_sent = 0
        last_run = "从未"
        if state_file.exists():
            with open(state_file, "r", encoding="utf-8") as f:
                st = json.load(f)
                total_sent = st.get("total_sent", 0)
                last_run = st.get("last_run", "从未")
        total_all_sent += total_sent

        banned_file = DATA_DIR / name / "banned_groups.json"
        banned_count = 0
        if banned_file.exists():
            with open(banned_file, "r", encoding="utf-8") as f:
                banned_count = len(json.load(f))

        status_icon = "✅" if enabled else "⏸️"
        login_icon = "🔑" if session_ok else "❌"

        if last_run and last_run != "从未":
            try:
                last_run = last_run[:19].replace("T", " ")
            except Exception:
                pass

        print(f"  {status_icon} {login_icon} [{name}]  ({phone})")
        print(f"     📤 累计: {total_sent}  |  🚫 黑名单: {banned_count}  |  🕐 {last_run}")
        if acc.get("note"):
            print(f"     📝 {acc['note']}")

    print(f"  {'─'*60}")
    print(f"  📊 全部累计发送: {total_all_sent}")
    print(f"{'='*65}\n")


# ============================================================
# 主入口
# ============================================================
def main():
    parser = argparse.ArgumentParser(
        description="TG Auto Ad - 多账号管理工具 v3",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
命令示例:
  python manage.py list             列出所有账号
  python manage.py add              交互式添加账号
  python manage.py add --name DAYU-2 --phone +1234567890
  python manage.py remove DAYU-2    删除账号
  python manage.py login DAYU-2     登录账号
  python manage.py login --all      登录所有未登录账号
  python manage.py test DAYU-2      测试连接
  python manage.py enable DAYU-2    启用账号
  python manage.py disable DAYU-2   禁用账号
  python manage.py status           查看状态
        """
    )

    subparsers = parser.add_subparsers(dest="command", help="可用命令")

    # list
    subparsers.add_parser("list", help="列出所有账号")

    # add
    p_add = subparsers.add_parser("add", help="添加新账号")
    p_add.add_argument("--name", help="账号名称")
    p_add.add_argument("--phone", help="手机号（国际格式）")
    p_add.add_argument("--api-id", type=int, help="API ID（可选，默认使用全局）")
    p_add.add_argument("--api-hash", help="API Hash（可选）")
    p_add.add_argument("--proxy", help="代理地址（可选）")
    p_add.add_argument("--note", help="备注")

    # remove
    p_rm = subparsers.add_parser("remove", help="删除账号")
    p_rm.add_argument("name", help="账号名称")

    # login
    p_login = subparsers.add_parser("login", help="登录账号")
    p_login.add_argument("name", nargs="?", help="账号名称（--all 则登录全部）")
    p_login.add_argument("--all", action="store_true", help="登录所有未登录账号")

    # test
    p_test = subparsers.add_parser("test", help="测试账号连接")
    p_test.add_argument("name", help="账号名称")

    # enable
    p_en = subparsers.add_parser("enable", help="启用账号")
    p_en.add_argument("name", help="账号名称")

    # disable
    p_dis = subparsers.add_parser("disable", help="禁用账号")
    p_dis.add_argument("name", help="账号名称")

    # status
    subparsers.add_parser("status", help="查看所有账号状态")

    args = parser.parse_args()

    if args.command == "list" or args.command is None:
        cmd_list()
    elif args.command == "add":
        cmd_add(args)
    elif args.command == "remove":
        cmd_remove(args)
    elif args.command == "login":
        cmd_login(args)
    elif args.command == "test":
        cmd_test(args)
    elif args.command == "enable":
        cmd_enable(args)
    elif args.command == "disable":
        cmd_disable(args)
    elif args.command == "status":
        cmd_status()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
