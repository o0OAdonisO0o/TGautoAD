"""
Telegram 多账号登录脚本 v4
=========================
支持从 accounts.json 读取账号配置并交互式登录。
v4: 强制每账号独立 API 凭据（不允许多账号共用），与 tg_sender v4 保持一致。

用法:
  python login.py             登录所有未登录账号
  python login.py DAYU-2      登录指定账号
  python login.py --all       登录所有账号（含已登录的刷新）
"""
import asyncio
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).parent.resolve()
USER_DATA_DIR = BASE_DIR / "user_data"
ACCOUNTS_FILE = USER_DATA_DIR / "accounts.json"
DATA_DIR = USER_DATA_DIR / "data"


def load_accounts():
    if not ACCOUNTS_FILE.exists():
        print(f"❌ 账号配置文件不存在: {ACCOUNTS_FILE}")
        sys.exit(1)
    with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def parse_proxy(proxy_url):
    if not proxy_url:
        return None
    parsed = urlparse(proxy_url.strip())
    if parsed.scheme in ("socks5", "socks5h"):
        return ("socks5", parsed.hostname, parsed.port)
    elif parsed.scheme in ("http", "https"):
        return ("http", parsed.hostname, parsed.port)
    return None


async def login_account(account, global_cfg, force=False):
    """登录单个账号"""
    from telethon import TelegramClient

    name = account["name"]
    phone = account["phone"]
    api_id = account.get("api_id")
    api_hash = account.get("api_hash")
    proxy_url = account.get("proxy") or global_cfg.get("proxy")
    proxy = parse_proxy(proxy_url) if proxy_url else None

    if not api_id or not api_hash:
        print(f"  ❌ [{name}] 缺少独立的 API 凭据（v4 要求每账号必须有自己的 api_id/api_hash）")
        print(f"     💡 请到 https://my.telegram.org 为该账号单独申请")
        return False

    session_path = str((DATA_DIR / name / "session").with_suffix(""))

    print(f"\n{'─'*50}")
    print(f"  🔐 [{name}] {phone}")

    async with TelegramClient(session_path, api_id, api_hash,
                               proxy=proxy, system_lang_code="en") as client:
        try:
            await client.connect()

            if not force and await client.is_user_authorized():
                me = await client.get_me()
                print(f"  ✅ 已是登录状态: {me.first_name} (@{me.username})")
                return True

            if force:
                print(f"  🔄 强制重新登录...")

            # 发送验证码
            sent = await client.send_code_request(phone)
            print(f"  ✉️  验证码已发送，请查看 Telegram App")

            code = input(f"  ⌨️  请输入 [{name}] 的验证码: ").strip()
            if not code:
                print("  ❌ 取消")
                return False

            try:
                await client.sign_in(phone=phone, code=code,
                                     phone_code_hash=sent.phone_code_hash)
            except Exception as e:
                if "password" in str(e).lower() or "2fa" in str(e).lower():
                    pwd = input(f"  🔒 两步验证密码: ").strip()
                    await client.sign_in(password=pwd)
                else:
                    raise

            me = await client.get_me()
            print(f"  ✅ 登录成功！{me.first_name} (@{me.username}) ID: {me.id}")
            print(f"  💾 Session: {session_path}.session")
            return True

        except Exception as e:
            print(f"  ❌ 失败: {e}")
            return False


async def main():
    import argparse
    parser = argparse.ArgumentParser(description="TG 多账号登录脚本 v4")
    parser.add_argument("account", nargs="?", help="指定账号名称")
    parser.add_argument("--all", action="store_true", help="登录所有账号")
    parser.add_argument("--force", action="store_true", help="强制重新登录")
    args = parser.parse_args()

    data = load_accounts()
    global_cfg = data.get("global", {})
    accounts = data.get("accounts", [])

    if not accounts:
        print("📭 暂无账号，请先使用 manage.py add 添加")
        return

    if args.account:
        # 登录指定账号
        target = next((a for a in accounts if a["name"] == args.account), None)
        if not target:
            print(f"❌ 账号 [{args.account}] 不存在")
            return
        await login_account(target, global_cfg, force=args.force)
        return

    # 登录所有
    for acc in accounts:
        skip = not args.all and (DATA_DIR / acc["name"] / "session.session").exists()
        if skip:
            print(f"  ⏭️  [{acc['name']}] 已登录，跳过（用 --all 强制全部）")
            continue
        await login_account(acc, global_cfg, force=args.force or args.all)


if __name__ == "__main__":
    asyncio.run(main())
