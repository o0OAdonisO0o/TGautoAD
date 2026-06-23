#!/usr/bin/env python3
"""
TG Auto Ad - Telegram 多账号自动群发 v4
===========================================
支持多个 Telegram 账号轮询发送广告到各自加入的群组。

v4 核心改进：
- 强制每账号独立 API 凭据（禁止共用）
- 支持从 ads/ 目录加载多条广告文案
- 去重窗口改为 70 分钟
- 可被 Web 控制面板调用
"""

import asyncio
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

# Windows 控制台 UTF-8
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# ============================================================
# 路径常量
# ============================================================
BASE_DIR = Path(__file__).parent.resolve()
USER_DATA_DIR = BASE_DIR / "user_data"
ACCOUNTS_FILE = USER_DATA_DIR / "accounts.json"
ADS_FILE = USER_DATA_DIR / "ads.txt"
ADS_DIR = USER_DATA_DIR / "ads"
ADS_CONFIG_FILE = ADS_DIR / "ads_config.json"
LOG_DIR = USER_DATA_DIR / "logs"
DATA_DIR = USER_DATA_DIR / "data"

# 确保日志目录
LOG_DIR.mkdir(exist_ok=True)

# v5 导入
from randomizer import SendingScheduler, random_group_subset, random_message_interval
from device_manager import get_telethon_device_args


# ============================================================
# 1. 配置加载
# ============================================================
def load_accounts_config():
    """加载 accounts.json 多账号配置"""
    if not ACCOUNTS_FILE.exists():
        print(f"[ERROR] 账号配置文件不存在: {ACCOUNTS_FILE}")
        print("[HINT] 请先执行: python manage.py add 添加账号")
        sys.exit(1)
    with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def get_enabled_accounts(data):
    """返回所有启用的账号列表"""
    return [a for a in data.get("accounts", []) if a.get("enabled", True)]


def resolve_credentials(account, global_cfg):
    """解析账号的 API 凭据和代理（v4: 强制每账号独立 API，不允许多账号共用）"""
    api_id = account.get("api_id")
    api_hash = account.get("api_hash")
    proxy_url = account.get("proxy") or global_cfg.get("proxy")

    if not api_id or not api_hash:
        raise ValueError(
            f"账号 [{account['name']}] 缺少独立的 API 凭据！\n"
            f"请到 https://my.telegram.org 为每个账号单独申请 api_id 和 api_hash，\n"
            f"然后使用控制面板或 manage.py add 添加时填入。"
        )
    return api_id, api_hash, proxy_url


def parse_proxy(proxy_url):
    """解析代理 URL → Telethon 格式"""
    if not proxy_url:
        return None
    proxy_url = proxy_url.strip()
    parsed = urlparse(proxy_url)
    scheme = (parsed.scheme or "").lower()
    host = parsed.hostname
    port = parsed.port
    if not host or not port:
        return None
    if scheme in ("socks5", "socks5h"):
        return ("socks5", host, port)
    elif scheme == "socks4":
        return ("socks4", host, port)
    elif scheme in ("http", "https"):
        return ("http", host, port)
    return None


# ============================================================
# 2. 广告文案加载
# ============================================================
def load_ads():
    """
    加载广告文案。
    优先从 ads/ 目录读取（v4 新模式），
    回退到 ads.txt 单文件模式（v3 兼容）。
    """
    # v4 新模式：ads/ 目录 + ads_config.json
    if ADS_CONFIG_FILE.exists():
        try:
            with open(ADS_CONFIG_FILE, "r", encoding="utf-8") as f:
                config = json.load(f)
            active_ads = [ad for ad in config.get("ads", []) if ad.get("enabled", True)]
            ads = []
            for ad in active_ads:
                fpath = ADS_DIR / ad["filename"]
                if fpath.exists():
                    content = fpath.read_text(encoding="utf-8").strip()
                    if content:
                        ads.append(content)
            if ads:
                return ads, config
        except Exception:
            pass

    # v3 兼容模式：ads.txt 单文件
    if not ADS_FILE.exists():
        print(f"[ERROR] 广告文件不存在: {ADS_FILE}")
        print("[HINT] 请在控制面板的「广告管理」中上传 .txt 广告文件，或手动创建 ads.txt")
        sys.exit(1)
    with open(ADS_FILE, "r", encoding="utf-8") as f:
        content = f.read().strip()
    if "===AD_SPLIT===" in content:
        ads = [ad.strip() for ad in content.split("===AD_SPLIT===") if ad.strip()]
    else:
        ads = [content]
    return ads, {"mode": "sequential", "current_index": 0, "specific_id": None}


# ============================================================
# 3. 每账号状态/历史/黑名单管理
# ============================================================
def _account_file(account_name, filename):
    """获取账号专属文件路径"""
    d = DATA_DIR / account_name
    d.mkdir(parents=True, exist_ok=True)
    return d / filename


def load_account_state(account_name):
    """加载账号发送状态"""
    f = _account_file(account_name, "state.json")
    if f.exists():
        with open(f, "r", encoding="utf-8") as fh:
            return json.load(fh)
    return {"last_ad_index": 0, "total_sent": 0, "last_run": None}


def save_account_state(account_name, state):
    """保存账号发送状态"""
    with open(_account_file(account_name, "state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def load_send_history(account_name):
    """加载账号去重历史"""
    f = _account_file(account_name, "send_history.json")
    if f.exists():
        try:
            with open(f, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            cutoff = (datetime.now() - timedelta(hours=24)).isoformat()
            cleaned = {k: v for k, v in data.items() if v > cutoff}
            if len(cleaned) != len(data):
                save_send_history(account_name, cleaned)
            return cleaned
        except Exception:
            pass
    return {}


def save_send_history(account_name, history):
    """保存去重历史"""
    with open(_account_file(account_name, "send_history.json"), "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def load_banned_groups(account_name):
    """加载账号黑名单"""
    f = _account_file(account_name, "banned_groups.json")
    if f.exists():
        try:
            with open(f, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            pass
    return []


def save_banned_groups(account_name, banned):
    """保存黑名单"""
    with open(_account_file(account_name, "banned_groups.json"), "w", encoding="utf-8") as f:
        json.dump(banned, f, ensure_ascii=False, indent=2)


# ============================================================
# 4. 单个账号的发送核心
# ============================================================
async def send_for_account(account, global_cfg, ads, force=False):
    """
    为单个账号执行群发任务。
    返回: dict { name, success, fail, skip, total_sent, error }
    """
    from telethon import TelegramClient
    from telethon.tl.types import Chat, Channel

    name = account["name"]
    phone = account.get("phone", "N/A")
    api_id, api_hash, proxy_url = resolve_credentials(account, global_cfg)
    proxy = parse_proxy(proxy_url) if proxy_url else None

    dedup_minutes = global_cfg.get("dedup_minutes", 60)
    send_interval = global_cfg.get("send_interval_seconds", 3)

    session_path = str(_account_file(name, "session").with_suffix(""))

    # v5: 设备数据
    device_data = account.get("device_data", {})
    device_kwargs = get_telethon_device_args(device_data) if device_data else {}
    device_kwargs["proxy"] = proxy
    device_kwargs.setdefault("device_model", "Samsung Galaxy S23+")
    device_kwargs.setdefault("system_version", "14")
    device_kwargs.setdefault("app_version", "10.12.0")
    device_kwargs.setdefault("system_lang_code", "en")

    result = {
        "name": name,
        "phone": phone,
        "success": 0,
        "fail": 0,
        "skip": 0,
        "total_sent": 0,
        "error": None,
        "groups_found": 0,
        "newly_banned": [],
    }

    print(f"\n{'─'*60}")
    print(f"  📱 [{name}] 开始处理...")
    print(f"     📞 {phone}  |  🌐 {proxy_url or '直连'}")

    client = TelegramClient(
        session_path, api_id, api_hash,
        **device_kwargs,
    )

    try:
        await client.connect()

        # 登录检查
        if not await client.is_user_authorized():
            result["error"] = "未登录"
            print(f"  ⚠️  [{name}] 未登录！请先执行: python manage.py login {name}")
            return result

        me = await client.get_me()
        print(f"  ✅ [{name}] 已登录: {me.first_name} (ID: {me.id})")

        # 获取群组
        all_dialogs = []
        async for dialog in client.iter_dialogs():
            if isinstance(dialog.entity, (Chat, Channel)):
                entity = dialog.entity
                title = getattr(entity, "title", getattr(entity, "name", "Unknown"))
                g_type = "group" if isinstance(entity, Chat) \
                    else ("channel" if getattr(entity, "broadcast", False) else "supergroup")
                all_dialogs.append({
                    "id": dialog.id,
                    "entity": entity,
                    "name": title,
                    "type": g_type,
                })

        # 过滤有发送权限的群组
        target_groups = []
        for g in all_dialogs:
            try:
                pfc = await client.get_permissions(g["entity"], me)
                if pfc and getattr(pfc, "send_messages", True) is not False:
                    target_groups.append(g)
            except Exception:
                pass

        result["groups_found"] = len(target_groups)
        print(f"  📊 [{name}] 可发送群组: {len(target_groups)}/{len(all_dialogs)}")

        if not target_groups:
            print(f"  📭 [{name}] 没有可发送的群组，跳过")
            return result

        # 加载状态/历史/黑名单
        state = load_account_state(name)
        history = load_send_history(name)
        banned_list = load_banned_groups(name)
        banned_ids = set(b["id"] for b in banned_list)


        # v6.3: 预检 — 打印第一条广告作为预览（实际发送时每群独立选）
        ad_index = state["last_ad_index"] % len(ads) if ads else 0
        preview_ad = ads[ad_index] if ads else ""
        print(f"  📝 [{name}] 共{len(ads)}条广告，模式=每群随机选择")
        if preview_ad:
            print(f"     首条预览: {preview_ad[:40].replace(chr(10), ' ')}...")

        # 预检：分类可发送/跳过
        ok_groups = []
        skipped_groups = []
        for g in target_groups:
            gid = g["id"]
            if gid in banned_ids:
                skipped_groups.append((g, "已禁言"))
                continue
            # 去重检查
            key = str(gid)
            if not force and key in history:
                last_sent_str = history[key]
                try:
                    last_sent = datetime.fromisoformat(last_sent_str)
                    elapsed = (datetime.now() - last_sent).total_seconds()
                    if elapsed < dedup_minutes * 60:
                        skipped_groups.append((g, f"距上次仅{int(elapsed/60)}分钟"))
                        continue
                except Exception:
                    pass
            ok_groups.append(g)

        # 打印预检
        print(f"     ✅ 可发送: {len(ok_groups)}  |  ⏭️ 跳过: {len(skipped_groups)}")
        for g, reason in skipped_groups:
            print(f"        🔸 [{g['type']}] {g['name']} — {reason}")

        if not ok_groups:
            state["last_run"] = datetime.now().isoformat()
            save_account_state(name, state)
            result["skip"] = len(skipped_groups)
            return result

        # v5: 随机群子集（每轮随机排除0-2个群）
        ok_groups = random_group_subset(ok_groups)

        # 执行发送
        batch_id = generate_batch_id()

        for i, g in enumerate(ok_groups):
            entity = g["entity"]
            group_name = g["name"]
            group_id = g["id"]
            # v6.3: 每群独立选广告（random choice if sequential, else by mode）
            import random as _rand
            current_ad = _rand.choice(ads) if ads else ""
            # 估算 ad_id（tg_sender 的 ads 是纯文本列表，没有 ID；用索引替代）
            current_ad_id = f"tg_{ad_index + i}" if ads else ""
            ad_preview = current_ad[:50].replace("\n", " ") if current_ad else "(空)"

            try:
                await client.send_message(entity, current_ad)
                print(f"     ✅ [{i+1}/{len(ok_groups)}] {group_name}")
                result["success"] += 1

                # 写去重
                history[str(group_id)] = datetime.now().isoformat()
                save_send_history(name, history)

                # 发送日志留存
                write_send_log({
                    "time": datetime.now().isoformat(),
                    "batch_id": batch_id,
                    "account": name,
                    "group_id": str(group_id),
                    "group_name": group_name,
                    "ad_id": current_ad_id,
                    "ad_preview": ad_preview,
                    "result": "success",
                    "error": None,
                })

                if i < len(ok_groups) - 1:
                    # v5: 随机消息间隔
                    msg_interval = random_message_interval(send_interval)
                    await asyncio.sleep(msg_interval)

            except Exception as e:
                err_msg = str(e)[:300]
                lower = err_msg.lower()

                if "missing message mapping" in lower:
                    print(f"     ✅ [{i+1}/{len(ok_groups)}] {group_name} (OK)")
                    result["success"] += 1
                    history[str(group_id)] = datetime.now().isoformat()
                    save_send_history(name, history)
                    write_send_log({
                        "time": datetime.now().isoformat(),
                        "batch_id": batch_id,
                        "account": name,
                        "group_id": str(group_id),
                        "group_name": group_name,
                        "ad_id": current_ad_id,
                        "ad_preview": ad_preview,
                        "result": "success",
                        "error": "missing message mapping (treated as OK)",
                    })

                elif any(kw in lower for kw in ("banned", "forbidden", "chat_write_forbidden")):
                    print(f"     ❌ [{i+1}/{len(ok_groups)}] {group_name} — 禁言，自动拉黑")
                    result["fail"] += 1
                    entry = {"id": group_id, "name": group_name, "banned_at": datetime.now().isoformat()}
                    if not any(b["id"] == group_id for b in banned_list):
                        banned_list.append(entry)
                        save_banned_groups(name, banned_list)
                    result["newly_banned"].append(group_name)
                    write_send_log({
                        "time": datetime.now().isoformat(),
                        "batch_id": batch_id,
                        "account": name,
                        "group_id": str(group_id),
                        "group_name": group_name,
                        "ad_id": current_ad_id,
                        "ad_preview": ad_preview,
                        "result": "fail",
                        "error": "banned or forbidden",
                    })

                elif any(kw in lower for kw in ("flood", "slow_mode", "flood_wait")):
                    print(f"     ⏱️  [{i+1}/{len(ok_groups)}] {group_name} — 限流")
                    result["fail"] += 1
                    await asyncio.sleep(10)
                    write_send_log({
                        "time": datetime.now().isoformat(),
                        "batch_id": batch_id,
                        "account": name,
                        "group_id": str(group_id),
                        "group_name": group_name,
                        "ad_id": current_ad_id,
                        "ad_preview": ad_preview,
                        "result": "fail",
                        "error": "rate limited: " + err_msg[:100],
                    })

                else:
                    print(f"     ❌ [{i+1}/{len(ok_groups)}] {group_name} — 失败")
                    result["fail"] += 1
                    write_send_log({
                        "time": datetime.now().isoformat(),
                        "batch_id": batch_id,
                        "account": name,
                        "group_id": str(group_id),
                        "group_name": group_name,
                        "ad_id": current_ad_id,
                        "ad_preview": ad_preview,
                        "result": "fail",
                        "error": err_msg[:200],
                    })

        # 更新状态（v6.3: 推进已发送群数而非固定+1）
        if ads:
            state["last_ad_index"] = (ad_index + result["success"]) % len(ads)
        state["total_sent"] = state.get("total_sent", 0) + result["success"]
        state["last_run"] = datetime.now().isoformat()
        save_account_state(name, state)
        result["total_sent"] = state["total_sent"]
        result["skip"] += len(skipped_groups)

    except Exception as e:
        result["error"] = str(e)[:200]
        print(f"  ❌ [{name}] 错误: {result['error']}")

    finally:
        await client.disconnect()

    return result


# ============================================================
# 5. 日志记录
# ============================================================
def log_account_result(result):
    """记录账号执行结果到日志"""
    today = datetime.now().strftime("%Y-%m-%d")
    log_file = LOG_DIR / f"multi_send_{today}.log"
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = (f"{ts} | [{result['name']}] "
            f"success={result['success']} fail={result['error']}"
            f"skip={result['skip']} total={result['total_sent']}")
    if result.get("error"):
        line += f" error={result['error']}"
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def generate_batch_id():
    """生成批次 ID"""
    import uuid
    return f"batch_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"


def write_send_log(entry: dict):
    """将单条发送记录追加到 logs/send_log_YYYY-MM-DD.jsonl"""
    import json as _json
    today = datetime.now().strftime("%Y-%m-%d")
    log_path = LOG_DIR / f"send_log_{today}.jsonl"
    line = _json.dumps(entry, ensure_ascii=False) + "\n"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line)


# ============================================================
# 6. 测试模式
# ============================================================
async def run_test_mode():
    """测试模式：对每个账号做预检，不发送"""
    from telethon import TelegramClient
    from telethon.tl.types import Chat, Channel

    data = load_accounts_config()
    global_cfg = data.get("global", {})
    accounts = get_enabled_accounts(data)

    if not accounts:
        print("📭 没有启用的账号")
        return

    for acc in accounts:
        name = acc["name"]
        api_id, api_hash, proxy_url = resolve_credentials(acc, global_cfg)
        proxy = parse_proxy(proxy_url) if proxy_url else None
        session_path = str(_account_file(name, "session").with_suffix(""))

        print(f"\n{'─'*55}")
        print(f"  🔍 [{name}] 测试中...")

        try:
            async with TelegramClient(session_path, api_id, api_hash,
                                       proxy=proxy, system_lang_code="en") as client:
                await client.connect()
                if not await client.is_user_authorized():
                    print(f"  ⚠️  [{name}] 未登录")
                    continue
                me = await client.get_me()
                print(f"  ✅ [{name}] 已登录: {me.first_name}")

                all_dialogs = []
                async for dialog in client.iter_dialogs():
                    if isinstance(dialog.entity, (Chat, Channel)):
                        entity = dialog.entity
                        title = getattr(entity, "title", getattr(entity, "name", "Unknown"))
                        g_type = "group" if isinstance(entity, Chat) \
                            else ("channel" if getattr(entity, "broadcast", False) else "supergroup")
                        all_dialogs.append({
                            "id": dialog.id, "entity": entity,
                            "name": title, "type": g_type,
                        })

                # 权限过滤 + 预检
                target = []
                for g in all_dialogs:
                    try:
                        pfc = await client.get_permissions(g["entity"], me)
                        if pfc and getattr(pfc, "send_messages", True) is not False:
                            target.append(g)
                    except Exception:
                        pass

                history = load_send_history(name)
                banned = load_banned_groups(name)
                banned_ids = set(b["id"] for b in banned)

                ok = 0
                skip_banned = 0
                skip_dedup = 0
                for g in target:
                    if g["id"] in banned_ids:
                        skip_banned += 1
                    elif str(g["id"]) in history:
                        skip_dedup += 1
                    else:
                        ok += 1

                state = load_account_state(name)
                print(f"  📊 群组: {len(target)}  |  ✅ 可发: {ok}  |  🚫 禁言: {skip_banned}  |  ⏱️ 去重: {skip_dedup}")
                print(f"  📤 累计发送: {state.get('total_sent', 0)}")
        except Exception as e:
            print(f"  ❌ [{name}] 测试失败: {e}")

    print(f"\n{'='*55}")
    print("  测试完成（未发送任何消息）")
    print(f"{'='*55}\n")


# ============================================================
# 7. 主入口
# ============================================================
async def main():
    import argparse
    parser = argparse.ArgumentParser(
        description="TG Auto Ad v4 - 多账号自动群发",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python tg_sender.py              正常发送（所有启用账号）
  python tg_sender.py --test       测试模式（只预检，不发消息）
  python tg_sender.py --force      强制发送（忽略去重，慎用）
  python tg_sender.py --account DAYU-1  只发送指定账号
        """
    )
    parser.add_argument("--test", action="store_true", help="测试模式：只预检不发送")
    parser.add_argument("--force", action="store_true", help="强制发送（忽略去重限制）")
    parser.add_argument("--account", type=str, help="只发送指定账号（多账号用逗号分隔）")
    args = parser.parse_args()

    # 加载配置
    data = load_accounts_config()
    global_cfg = data.get("global", {})
    ads, ads_config = load_ads()
    account_interval = global_cfg.get("account_interval_seconds", 5)

    print(f"\n{'='*60}")
    print(f"  🚀 TG Auto Ad v4 - 多账号群发")
    print(f"  📅 启动时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  📝 广告数量: {len(ads)}")
    print(f"  🌐 代理: {global_cfg.get('proxy', '无')}")
    print(f"{'='*60}")

    # 筛选账号
    if args.account:
        names = [n.strip() for n in args.account.split(",")]
        all_accounts = data.get("accounts", [])
        accounts = [a for a in all_accounts if a["name"] in names]
        if not accounts:
            print(f"  ❌ 未找到指定账号: {args.account}")
            return
    else:
        accounts = get_enabled_accounts(data)

    if not accounts:
        print("  📭 没有启用的账号！")
        print("  💡 请使用: python manage.py add 添加账号")
        return

    print(f"  👤 本次执行账号: {', '.join(a['name'] for a in accounts)} ({len(accounts)}个)")
    print()

    # 测试模式
    if args.test:
        await run_test_mode()
        return

    # ---- 依次执行每个账号 ----
    all_results = []
    grand_success = 0
    grand_fail = 0
    grand_skip = 0
    grand_total_sent = 0

    for i, acc in enumerate(accounts):
        result = await send_for_account(acc, global_cfg, ads, force=args.force)
        all_results.append(result)
        log_account_result(result)

        grand_success += result["success"]
        grand_fail += result["fail"]
        grand_skip += result["skip"]
        grand_total_sent = max(grand_total_sent, result.get("total_sent", 0))  # use last

        # 账号间间隔
        if i < len(accounts) - 1:
            print(f"  ⏳ 冷却 {account_interval} 秒后处理下一个账号...")
            await asyncio.sleep(account_interval)

    # ---- 最终汇总 ----
    print(f"\n{'='*60}")
    print(f"  🏁 全部账号执行完毕！")
    print(f"{'='*60}")
    for r in all_results:
        status = "✅" if not r.get("error") else "❌"
        print(f"  {status} {r['name']}: 成功={r['success']}  失败={r['fail']}  跳过={r['skip']}  累计={r.get('total_sent',0)}")
        if r.get("error"):
            print(f"     错误: {r['error']}")
        if r.get("newly_banned"):
            print(f"     新拉黑: {', '.join(r['newly_banned'])}")
    print(f"  {'─'*55}")
    print(f"  📊 总计: 成功={grand_success}  失败={grand_fail}  跳过={grand_skip}")
    print(f"  🕐 完成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    asyncio.run(main())
