#!/usr/bin/env python3
"""
TG Auto Ad v4 — Web 控制面板
=============================
Flask 后端 + 多账号群发管理
支持：账号管理、广告管理、发送控制、实时日志、设置修改
"""
import asyncio
import json
import os
import random
import sys
import time
import socket
import shutil
import threading
import traceback
import queue
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

# Windows UTF-8
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from flask import Flask, render_template, request, jsonify, send_from_directory, Response

# v5 新模块
from randomizer import SendingScheduler, FloodWaitController, normal_interval
# v6.1 行为模拟
from randomizer import get_behavior
from device_manager import generate_device_for_account, get_telethon_device_args, check_device_diversity
from ad_analyzer import analyze_ads, suggest_diversification

# ============================================================
# 路径常量
# ============================================================
BASE_DIR = Path(__file__).parent.resolve()
USER_DATA_DIR = BASE_DIR / "user_data"
ACCOUNTS_FILE = USER_DATA_DIR / "accounts.json"
ADS_DIR = USER_DATA_DIR / "ads"
ADS_CONFIG_FILE = ADS_DIR / "ads_config.json"
LOG_DIR = USER_DATA_DIR / "logs"
DATA_DIR = USER_DATA_DIR / "data"
TEMPLATES_DIR = BASE_DIR / "templates"
SCHEDULES_FILE = USER_DATA_DIR / "schedules.json"

# 确保目录存在
USER_DATA_DIR.mkdir(exist_ok=True)
ADS_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)
TEMPLATES_DIR.mkdir(exist_ok=True)

# Flask 应用
app = Flask(__name__, template_folder=str(TEMPLATES_DIR))

# ============================================================
# 日志队列（线程安全）
# ============================================================
log_queue = queue.Queue()
MAX_LOGS = 500
logs_store = []

# 待登录状态（Web 两步登录流程）
_pending_logins = {}  # name -> {"client": TelegramClient, "phone": str, "phone_code_hash": str, "loop": asyncio.AbstractEventLoop}

# 持久化登录事件循环（确保 step1/step2/step3 共用同一个 event loop）
_login_loop = None
_login_loop_thread = None

def _get_login_loop():
    """获取或创建持久化登录事件循环"""
    global _login_loop, _login_loop_thread
    if _login_loop is None or _login_loop.is_closed():
        _login_loop = asyncio.new_event_loop()
        _login_loop_thread = threading.Thread(target=_login_loop.run_forever, daemon=True)
        _login_loop_thread.start()
    return _login_loop


def _parse_proxy(proxy_url: str):
    """统一代理解析。支持 socks5:// socks5h:// http:// https://
    返回 None 或 Telethon 格式的 proxy tuple: ("socks5"|"http", host, port)
    """
    if not proxy_url:
        return None
    parsed = urlparse(proxy_url.strip())
    if not parsed.hostname or not parsed.port:
        return None
    scheme = parsed.scheme.lower()
    if scheme in ("socks5", "socks5h"):
        return ("socks5", parsed.hostname, parsed.port)
    elif scheme in ("http", "https"):
        return ("http", parsed.hostname, parsed.port)
    else:
        # 尝试兼容无 scheme 的格式
        return None


def _check_proxy(proxy: tuple) -> str | None:
    """预检代理连通性。返回 None=成功，否则返回错误描述"""
    if not proxy:
        return None
    host, port = proxy[1], proxy[2]
    try:
        s = socket.create_connection((host, port), timeout=3)
        s.close()
        return None
    except socket.timeout:
        return f"代理 {host}:{port} 连接超时，请确认代理软件（Clash/V2Ray）已启动"
    except ConnectionRefusedError:
        return f"代理 {host}:{port} 拒绝连接，请确认代理端口正确"
    except Exception as e:
        return f"代理 {host}:{port} 不可达: {e}"


def add_log(level, message, account=None):
    """添加一条日志"""
    entry = {
        "time": datetime.now().strftime("%H:%M:%S"),
        "level": level,
        "message": message,
        "account": account,
    }
    logs_store.append(entry)
    if len(logs_store) > MAX_LOGS:
        logs_store.pop(0)
    log_queue.put(entry)


# ============================================================
# 发送日志留存（独立归档）
# ============================================================
import uuid

SEND_LOG_DIR = LOG_DIR  # 复用 logs/ 目录

def generate_batch_id():
    """生成批次 ID：batch_YYYYMMDD_HHMMSS_uuid8"""
    return f"batch_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"


def write_send_log(entry: dict):
    """将单条发送记录追加到 logs/send_log_YYYY-MM-DD.jsonl。
    每条记录包含: time, batch_id, account, group_id, group_name, ad_id, ad_preview, result, error
    """
    today = datetime.now().strftime("%Y-%m-%d")
    log_path = SEND_LOG_DIR / f"send_log_{today}.jsonl"
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line)


def read_send_logs(date_str: str = None) -> list:
    """读取指定日期的发送日志，返回记录列表。
    date_str: YYYY-MM-DD，默认今天
    """
    if date_str is None:
        date_str = datetime.now().strftime("%Y-%m-%d")
    log_path = SEND_LOG_DIR / f"send_log_{date_str}.jsonl"
    if not log_path.exists():
        return []
    records = []
    with open(log_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return records


def list_send_log_files() -> list:
    """列出所有发送日志文件，按日期降序排列。"""
    files = sorted(SEND_LOG_DIR.glob("send_log_*.jsonl"), reverse=True)
    result = []
    for f in files:
        try:
            date_part = f.stem.replace("send_log_", "")
            size_kb = round(f.stat().st_size / 1024, 1)
            # 统计行数
            with open(f, "r", encoding="utf-8") as fh:
                line_count = sum(1 for _ in fh)
            result.append({"date": date_part, "path": str(f), "size_kb": size_kb, "lines": line_count})
        except Exception:
            continue
    return result


# ============================================================
# 配置管理
# ============================================================
def load_accounts_config():
    if not ACCOUNTS_FILE.exists():
        return {"_version": 3, "global": {
            "proxy": "socks5://127.0.0.1:7897",
            "send_interval_seconds": 3,
            "send_interval_min": 1,
            "send_interval_max": 30,
            "account_interval_seconds": 5,
            "dedup_minutes": 70
        }, "accounts": []}
    with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def save_accounts_config(data):
    with open(ACCOUNTS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def load_ads_config():
    """加载广告配置，如不存在则创建默认"""
    if ADS_CONFIG_FILE.exists():
        with open(ADS_CONFIG_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)
    else:
        config = {"ads": [], "mode": "sequential", "current_index": 0, "specific_id": None,
                  "send_mode": "text", "channel_ads": {"channel_username": "", "last_fetch": None, "messages": []}}
        save_ads_config(config)
    # 确保新字段存在（兼容旧配置）
    if "send_mode" not in config:
        config["send_mode"] = "text"
    if "channel_ads" not in config:
        config["channel_ads"] = {"channel_username": "", "last_fetch": None, "messages": []}
    # 同步文件系统中的 txt 文件
    _sync_ad_files(config)
    return config

def save_ads_config(config):
    with open(ADS_CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)

def _sync_ad_files(config):
    """同步 ads/ 目录下的 txt 文件到配置"""
    existing_ids = {ad["id"] for ad in config.get("ads", [])}
    existing_files = {ad["filename"] for ad in config.get("ads", [])}
    
    for f in ADS_DIR.glob("*.txt"):
        if f.name == "ads_config.json":
            continue
        if f.name not in existing_files:
            content = f.read_text(encoding="utf-8").strip()
            if content:
                ad_id = f"ad_{int(time.time()*1000)}_{f.stem}"
                config.setdefault("ads", []).append({
                    "id": ad_id,
                    "filename": f.name,
                    "name": f.stem,
                    "enabled": True,
                    "added_at": datetime.now().isoformat(),
                })
    
    # 清理已删除文件对应的配置
    current_files = {f.name for f in ADS_DIR.glob("*.txt") if f.name != "ads_config.json"}
    config["ads"] = [ad for ad in config.get("ads", []) if ad["filename"] in current_files]
    
    save_ads_config(config)

def get_active_ads(config):
    """获取启用的广告列表"""
    return [ad for ad in config.get("ads", []) if ad.get("enabled", True)]

def read_ad_content(filename):
    """读取广告文件内容"""
    fpath = ADS_DIR / filename
    if fpath.exists():
        raw = fpath.read_bytes()
        for enc in ("utf-8", "utf-8-sig", "gbk", "latin1"):
            try:
                return raw.decode(enc).strip()
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace").strip()
    return ""


# ============================================================
# 群组缓存
# ============================================================
def load_groups_cache(account_name):
    """加载账号群组缓存"""
    f = DATA_DIR / account_name / "groups.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def save_groups_cache(account_name, groups):
    """保存账号群组缓存"""
    d = DATA_DIR / account_name
    d.mkdir(parents=True, exist_ok=True)
    f = d / "groups.json"
    f.write_text(json.dumps(groups, ensure_ascii=False, indent=2), encoding="utf-8")


# ============================================================
# 定时任务
# ============================================================
def load_schedules():
    if SCHEDULES_FILE.exists():
        try:
            return json.loads(SCHEDULES_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def save_schedules(schedules):
    SCHEDULES_FILE.write_text(json.dumps(schedules, ensure_ascii=False, indent=2), encoding="utf-8")


# ============================================================
# 发送管理器
# ============================================================
class SenderManager:
    def __init__(self):
        self.status = "idle"  # idle, running, paused, stopping
        self.thread = None
        self.stop_flag = False
        self.pause_flag = False
        self.current_account = None
        self.current_group = None
        self.progress = {"total": 0, "done": 0, "account_index": 0}
        self.results = []
        # v5: 发送策略调度器
        self.scheduler = None  # 在 _run_sender 中按当前配置实例化
        # v5: 保活的 client 引用（长时间在线）
        self._keepalive_clients = {}  # account_name -> TelegramClient
        self._keepalive_lock = threading.Lock()
        # 定时任务后台线程
        self._schedule_thread = threading.Thread(target=self._schedule_loop, daemon=True)
        self._schedule_thread.start()

    def start(self, account_filter=None, ad_id=None):
        """
        account_filter: None=全部启用账号, list[str]=指定账号名列表
        ad_id: None=按ads_config规则, str=强制使用此广告
        """
        if self.status == "running":
            return False, "已在运行中"
        self.status = "running"
        self.stop_flag = False
        self.pause_flag = False
        self.results = []
        self.progress = {"total": 0, "done": 0, "account_index": 0}
        self.thread = threading.Thread(
            target=self._run_sender,
            kwargs={"account_filter": account_filter, "forced_ad_id": ad_id},
            daemon=True,
        )
        self.thread.start()
        label = "手动单次" if (account_filter or ad_id) else "全量"
        add_log("info", f"🚀 {label}发送任务已启动")
        return True, "已启动"

    def stop(self):
        if self.status not in ("running", "paused"):
            return False, "当前没有运行中的任务"
        self.status = "stopping"
        self.stop_flag = True
        self.pause_flag = False
        add_log("info", "⏹️ 正在停止群发任务...")
        return True, "正在停止"

    def pause(self):
        if self.status != "running":
            return False, "当前没有运行中的任务"
        self.status = "paused"
        self.pause_flag = True
        add_log("info", "⏸️ 群发任务已暂停")
        return True, "已暂停"

    def resume(self):
        if self.status != "paused":
            return False, "任务未处于暂停状态"
        self.status = "running"
        self.pause_flag = False
        add_log("info", "▶️ 群发任务已恢复")
        return True, "已恢复"

    async def _disconnect_keepalive_clients(self):
        """v5: 断开所有保活连接"""
        with self._keepalive_lock:
            clients = dict(self._keepalive_clients)
            self._keepalive_clients.clear()
        for name, client in clients.items():
            try:
                await client.disconnect()
                add_log("info", f"[{name}] 会话已关闭", name)
            except Exception:
                pass

    def _run_sender(self, account_filter=None, forced_ad_id=None):
        """后台线程运行发送"""
        try:
            asyncio.run(self._async_send(account_filter=account_filter, forced_ad_id=forced_ad_id))
        except Exception as e:
            add_log("error", f"发送异常: {e}")
            traceback.print_exc()
        finally:
            if self.status == "stopping":
                self.status = "idle"
                add_log("info", "⏹️ 群发任务已停止")
            elif self.status == "running":
                self.status = "idle"
                add_log("info", "✅ 群发任务已完成")

    def _schedule_loop(self):
        """定时任务检查循环（每分钟检查一次）"""
        while True:
            try:
                self._check_schedules()
            except Exception:
                pass
            time.sleep(60)

    def _check_schedules(self):
        """检查并执行到期定时任务（支持循环模式 + v6.4 结束时间）"""
        schedules = load_schedules()
        now = datetime.now()
        changed = False
        for s in schedules:
            if s.get("status") != "active":
                continue
            # v6.4: 检查是否超过结束时间
            valid_until = s.get("valid_until")
            if valid_until:
                try:
                    end_time = datetime.fromisoformat(valid_until)
                    if now >= end_time:
                        s["status"] = "expired"
                        add_log("info", f"⏰ 定时任务 [{s['name']}] 已达结束时间，自动停止")
                        changed = True
                        continue
                except Exception:
                    pass
            try:
                run_time = datetime.fromisoformat(s["run_at"])
            except Exception:
                continue
            if now >= run_time and now - run_time < timedelta(minutes=2):
                if self.status != "idle":
                    add_log("warning", f"定时任务 [{s['name']}] 因发送器正忙而跳过")
                    continue
                add_log("info", f"⏰ 定时任务触发: {s['name']}")
                is_recurring = s.get("type") == "recurring"
                interval_m = s.get("interval_minutes")
                if is_recurring and interval_m and interval_m > 0:
                    # v5: 使用正态分布随机化下次执行时间
                    next_interval = normal_interval(interval_m)
                    next_run = run_time + timedelta(minutes=next_interval)
                    # 如果已落后（长时间停摆），从 now 重新对齐
                    if next_run < now:
                        periods = int((now - run_time).total_seconds() / 60 / interval_m) + 1
                        next_run = run_time + timedelta(minutes=interval_m * periods)
                    s["run_at"] = next_run.isoformat()
                    s["last_run"] = now.isoformat()
                    add_log("info", f"🔄 下次执行: {next_run.strftime('%m-%d %H:%M')} (间隔{next_interval:.0f}分钟)")
                else:
                    # 一次性任务：标记完成
                    s["status"] = "done"
                    s["last_run"] = now.isoformat()
                changed = True
                # 启动发送
                acc_names = s.get("accounts", [])
                ad_id = s.get("ad_id")
                threading.Thread(
                    target=self._run_sender,
                    kwargs={"account_filter": acc_names if acc_names else None, "forced_ad_id": ad_id},
                    daemon=True,
                ).start()
        if changed:
            save_schedules(schedules)

    async def _async_send(self, account_filter=None, forced_ad_id=None):
        from telethon import TelegramClient
        from telethon.errors import FloodWaitError
        from telethon.tl.types import Chat, Channel

        data = load_accounts_config()
        global_cfg = data.get("global", {})
        all_accounts = data.get("accounts", [])
        if account_filter:
            filtered = [a for a in all_accounts if a.get("enabled", True) and a["name"] in account_filter]
            if not filtered:
                add_log("warning", "指定账号未找到或未启用")
                return
            accounts = filtered
        else:
            accounts = [a for a in all_accounts if a.get("enabled", True)]
        ads_config = load_ads_config()
        active_ads = get_active_ads(ads_config)
        ad_send_mode = ads_config.get("send_mode", "text")  # text 或 channel
        channel_ads_cfg = ads_config.get("channel_ads", {})
        send_mode = ads_config.get("mode", "sequential")

        # v6.4: 广告分组过滤 — 如果设置了活跃分组，仅使用该分组内的广告
        ad_groups = ads_config.get("ad_groups", [])
        active_group_id = ads_config.get("active_group_id")
        if active_group_id and ad_groups and active_ads:
            target_group = next((g for g in ad_groups if g.get("id") == active_group_id), None)
            if target_group:
                group_ad_ids = set(target_group.get("ad_ids", []))
                active_ads = [a for a in active_ads if a["id"] in group_ad_ids]
                add_log("info", f"📦 广告分组: [{target_group['name']}] ({len(active_ads)}条)")

        # 频道转发模式：准备频道消息列表
        channel_enabled_msgs = []
        if ad_send_mode == "channel":
            channel_username = channel_ads_cfg.get("channel_username", "")
            channel_enabled_msgs = [m for m in channel_ads_cfg.get("messages", []) if m.get("enabled", True)]
            if not channel_username:
                add_log("warning", "频道转发模式：未设置频道号")
                return
            if not channel_enabled_msgs:
                add_log("warning", "频道转发模式：没有启用的频道消息")
                return

        if not accounts:
            add_log("warning", "没有启用的账号")
            return
        if ad_send_mode == "text" and not active_ads:
            add_log("warning", "没有启用的广告文案")
            return
        if ad_send_mode == "channel" and not channel_enabled_msgs:
            add_log("warning", "频道转发模式：没有启用的频道消息")
            return

        dedup_minutes = global_cfg.get("dedup_minutes", 70)
        send_interval = global_cfg.get("send_interval_seconds", 3)
        account_interval = global_cfg.get("account_interval_seconds", 5)
        cycle_interval = global_cfg.get("cycle_interval_minutes", 70)
        # v6.3: 速度范围
        send_interval_min = global_cfg.get("send_interval_min", max(1, send_interval // 2))
        send_interval_max = global_cfg.get("send_interval_max", min(300, send_interval * 10))
        proxy_url = global_cfg.get("proxy", "socks5://127.0.0.1:7897")

        # 代理解析（支持 socks5/http）
        proxy = _parse_proxy(proxy_url)

        # v5: 初始化发送策略调度器（v6.3: 传入速度范围）
        self.scheduler = SendingScheduler(
            send_interval=send_interval,
            account_interval=account_interval,
            cycle_interval_minutes=cycle_interval,
            total_accounts=len(accounts),
            send_interval_min=send_interval_min,
            send_interval_max=send_interval_max,
        )

        # v5: 3.2 判断本轮是否跳过
        if self.scheduler.should_skip_this_round() and not account_filter:
            add_log("info", "🎲 随机跳过本轮发送（策略3.2）")
            return

        grand_success = 0
        grand_fail = 0
        grand_skip = 0
        batch_id = generate_batch_id()

        # v5: 3.3 本轮工作的账号（最多3个同时）
        working_accounts = self.scheduler.pick_working_accounts(accounts) if not account_filter else accounts
        add_log("info", f"本轮工作账号: {', '.join(a['name'] for a in working_accounts)} ({len(working_accounts)}/{len(accounts)})")

        for acc_idx, account in enumerate(working_accounts):
            if self.stop_flag:
                break
            while self.pause_flag and not self.stop_flag:
                await asyncio.sleep(1)
            if self.stop_flag:
                break

            name = account["name"]
            phone = account.get("phone", "N/A")

            # 强制每账号独立 API
            api_id = account.get("api_id")
            api_hash = account.get("api_hash")
            if not api_id or not api_hash:
                add_log("error", f"[{name}] 缺少独立 API 凭据，跳过", name)
                continue

            self.current_account = name
            self.progress["account_index"] = acc_idx
            add_log("info", f"[{name}] 开始处理 ({phone})", name)

            session_path = str((DATA_DIR / name / "session").with_suffix(""))

            # v5: 获取设备数据
            device_data = account.get("device_data", {})
            device_kwargs = get_telethon_device_args(device_data) if device_data else {}
            device_kwargs["proxy"] = proxy
            device_kwargs.setdefault("device_model", "Samsung Galaxy S23+")
            device_kwargs.setdefault("system_version", "14")
            device_kwargs.setdefault("app_version", "10.12.0")
            device_kwargs.setdefault("system_lang_code", "en")

            client = TelegramClient(
                session_path, api_id, api_hash,
                **device_kwargs,
            )

            try:
                await client.connect()
                if not await client.is_user_authorized():
                    add_log("error", f"[{name}] 未登录，请先在控制面板登录", name)
                    await client.disconnect()
                    continue

                me = await client.get_me()
                add_log("info", f"[{name}] 已登录 (ID: {me.id})", name)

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

                # 保存群组缓存
                gcache = []
                target_groups = []
                for g in all_dialogs:
                    try:
                        pfc_obj = await client.get_permissions(g["entity"], me)
                        pfc = bool(pfc_obj and getattr(pfc_obj, "send_messages", True) is not False)
                    except Exception:
                        pfc = False
                    gcache.append({
                        "id": g["id"],
                        "name": g["name"],
                        "type": g.get("type", "group"),
                        "can_send": pfc,
                    })
                    if pfc:
                        target_groups.append(g)
                save_groups_cache(name, gcache)

                add_log("info", f"[{name}] 可发送群组: {len(target_groups)}/{len(all_dialogs)}", name)

                if not target_groups:
                    await client.disconnect()
                    continue

                # 加载每账号状态
                dd = DATA_DIR / name
                dd.mkdir(parents=True, exist_ok=True)

                state = {}
                sf = dd / "state.json"
                if sf.exists():
                    state = json.loads(sf.read_text(encoding="utf-8"))

                history = {}
                hf = dd / "send_history.json"
                if hf.exists():
                    history = json.loads(hf.read_text(encoding="utf-8"))

                banned = []
                bf = dd / "banned_groups.json"
                if bf.exists():
                    banned = json.loads(bf.read_text(encoding="utf-8"))
                banned_ids = set(b["id"] for b in banned)

                # 频道模式：直接使用频道用户名字符串作为 from_peer（避免 entity 对象跨账号不兼容 CHANNEL_INVALID）
                channel_username = None
                if ad_send_mode == "channel":
                    channel_username = channel_ads_cfg.get("channel_username", "")
                    if not channel_username:
                        add_log("error", f"[{name}] 频道模式：未设置频道号", name)
                        await client.disconnect()
                        continue
                    add_log("info", f"[{name}] 频道模式: {channel_username}", name)
                    # v6.4: 频道模式下每群独立随机选消息（不再整轮同一条）
                elif forced_ad_id:
                    # 手动指定广告：整轮用同一条
                    specific_ad = next((a for a in active_ads if a["id"] == forced_ad_id), None)
                    if not specific_ad:
                        add_log("warning", f"[{name}] 未找到指定广告，跳过", name)
                        await client.disconnect()
                        continue
                    ad_text = read_ad_content(specific_ad["filename"])
                    current_ad_id = forced_ad_id
                    preview = ad_text[:50].replace("\n", " ") if ad_text else "(空)"
                    add_log("info", f"[{name}] 广告(指定): {preview}...", name)

                # 预检
                ok_groups = []
                skip_count = 0
                for g in target_groups:
                    gid = g["id"]
                    if gid in banned_ids:
                        skip_count += 1
                        continue
                    key = str(gid)
                    if key in history:
                        try:
                            last_sent = datetime.fromisoformat(history[key])
                            elapsed = (datetime.now() - last_sent).total_seconds()
                            if elapsed < dedup_minutes * 60:
                                skip_count += 1
                                continue
                        except Exception:
                            pass
                    ok_groups.append(g)

                # v5: 3.4 随机群子集（每轮随机排除0-2个群）
                if self.scheduler:
                    ok_groups = self.scheduler.randomize_groups(ok_groups)

                add_log("info", f"[{name}] 可发={len(ok_groups)} 跳过={skip_count}", name)

                # 发送
                success = 0
                fail = 0
                sent_gids = set()  # v6.1: 追踪本轮已发送的群ID，供已读穿插使用
                for i, g in enumerate(ok_groups):
                    while self.pause_flag and not self.stop_flag:
                        await asyncio.sleep(1)
                    if self.stop_flag:
                        break

                    self.current_group = g["name"]
                    self.progress["done"] = grand_success + grand_fail + i
                    self.progress["total"] = grand_success + grand_fail + len(ok_groups)

                    # v6.4: 每群独立选广告（频道模式也每群不同）
                    if ad_send_mode == "channel" and channel_username:
                        # 频道模式：每群独立随机选一条消息转发
                        import random as _random2
                        _chosen = _random2.choice(channel_enabled_msgs)
                        channel_msg_id = _chosen["id"]
                        current_ad_id = f"ch_{channel_msg_id}"
                        preview = _chosen.get("preview", "(频道消息)")[:50]
                    elif not forced_ad_id:
                        ad_text, current_ad_id = _pick_ad(active_ads, ads_config, send_mode, caller_idx=i)
                        preview = ad_text[:50].replace("\n", " ") if ad_text else "(空)"

                    try:
                        # v6.1: 策略1 — 发送前浏览群聊，模拟阅读行为
                        behavior = get_behavior()
                        if behavior.browse_before_send:
                            try:
                                browse_limit = behavior.browse_message_limit()
                                await client.get_messages(g["entity"], limit=browse_limit)
                                await asyncio.sleep(behavior.browse_delay())
                            except Exception:
                                pass  # 浏览失败不阻塞发送

                        # 根据模式选择发送方式
                        if ad_send_mode == "channel" and channel_username:
                            # v6.4: 使用用户名作为 from_peer（字符串，Telethon 内部自动解析，避免 entity 对象兼容问题）
                            await client.forward_messages(g["entity"], [channel_msg_id], from_peer=channel_username)
                        else:
                            await client.send_message(g["entity"], ad_text)

                        add_log("success", f"[{name}] ✅ [{i+1}/{len(ok_groups)}] {g['name']}", name)
                        success += 1
                        sent_gids.add(g["id"])  # v6.1: 追踪已发送群
                        history[str(g["id"])] = datetime.now().isoformat()
                        hf.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
                        # 发送日志留存
                        write_send_log({
                            "time": datetime.now().isoformat(),
                            "batch_id": batch_id,
                            "account": name,
                            "group_id": str(g["id"]),
                            "group_name": g["name"],
                            "ad_id": current_ad_id,
                            "ad_preview": preview,
                            "result": "success",
                            "error": None,
                        })

                        if i < len(ok_groups) - 1 and not self.stop_flag:
                            # v5: 3.5 随机消息间隔
                            msg_interval = self.scheduler.next_message_interval() if self.scheduler else send_interval
                            await asyncio.sleep(msg_interval)

                    except FloodWaitError as e:
                        # v6.5: 精确捕获 FloodWaitError，用 .seconds 精确获取 Telegram 要求的时间
                        wait_seconds = e.seconds
                        add_log("warning", f"[{name}] ⏱️ {g['name']} — Flood Wait {wait_seconds}s", name)
                        fail += 1
                        if self.scheduler:
                            self.scheduler.flood_ctrl.handle_flood(wait_seconds)
                            cooldown = self.scheduler.flood_ctrl.remaining_cooldown()
                            wait_final = min(cooldown, 300) if cooldown > 0 else 15 + self.scheduler.flood_ctrl.should_slow_down()
                            add_log("warning", f"[{name}] Flood退避等待 {wait_final:.0f}秒", name)
                            await asyncio.sleep(wait_final)
                            # v6.5: 睡完后重置冷却状态，防止残留影响后续群
                            self.scheduler.flood_ctrl._cooldown_until = time.time()
                        else:
                            await asyncio.sleep(10)
                        write_send_log({
                            "time": datetime.now().isoformat(),
                            "batch_id": batch_id,
                            "account": name,
                            "group_id": str(g["id"]),
                            "group_name": g["name"],
                            "ad_id": current_ad_id,
                            "ad_preview": preview,
                            "result": "fail",
                            "error": f"flood wait {wait_seconds}s",
                        })
                    except Exception as e:
                        err_msg = str(e)[:300]
                        lower = err_msg.lower()

                        if "missing message mapping" in lower:
                            add_log("success", f"[{name}] ✅ [{i+1}/{len(ok_groups)}] {g['name']} (OK)", name)
                            success += 1
                            history[str(g["id"])] = datetime.now().isoformat()
                            write_send_log({
                                "time": datetime.now().isoformat(),
                                "batch_id": batch_id,
                                "account": name,
                                "group_id": str(g["id"]),
                                "group_name": g["name"],
                                "ad_id": current_ad_id,
                                "ad_preview": preview,
                                "result": "success",
                                "error": "missing message mapping (treated as OK)",
                            })
                        elif any(kw in lower for kw in ("banned", "forbidden", "chat_write_forbidden", "admin", "privileges")):
                            add_log("error", f"[{name}] ❌ {g['name']} — 禁言，自动拉黑", name)
                            fail += 1
                            entry = {"id": g["id"], "name": g["name"], "banned_at": datetime.now().isoformat()}
                            if not any(b["id"] == g["id"] for b in banned):
                                banned.append(entry)
                                bf.write_text(json.dumps(banned, ensure_ascii=False, indent=2), encoding="utf-8")
                            write_send_log({
                                "time": datetime.now().isoformat(),
                                "batch_id": batch_id,
                                "account": name,
                                "group_id": str(g["id"]),
                                "group_name": g["name"],
                                "ad_id": current_ad_id,
                                "ad_preview": preview,
                                "result": "fail",
                                "error": "banned or forbidden",
                            })
                        elif "slow_mode" in lower:
                            # v6.5: slow_mode 是群级限速，不触发全局 flood 冷却
                            add_log("warning", f"[{name}] ⏱️ {g['name']} — 慢速模式，跳过", name)
                            fail += 1
                            await asyncio.sleep(10)
                            write_send_log({
                                "time": datetime.now().isoformat(),
                                "batch_id": batch_id,
                                "account": name,
                                "group_id": str(g["id"]),
                                "group_name": g["name"],
                                "ad_id": current_ad_id,
                                "ad_preview": preview,
                                "result": "fail",
                                "error": "slow_mode",
                            })
                        elif "flood" in lower or "flood_wait" in lower:
                            # v6.5: 兜底处理（非 FloodWaitError 类型的 flood），硬上限 300s
                            add_log("warning", f"[{name}] ⏱️ {g['name']} — 限流(兜底)", name)
                            fail += 1
                            if self.scheduler:
                                wait_parse = self.scheduler.flood_ctrl.parse_flood_wait(err_msg)
                                if wait_parse:
                                    self.scheduler.flood_ctrl.handle_flood(wait_parse)
                                cooldown = self.scheduler.flood_ctrl.remaining_cooldown()
                                wait_final = min(cooldown, 300) if cooldown > 0 else 15 + self.scheduler.flood_ctrl.should_slow_down()
                                add_log("warning", f"[{name}] Flood退避等待 {wait_final:.0f}秒", name)
                                await asyncio.sleep(wait_final)
                                self.scheduler.flood_ctrl._cooldown_until = time.time()
                            else:
                                await asyncio.sleep(10)
                            write_send_log({
                                "time": datetime.now().isoformat(),
                                "batch_id": batch_id,
                                "account": name,
                                "group_id": str(g["id"]),
                                "group_name": g["name"],
                                "ad_id": current_ad_id,
                                "ad_preview": preview,
                                "result": "fail",
                                "error": "rate limited: " + err_msg[:100],
                            })
                        else:
                            add_log("error", f"[{name}] ❌ {g['name']} — {err_msg[:60]}", name)
                            fail += 1
                            write_send_log({
                                "time": datetime.now().isoformat(),
                                "batch_id": batch_id,
                                "account": name,
                                "group_id": str(g["id"]),
                                "group_name": g["name"],
                                "ad_id": current_ad_id,
                                "ad_preview": preview,
                                "result": "fail",
                                "error": err_msg[:200],
                            })

                state["last_ad_index"] = ads_config.get("current_index", 0)
                state["total_sent"] = state.get("total_sent", 0) + success
                state["last_run"] = datetime.now().isoformat()
                sf.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

                # v6.1: 策略2 — 随机已读穿插（只看不发，模拟正常浏览行为）
                behavior = get_behavior()
                if behavior.lurk_read and all_dialogs:
                    # 找出本轮已发送群在 all_dialogs 中的索引
                    sent_indices = set()
                    for idx, dg in enumerate(all_dialogs):
                        if dg.get("id") in sent_gids:
                            sent_indices.add(idx)
                    lurked = behavior.pick_lurk_groups(all_dialogs, sent_indices, name)
                    if lurked:
                        lurk_msg_limit = random.randint(1, 4)
                        add_log(
                            "info",
                            f"[{name}] 👀 随机浏览 {len(lurked)} 个未发言群（已读穿插）",
                            name,
                        )
                        for _li, (lidx, lg) in enumerate(lurked):
                            if self.stop_flag:
                                break
                            try:
                                await client.get_messages(
                                    lg["entity"], limit=lurk_msg_limit
                                )
                                # 浏览间隔：快扫 0.3-0.8s
                                await asyncio.sleep(random.uniform(0.3, 0.8))
                            except Exception:
                                pass  # 浏览失败静默跳过

                grand_success += success
                grand_fail += fail
                grand_skip += skip_count

                result = {
                    "name": name, "success": success, "fail": fail,
                    "skip": skip_count, "total_sent": state.get("total_sent", 0),
                }
                self.results.append(result)

                add_log("info", f"[{name}] 完成: 成功{success} 失败{fail} 跳过{skip_count} 累计{state.get('total_sent',0)}", name)

            except Exception as e:
                add_log("error", f"[{name}] 异常: {e}", name)
            finally:
                # v5: 4. 不立即断开，保持在线（发送保活心跳）
                try:
                    # 发送一个轻量保活心跳
                    await client.get_me()
                except Exception:
                    pass
                with self._keepalive_lock:
                    self._keepalive_clients[name] = client
                add_log("info", f"[{name}] 会话保持在线", name)

            if acc_idx < len(working_accounts) - 1 and not self.stop_flag:
                # v5: 3.5 账号间隔也使用随机化
                stagger = self.scheduler.account_stagger_delay(acc_idx) if self.scheduler else account_interval
                add_log("info", f"冷却 {stagger:.0f} 秒...")
                await asyncio.sleep(stagger)

        # v5: 发送完成后，清理所有保活连接
        if not account_filter or not forced_ad_id:  # 手动单次发送保持连接
            await self._disconnect_keepalive_clients()

        # v6.3: 更新 ad 轮播索引（每轮推进，sequential 模式下已通过 caller_idx 实现每群不同）
        if not self.stop_flag:
            ads_config["current_index"] = (ads_config.get("current_index", 0) + 1) % max(len(active_ads), 1)
            save_ads_config(ads_config)

        add_log("info", f"🏁 全部完成: 成功{grand_success} 失败{grand_fail} 跳过{grand_skip}")


def _pick_ad(active_ads, ads_config, mode, caller_idx=0):
    """根据模式挑选广告。返回 (content, ad_id)。
    v6.3: caller_idx 用于 sequential 模式每群推进索引。
    """
    if not active_ads:
        return "", ""
    if mode == "random":
        import random
        ad = random.choice(active_ads)
        return read_ad_content(ad["filename"]), ad["id"]
    elif mode == "specific":
        specific_id = ads_config.get("specific_id")
        if specific_id:
            ad = next((a for a in active_ads if a["id"] == specific_id), None)
            if ad:
                return read_ad_content(ad["filename"]), ad["id"]
        # fallback to sequential
        idx = (ads_config.get("current_index", 0) + caller_idx) % len(active_ads)
        ad = active_ads[idx]
        return read_ad_content(ad["filename"]), ad["id"]
    else:  # sequential
        idx = (ads_config.get("current_index", 0) + caller_idx) % len(active_ads)
        ad = active_ads[idx]
        return read_ad_content(ad["filename"]), ad["id"]


# ============================================================
# 全局发送管理器实例
# ============================================================
sender = SenderManager()


# ============================================================
# Flask 路由 — 页面
# ============================================================
@app.route("/")
def index():
    return render_template("index.html")


# ============================================================
# API — 系统状态
# ============================================================
@app.route("/api/status")
def api_status():
    data = load_accounts_config()
    accounts = data.get("accounts", [])
    total_accounts = len(accounts)
    enabled_accounts = sum(1 for a in accounts if a.get("enabled", True))
    logged_in = sum(1 for a in accounts if (DATA_DIR / a["name"] / "session.session").exists())

    ads_config = load_ads_config()
    active_ads = get_active_ads(ads_config)
    total_ads = len(ads_config.get("ads", []))

    # 累计发送
    total_sent = 0
    for a in accounts:
        sf = DATA_DIR / a["name"] / "state.json"
        if sf.exists():
            total_sent += json.loads(sf.read_text(encoding="utf-8")).get("total_sent", 0)

    return jsonify({
        "sender_status": sender.status,
        "accounts": {"total": total_accounts, "enabled": enabled_accounts, "logged_in": logged_in},
        "ads": {"total": total_ads, "active": len(active_ads)},
        "total_sent": total_sent,
        "progress": sender.progress,
        "current_account": sender.current_account,
        "current_group": sender.current_group,
        "results": sender.results[-5:] if sender.results else [],
    })


# ============================================================
# API — 账号管理
# ============================================================
@app.route("/api/accounts")
def api_accounts():
    data = load_accounts_config()
    accounts = data.get("accounts", [])
    result = []
    for a in accounts:
        dd = DATA_DIR / a["name"]
        state = {}
        sf = dd / "state.json"
        if sf.exists():
            state = json.loads(sf.read_text(encoding="utf-8"))
        banned = []
        bf = dd / "banned_groups.json"
        if bf.exists():
            banned = json.loads(bf.read_text(encoding="utf-8"))
        result.append({
            "name": a["name"],
            "phone": a.get("phone", ""),
            "enabled": a.get("enabled", True),
            "logged_in": (dd / "session.session").exists(),
            "has_api": bool(a.get("api_id") and a.get("api_hash")),
            "total_sent": state.get("total_sent", 0),
            "last_run": state.get("last_run", "从未")[:19] if state.get("last_run") else "从未",
            "banned_count": len(banned),
            "note": a.get("note", ""),
        })
    return jsonify(result)


@app.route("/api/accounts/add", methods=["POST"])
def api_accounts_add():
    data = load_accounts_config()
    body = request.get_json()
    name = body.get("name", "").strip()
    phone = body.get("phone", "").strip()
    api_id = body.get("api_id")
    api_hash = body.get("api_hash", "").strip()
    note = body.get("note", "").strip()

    if not name:
        return jsonify({"ok": False, "error": "账号名称不能为空"}), 400
    if not phone or not phone.startswith("+"):
        return jsonify({"ok": False, "error": "请输入国际格式手机号（如 +1910xxx）"}), 400
    if not api_id:
        return jsonify({"ok": False, "error": "必须填写 API ID（每个账号独立申请）"}), 400
    if not api_hash:
        return jsonify({"ok": False, "error": "必须填写 API Hash（每个账号独立申请）"}), 400
    if any(a["name"] == name for a in data.get("accounts", [])):
        return jsonify({"ok": False, "error": f"账号 [{name}] 已存在"}), 400

    # v5: 为新账号生成设备数据
    existing_devices = [a.get("device_data") for a in data.get("accounts", []) if a.get("device_data")]
    device_data = generate_device_for_account(name, existing_devices)

    account = {
        "name": name,
        "phone": phone,
        "enabled": True,
        "api_id": int(api_id),
        "api_hash": api_hash,
        "proxy": None,
        "note": note,
        "stats": {"total_sent": 0, "last_run": None},
        "device_data": device_data,  # v5: 设备指纹
    }
    data.setdefault("accounts", []).append(account)
    save_accounts_config(data)
    (DATA_DIR / name).mkdir(parents=True, exist_ok=True)
    add_log("info", f"✅ 账号 [{name}] 添加成功 ({phone})")
    return jsonify({"ok": True, "message": f"账号 [{name}] 添加成功"})


@app.route("/api/accounts/<name>/toggle", methods=["POST"])
def api_accounts_toggle(name):
    data = load_accounts_config()
    for a in data.get("accounts", []):
        if a["name"] == name:
            a["enabled"] = not a.get("enabled", True)
            save_accounts_config(data)
            status = "启用" if a["enabled"] else "禁用"
            add_log("info", f"账号 [{name}] 已{status}")
            return jsonify({"ok": True, "enabled": a["enabled"]})
    return jsonify({"ok": False, "error": "账号不存在"}), 404


@app.route("/api/accounts/<name>/remove", methods=["POST"])
def api_accounts_remove(name):
    data = load_accounts_config()
    before = len(data.get("accounts", []))
    data["accounts"] = [a for a in data.get("accounts", []) if a["name"] != name]
    if len(data["accounts"]) == before:
        return jsonify({"ok": False, "error": "账号不存在"}), 404
    save_accounts_config(data)
    acc_dir = DATA_DIR / name
    if acc_dir.exists():
        shutil.rmtree(str(acc_dir))
    add_log("info", f"🗑️ 账号 [{name}] 已删除")
    return jsonify({"ok": True, "message": f"账号 [{name}] 已删除"})


@app.route("/api/accounts/<name>/login", methods=["POST"])
def api_accounts_login(name):
    """触发登录流程（发送验证码，返回等待输入状态）"""
    data = load_accounts_config()
    account = next((a for a in data.get("accounts", []) if a["name"] == name), None)
    if not account:
        return jsonify({"ok": False, "error": "账号不存在"}), 404

    api_id = account.get("api_id")
    api_hash = account.get("api_hash")
    phone = account.get("phone")
    if not api_id or not api_hash:
        return jsonify({"ok": False, "error": "缺少 API 凭据"}), 400

    global_cfg = data.get("global", {})
    proxy_url = account.get("proxy") or global_cfg.get("proxy")
    proxy = _parse_proxy(proxy_url)

    # 预检代理连通性（3秒超时，快速失败）
    proxy_err = _check_proxy(proxy)
    if proxy_err:
        return jsonify({"ok": False, "error": proxy_err}), 503

    # 使用持久化事件循环，确保 step1/step2/step3 共用同一个 loop
    loop = _get_login_loop()
    future = asyncio.run_coroutine_threadsafe(
        _login_step1(name, phone, api_id, api_hash, proxy, loop),
        loop
    )

    # 在后台线程等待结果（避免阻塞请求）
    def _wait_login():
        try:
            future.result(timeout=30)
        except Exception as e:
            add_log("error", f"[{name}] 登录第一步异常: {e}")
            if name in _pending_logins:
                try:
                    fut = asyncio.run_coroutine_threadsafe(
                        _pending_logins[name]["client"].disconnect(),
                        _pending_logins[name].get("loop", loop)
                    )
                    fut.result(timeout=5)
                except Exception:
                    pass
                _pending_logins.pop(name, None)

    threading.Thread(target=_wait_login, daemon=True).start()
    return jsonify({"ok": True, "message": f"正在向 {phone} 发送验证码，请查看 Telegram App 后输入", "need_code": True})


async def _login_step1(name, phone, api_id, api_hash, proxy, loop=None):
    """登录第一步：连接并发送验证码（在持久化事件循环上执行）"""
    from telethon import TelegramClient
    session_path = str((DATA_DIR / name / "session").with_suffix(""))
    add_log("info", f"[{name}] 正在连接 Telegram...")
    try:
        client = TelegramClient(session_path, api_id, api_hash,
                                proxy=proxy, system_lang_code="en",
                                connection_retries=0)
        # 连接超时 20 秒，避免代理不通时无限挂起
        await asyncio.wait_for(client.connect(), timeout=20)
        if await client.is_user_authorized():
            me = await client.get_me()
            add_log("success", f"[{name}] 已是登录状态: {me.first_name} (ID: {me.id})")
            await client.disconnect()
            return

        sent = await client.send_code_request(phone)
        _pending_logins[name] = {
            "client": client,
            "phone": phone,
            "phone_code_hash": sent.phone_code_hash,
            "loop": loop or _get_login_loop(),
        }
        add_log("info", f"[{name}] 验证码已发送到 Telegram App，请在下方输入验证码")
    except Exception as e:
        add_log("error", f"[{name}] 登录失败: {e}")
        if name in _pending_logins:
            try:
                await _pending_logins[name]["client"].disconnect()
            except Exception:
                pass
            del _pending_logins[name]


@app.route("/api/accounts/<name>/verify", methods=["POST"])
def api_accounts_verify(name):
    """登录第二步/三步：提交验证码 或 2FA密码（同步等待结果，共用同一事件循环）"""
    pending = _pending_logins.get(name)
    if not pending:
        return jsonify({"ok": False, "error": "请先点击登录发送验证码"}), 400

    body = request.get_json() or {}
    code = body.get("code", "").strip()
    password = body.get("password", "").strip()
    loop = pending.get("loop") or _get_login_loop()

    # 判断是输验证码还是输密码
    if pending.get("need_2fa"):
        if not password:
            return jsonify({"ok": False, "error": "请输入两步验证密码"}), 400
        try:
            future = asyncio.run_coroutine_threadsafe(
                _login_step3_2fa(name, pending, password), loop
            )
            result = future.result(timeout=30)
            return jsonify(result)
        except TimeoutError:
            return jsonify({"ok": False, "error": "2FA验证超时，请刷新页面重试"}), 500
        except Exception as e:
            return jsonify({"ok": False, "error": f"验证异常: {e}"}), 500
    else:
        if not code:
            return jsonify({"ok": False, "error": "请输入验证码"}), 400
        try:
            future = asyncio.run_coroutine_threadsafe(
                _login_step2(name, pending, code), loop
            )
            result = future.result(timeout=60)
            return jsonify(result)
        except TimeoutError:
            return jsonify({"ok": False, "error": "验证超时，请刷新页面重试"}), 500
        except Exception as e:
            return jsonify({"ok": False, "error": f"验证异常: {e}"}), 500


async def _login_step2(name, pending, code):
    """登录第二步：sign_in 验证码 → 返回结果 dict"""
    from telethon.errors import SessionPasswordNeededError
    client = pending["client"]
    phone = pending["phone"]
    phone_code_hash = pending["phone_code_hash"]
    try:
        await client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
        # 成功（无2FA）
        me = await client.get_me()
        _pending_logins.pop(name, None)
        await client.disconnect()
        add_log("success", f"[{name}] ✅ 登录成功！{me.first_name} (ID: {me.id})")
        return {"ok": True, "logged_in": True, "need_2fa": False, "message": f"登录成功: {me.first_name}"}
    except SessionPasswordNeededError:
        # 需要2FA，保持连接
        pending["need_2fa"] = True
        add_log("warning", f"[{name}] 需要两步验证密码")
        return {"ok": True, "logged_in": False, "need_2fa": True, "message": "需要两步验证密码"}
    except Exception as e:
        add_log("error", f"[{name}] 验证失败: {e}")
        _pending_logins.pop(name, None)
        try:
            await client.disconnect()
        except Exception:
            pass
        return {"ok": False, "error": str(e)}


async def _login_step3_2fa(name, pending, password):
    """登录第三步：sign_in 两步验证密码 → 返回结果 dict"""
    client = pending["client"]
    try:
        await client.sign_in(password=password)
        me = await client.get_me()
        _pending_logins.pop(name, None)
        await client.disconnect()
        add_log("success", f"[{name}] ✅ 登录成功！{me.first_name} (ID: {me.id})")
        return {"ok": True, "logged_in": True, "need_2fa": False, "message": f"登录成功: {me.first_name}"}
    except Exception as e:
        add_log("error", f"[{name}] 2FA 验证失败: {e}")
        _pending_logins.pop(name, None)
        try:
            await client.disconnect()
        except Exception:
            pass
        return {"ok": False, "error": str(e)}


# ============================================================
# API — 广告分组管理 (v6.4)
# ============================================================
@app.route("/api/ads/groups", methods=["GET"])
def api_ads_groups_list():
    config = load_ads_config()
    groups = config.get("ad_groups", [])
    active_group_id = config.get("active_group_id")
    return jsonify({"groups": groups, "active_group_id": active_group_id})


@app.route("/api/ads/groups", methods=["POST"])
def api_ads_groups_save():
    body = request.get_json() or {}
    groups = body.get("groups")
    active_group_id = body.get("active_group_id")
    if not isinstance(groups, list):
        return jsonify({"ok": False, "error": "groups 必须是数组"}), 400
    config = load_ads_config()
    config["ad_groups"] = groups
    if active_group_id is not None:
        config["active_group_id"] = active_group_id if active_group_id else None
    elif "active_group_id" in body:
        config["active_group_id"] = body["active_group_id"]
    save_ads_config(config)
    add_log("info", f"广告分组已更新: {len(groups)} 个组, 活跃组: {active_group_id or '全部'}")
    return jsonify({"ok": True, "groups": groups, "active_group_id": config.get("active_group_id")})


# ============================================================
# API — 广告管理
# ============================================================
@app.route("/api/ads")
def api_ads():
    config = load_ads_config()
    ads = []
    for ad in config.get("ads", []):
        content = read_ad_content(ad["filename"])
        ads.append({
            "id": ad["id"],
            "filename": ad["filename"],
            "name": ad["name"],
            "enabled": ad.get("enabled", True),
            "preview": content[:80].replace("\n", " ") if content else "(空)",
            "length": len(content),
            "added_at": ad.get("added_at", ""),
        })
    return jsonify({
        "ads": ads,
        "mode": config.get("mode", "sequential"),
        "current_index": config.get("current_index", 0),
        "specific_id": config.get("specific_id"),
        "send_mode": config.get("send_mode", "text"),
        "channel_ads": config.get("channel_ads", {"channel_username": "", "last_fetch": None, "messages": []}),
        # v6.4: 广告分组
        "ad_groups": config.get("ad_groups", []),
        "active_group_id": config.get("active_group_id"),
    })


@app.route("/api/ads/upload", methods=["POST"])
def api_ads_upload():
    if "file" not in request.files:
        return jsonify({"ok": False, "error": "没有文件"}), 400
    file = request.files["file"]
    if not file.filename.endswith(".txt"):
        return jsonify({"ok": False, "error": "只支持 .txt 文件"}), 400

    filename = file.filename
    # 防止重名
    base = Path(filename).stem
    ext = ".txt"
    counter = 1
    while (ADS_DIR / filename).exists():
        filename = f"{base}_{counter}{ext}"
        counter += 1

    # 先验证内容，再存文件（避免残留空文件被 sync 捡起产生重复条目）
    raw = file.read()
    for enc in ("utf-8", "utf-8-sig", "gbk", "gb2312", "latin1"):
        try:
            content = raw.decode(enc).strip()
            break
        except UnicodeDecodeError:
            continue
    else:
        content = raw.decode("utf-8", errors="replace").strip()
    if not content:
        return jsonify({"ok": False, "error": "文件内容为空"}), 400

    # 防止重名
    base = Path(filename).stem
    ext = ".txt"
    counter = 1
    while (ADS_DIR / filename).exists():
        filename = f"{base}_{counter}{ext}"
        counter += 1

    filepath = ADS_DIR / filename
    filepath.write_bytes(raw)

    # 直接读配置（不上 sync），避免 _sync_ad_files 自动追加导致重复
    if ADS_CONFIG_FILE.exists():
        with open(ADS_CONFIG_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)
    else:
        config = {"ads": [], "mode": "sequential", "current_index": 0, "specific_id": None}

    # 去重：如果同名文件已在配置中，不重复添加
    existing_files = {ad["filename"] for ad in config.get("ads", [])}
    if filename in existing_files:
        return jsonify({"ok": False, "error": f"广告 [{filename}] 已存在"}), 409

    ad_id = f"ad_{int(time.time()*1000)}_{Path(filename).stem}"
    ad_entry = {
        "id": ad_id,
        "filename": filename,
        "name": Path(filename).stem,
        "enabled": True,
        "added_at": datetime.now().isoformat(),
    }
    config.setdefault("ads", []).append(ad_entry)
    save_ads_config(config)
    add_log("info", f"📝 新广告已添加: {filename}")
    return jsonify({"ok": True, "message": f"广告 [{filename}] 已添加", "id": ad_id})


@app.route("/api/ads/<ad_id>/toggle", methods=["POST"])
def api_ads_toggle(ad_id):
    # 直接读配置，避免 _sync_ad_files 副作用
    if ADS_CONFIG_FILE.exists():
        with open(ADS_CONFIG_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)
    else:
        return jsonify({"ok": False, "error": "配置不存在"}), 404
    for ad in config.get("ads", []):
        if ad["id"] == ad_id:
            ad["enabled"] = not ad.get("enabled", True)
            save_ads_config(config)
            status = "启用" if ad["enabled"] else "禁用"
            add_log("info", f"广告 [{ad['name']}] 已{status}")
            return jsonify({"ok": True, "enabled": ad["enabled"]})
    return jsonify({"ok": False, "error": "广告不存在"}), 404


@app.route("/api/ads/<ad_id>/delete", methods=["POST"])
def api_ads_delete(ad_id):
    # 直接读配置（不上 sync），避免 _sync_ad_files 把同名记录也清掉
    if ADS_CONFIG_FILE.exists():
        with open(ADS_CONFIG_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)
    else:
        return jsonify({"ok": False, "error": "配置不存在"}), 404

    target = next((ad for ad in config.get("ads", []) if ad["id"] == ad_id), None)
    if not target:
        return jsonify({"ok": False, "error": "广告不存在"}), 404

    filename = target["filename"]
    # 删除文件
    fpath = ADS_DIR / filename
    if fpath.exists():
        fpath.unlink()
    # 删除配置中所有指向同一文件的记录（防止重复条目残留）
    config["ads"] = [ad for ad in config.get("ads", []) if ad["filename"] != filename]
    if config.get("specific_id") == ad_id:
        config["specific_id"] = None
    save_ads_config(config)
    add_log("info", f"🗑️ 广告 [{target['name']}] 已删除")
    return jsonify({"ok": True, "message": f"广告 [{target['name']}] 已删除"})


@app.route("/api/ads/mode", methods=["POST"])
def api_ads_mode():
    body = request.get_json()
    mode = body.get("mode", "sequential")
    specific_id = body.get("specific_id")
    if mode not in ("sequential", "random", "specific"):
        return jsonify({"ok": False, "error": "无效模式"}), 400
    if mode == "specific" and not specific_id:
        return jsonify({"ok": False, "error": "指定模式需要选择广告"}), 400

    config = load_ads_config()
    config["mode"] = mode
    config["specific_id"] = specific_id if mode == "specific" else None
    save_ads_config(config)
    mode_names = {"sequential": "顺序发送", "random": "随机发送", "specific": "指定发送"}
    add_log("info", f"广告发送模式: {mode_names.get(mode, mode)}")
    return jsonify({"ok": True, "mode": mode, "specific_id": config.get("specific_id")})


# ============================================================
# API — 发送模式切换（文本 / 频道转发）
# ============================================================
@app.route("/api/ads/send-mode", methods=["GET"])
def api_ads_send_mode_get():
    config = load_ads_config()
    return jsonify({
        "send_mode": config.get("send_mode", "text"),
        "channel_ads": config.get("channel_ads", {"channel_username": "", "last_fetch": None, "messages": []}),
    })


@app.route("/api/ads/send-mode", methods=["POST"])
def api_ads_send_mode_set():
    body = request.get_json() or {}
    mode = body.get("send_mode", "text")
    if mode not in ("text", "channel"):
        return jsonify({"ok": False, "error": "无效模式，可选: text / channel"}), 400
    config = load_ads_config()
    config["send_mode"] = mode
    save_ads_config(config)
    mode_labels = {"text": "文本发送", "channel": "频道转发"}
    add_log("info", f"📡 发送模式切换为: {mode_labels.get(mode, mode)}")
    return jsonify({"ok": True, "send_mode": mode})


@app.route("/api/ads/fetch-channel", methods=["POST"])
def api_ads_fetch_channel():
    """从指定频道拉取消息列表，保存到 channel_ads"""
    body = request.get_json() or {}
    channel_username = body.get("channel_username", "").strip()
    if not channel_username:
        return jsonify({"ok": False, "error": "请输入频道号（如 @your_channel 或 t.me/your_channel）"}), 400
    # v6.3: 归一化频道号，支持 t.me/xxx、https://t.me/xxx、@xxx、纯用户名
    import re as _re
    channel_username = _re.sub(r'^(https?://)?t\.me/', '', channel_username)
    channel_username = channel_username.rstrip('/')
    if not channel_username.startswith("@"):
        channel_username = "@" + channel_username

    data = load_accounts_config()
    global_cfg = data.get("global", {})
    proxy_url = global_cfg.get("proxy", "socks5://127.0.0.1:7897")
    proxy = _parse_proxy(proxy_url)

    # 使用第一个启用的已登录账号来拉取频道消息
    accounts = [a for a in data.get("accounts", []) if a.get("enabled", True)]
    if not accounts:
        return jsonify({"ok": False, "error": "没有可用的账号，请先添加并登录账号"}), 400

    # 找一个已登录的账号
    account = None
    for a in accounts:
        session_file = DATA_DIR / a["name"] / "session.session"
        if session_file.exists():
            account = a
            break
    if not account:
        return jsonify({"ok": False, "error": "没有已登录的账号，请先在账号管理页面登录"}), 400

    api_id = account.get("api_id")
    api_hash = account.get("api_hash")
    if not api_id or not api_hash:
        return jsonify({"ok": False, "error": "账号缺少 API 凭据"}), 400

    # 在后台线程执行（v6.3: 显式创建 event loop 替代 asyncio.run，避免 Windows 线程兼容问题）
    result = [None]
    error = [None]

    def _runner():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            result[0] = loop.run_until_complete(
                _fetch_channel_messages_async(account["name"], api_id, api_hash, proxy, channel_username)
            )
        except Exception as e:
            error[0] = str(e)
        finally:
            loop.close()

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    t.join(timeout=60)  # 放宽超时到60秒（代理慢时30秒不够）

    if error[0]:
        return jsonify({"ok": False, "error": f"拉取失败: {error[0]}"}), 500
    if result[0] is None:
        return jsonify({"ok": False, "error": "拉取超时，请检查代理和频道号是否正确"}), 500

    messages_data, fetch_error = result[0]
    if fetch_error:
        return jsonify({"ok": False, "error": fetch_error}), 500

    # 保存到 ads_config
    config = load_ads_config()
    config["channel_ads"] = {
        "channel_username": channel_username,
        "last_fetch": datetime.now().isoformat(),
        "messages": messages_data,
    }
    save_ads_config(config)
    add_log("info", f"📡 从频道 {channel_username} 拉取了 {len(messages_data)} 条消息")
    return jsonify({
        "ok": True,
        "channel_username": channel_username,
        "count": len(messages_data),
        "messages": messages_data,
    })


async def _fetch_channel_messages_async(account_name, api_id, api_hash, proxy, channel_username):
    """异步从频道拉取最近消息"""
    from telethon import TelegramClient

    session_path = str((DATA_DIR / account_name / "session").with_suffix(""))
    try:
        client = TelegramClient(
            session_path, api_id, api_hash,
            proxy=proxy, system_lang_code="en",
            connection_retries=0,
            timeout=20,  # v6.3: 显式超时
        )
        await asyncio.wait_for(client.connect(), timeout=20)
        if not await client.is_user_authorized():
            await client.disconnect()
            return None, "账号未登录，请先在控制面板登录"

        # 获取频道实体
        try:
            entity = await asyncio.wait_for(client.get_entity(channel_username), timeout=15)
        except asyncio.TimeoutError:
            await client.disconnect()
            return None, f"获取频道信息超时，请检查代理连接"
        except Exception as e:
            await client.disconnect()
            return None, f"找不到频道 {channel_username}，请确认频道号正确且账号已加入该频道: {str(e)[:100]}"

        # 拉取最近50条消息
        try:
            messages = await asyncio.wait_for(client.get_messages(entity, limit=50), timeout=20)
        except asyncio.TimeoutError:
            await client.disconnect()
            return None, "拉取消息超时，代理连接可能不稳定"

        messages_data = []
        if messages:
            for msg in messages:
                if not msg.message and not msg.media:
                    continue  # 跳过空消息
                preview = (msg.message or "").replace("\n", " ")[:100]
                if not preview and msg.media:
                    preview = "[媒体消息]"

                messages_data.append({
                    "id": msg.id,
                    "preview": preview,
                    "has_media": bool(msg.media),
                    "date": msg.date.isoformat() if msg.date else "",
                    "enabled": True,  # 默认启用
                    "used_count": 0,
                })

        await client.disconnect()
        return messages_data, None

    except asyncio.TimeoutError:
        return None, "连接超时，请检查代理是否正常"
    except Exception as e:
        return None, f"拉取频道消息失败: {str(e)[:200]}"


@app.route("/api/ads/channel-message/<int:msg_id>/toggle", methods=["POST"])
def api_channel_message_toggle(msg_id):
    """启用/禁用某条频道消息"""
    config = load_ads_config()
    channel_ads = config.get("channel_ads", {})
    messages = channel_ads.get("messages", [])
    target = next((m for m in messages if m["id"] == msg_id), None)
    if not target:
        return jsonify({"ok": False, "error": "消息不存在"}), 404
    target["enabled"] = not target.get("enabled", True)
    config["channel_ads"] = channel_ads
    save_ads_config(config)
    status = "启用" if target["enabled"] else "禁用"
    add_log("info", f"频道消息 #{msg_id} 已{status}")
    return jsonify({"ok": True, "enabled": target["enabled"]})


# ============================================================
# API — 广告指纹分析 (v5)
# ============================================================
@app.route("/api/ads/analyze")
def api_ads_analyze():
    """分析所有广告的相似度，返回高相关性的广告对"""
    config = load_ads_config()
    active_ads = [ad for ad in config.get("ads", []) if ad.get("enabled", True)]
    
    texts = []
    for ad in active_ads:
        content = read_ad_content(ad["filename"])
        if content:
            texts.append({"id": ad["id"], "name": ad["name"], "content": content})
    
    if len(texts) < 2:
        return jsonify({"ok": True, "result": {"ads": [], "pairs": [], "summary": {"total_ads": len(texts)}}})
    
    result = analyze_ads(texts)
    
    # 为高风险对生成修改建议
    suggestions = {}
    for pair in result.get("pairs", []):
        if pair["level"] in ("high", "medium"):
            ad_a = next((t for t in texts if t["id"] == pair["ad_a"]), None)
            ad_b = next((t for t in texts if t["id"] == pair["ad_b"]), None)
            if ad_a and ad_b:
                tips = suggest_diversification(ad_a["content"], ad_b["content"])
                key = f"{pair['ad_a']}_{pair['ad_b']}"
                suggestions[key] = tips
    
    return jsonify({"ok": True, "result": result, "suggestions": suggestions})


# ============================================================
# API — 富文本广告上传 (v5)
# ============================================================
@app.route("/api/ads/upload-rich", methods=["POST"])
def api_ads_upload_rich():
    """
    上传富文本广告：支持文字 + 表情/颜文字 + 内嵌图片URL。
    接受 JSON body: { name, segments: [{type: "text"|"image"|"emoji", content: str}] }
    或表单上传带图片文件。
    """
    # 判断请求类型
    if request.is_json:
        body = request.get_json() or {}
        name = body.get("name", "").strip()
        segments = body.get("segments", [])
        if not name:
            return jsonify({"ok": False, "error": "广告名称不能为空"}), 400
        if not segments:
            return jsonify({"ok": False, "error": "广告内容不能为空"}), 400
        
        # 组装广告内容
        ad_content = _assemble_rich_ad(segments)
        filename = _sanitize_filename(name) + ".txt"
        # 防止重名
        counter = 1
        while (ADS_DIR / filename).exists():
            stem = _sanitize_filename(name)
            filename = f"{stem}_{counter}.txt"
            counter += 1
        
        filepath = ADS_DIR / filename
        filepath.write_text(ad_content, encoding="utf-8")
        
        return _register_ad_file(filename, name)
    
    elif "file" in request.files:
        # 上传图片文件到 ads/images/
        file = request.files["file"]
        ext = Path(file.filename).suffix.lower()
        if ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"):
            return jsonify({"ok": False, "error": "仅支持 png/jpg/gif/webp/bmp 图片格式"}), 400
        
        images_dir = ADS_DIR / "images"
        images_dir.mkdir(exist_ok=True)
        img_name = file.filename
        counter = 1
        while (images_dir / img_name).exists():
            stem = Path(file.filename).stem
            img_name = f"{stem}_{counter}{ext}"
            counter += 1
        
        img_path = images_dir / img_name
        file.save(str(img_path))
        return jsonify({
            "ok": True,
            "message": f"图片已上传: {img_name}",
            "filename": img_name,
            "url": f"/static/ads/images/{img_name}",
        })
    
    else:
        return jsonify({"ok": False, "error": "请使用 JSON 格式提交或上传图片文件"}), 400


def _sanitize_filename(name: str) -> str:
    """清洗文件名，移除非法字符"""
    import re
    name = re.sub(r'[<>:"/\\|?*]', '_', name)
    name = name.strip()[:100]
    return name or "ad"


def _assemble_rich_ad(segments: list) -> str:
    """
    将富文本 segments 组装为可发送的 Telethon 格式字符串。
    segment: {type: "text"|"image"|"emoji"|"link"|"bold"|"newline", content: str}
    Telethon 支持部分 HTML: <b>, <i>, <u>, <code>, <pre>, <a href="...">
    图片引用格式: [IMAGE:filename] 在发送时替换为真实发送
    """
    lines = []
    for seg in segments:
        t = seg.get("type", "text")
        content = seg.get("content", "")
        if t == "text":
            lines.append(content)
        elif t == "bold":
            lines.append(f"<b>{content}</b>")
        elif t == "italic":
            lines.append(f"<i>{content}</i>")
        elif t == "link":
            url = seg.get("url", "")
            lines.append(f'<a href="{url}">{content}</a>')
        elif t == "emoji":
            lines.append(content)
        elif t == "image":
            lines.append(f"[IMAGE:{content}]")
        elif t == "newline":
            lines.append("")
        elif t == "code":
            lines.append(f"<code>{content}</code>")
        else:
            lines.append(content)
    return "\n".join(lines)


def _register_ad_file(filename: str, name: str) -> dict:
    """注册新广告文件到 ads_config.json"""
    if ADS_CONFIG_FILE.exists():
        with open(ADS_CONFIG_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)
    else:
        config = {"ads": [], "mode": "sequential", "current_index": 0, "specific_id": None}

    existing_files = {ad["filename"] for ad in config.get("ads", [])}
    if filename in existing_files:
        return {"ok": False, "error": f"广告 [{filename}] 已存在"}

    ad_id = f"ad_{int(time.time()*1000)}_{Path(filename).stem}"
    ad_entry = {
        "id": ad_id,
        "filename": filename,
        "name": name or Path(filename).stem,
        "enabled": True,
        "added_at": datetime.now().isoformat(),
        "is_rich": True,  # v5 标记
    }
    config.setdefault("ads", []).append(ad_entry)
    save_ads_config(config)
    add_log("info", f"📝 富文本广告已添加: {name or filename}")
    return jsonify({"ok": True, "message": f"广告 [{name or filename}] 已添加", "id": ad_id})


# ============================================================
# API — 发送控制
# ============================================================
@app.route("/api/send/start", methods=["POST"])
def api_send_start():
    ok, msg = sender.start()
    return jsonify({"ok": ok, "message": msg})


@app.route("/api/send/manual", methods=["POST"])
def api_send_manual():
    """手动单次发送：指定账号列表 + 广告ID"""
    body = request.get_json() or {}
    accounts = body.get("accounts", [])   # list of account names; empty = all
    ad_id = body.get("ad_id")             # None = per ads_config rules
    ok, msg = sender.start(
        account_filter=accounts if accounts else None,
        ad_id=ad_id if ad_id else None,
    )
    return jsonify({"ok": ok, "message": msg})


@app.route("/api/send/stop", methods=["POST"])
def api_send_stop():
    ok, msg = sender.stop()
    return jsonify({"ok": ok, "message": msg})


@app.route("/api/send/pause", methods=["POST"])
def api_send_pause():
    ok, msg = sender.pause()
    return jsonify({"ok": ok, "message": msg})


@app.route("/api/send/resume", methods=["POST"])
def api_send_resume():
    ok, msg = sender.resume()
    return jsonify({"ok": ok, "message": msg})


# ============================================================
# API — 群组管理
# ============================================================
@app.route("/api/accounts/<name>/groups")
def api_account_groups(name):
    """获取某账号的群组列表（含黑名单状态）"""
    cache = load_groups_cache(name)
    bf = DATA_DIR / name / "banned_groups.json"
    banned = []
    if bf.exists():
        try:
            banned = json.loads(bf.read_text(encoding="utf-8"))
        except Exception:
            pass
    banned_ids = set(b["id"] for b in banned)
    groups = []
    cached_ids = set()
    for g in cache:
        cached_ids.add(g["id"])
        is_banned = g["id"] in banned_ids
        groups.append({
            "id": g["id"],
            "name": g["name"],
            "type": g.get("type", "group"),
            "can_send": False if is_banned else g.get("can_send", True),
            "banned": is_banned,
        })
    for b in banned:
        if b["id"] not in cached_ids:
            groups.append({
                "id": b["id"],
                "name": b.get("name", f"群组_{b['id']}"),
                "type": "unknown",
                "can_send": False,
                "banned": True,
            })
    has_session = (DATA_DIR / name / "session.session").exists()
    need_refresh = len(cache) == 0 and has_session
    return jsonify({
        "groups": groups,
        "need_refresh": need_refresh,
        "count": len(groups),
        "banned_count": len(banned),
    })


@app.route("/api/accounts/<name>/groups/refresh", methods=["POST"])
def api_account_groups_refresh(name):
    """刷新某账号的群组列表（从 Telegram 拉取）"""
    data = load_accounts_config()
    accounts = data.get("accounts", [])
    account = next((a for a in accounts if a["name"] == name), None)
    if not account:
        return jsonify({"ok": False, "error": "账号不存在"}), 404
    api_id = account.get("api_id")
    api_hash = account.get("api_hash")
    if not api_id or not api_hash:
        return jsonify({"ok": False, "error": "缺少 API 凭据"}), 400
    global_cfg = data.get("global", {})
    proxy_url = account.get("proxy") or global_cfg.get("proxy")
    proxy = _parse_proxy(proxy_url)

    def _do_refresh():
        asyncio.run(_fetch_groups_async(name, api_id, api_hash, proxy))

    threading.Thread(target=_do_refresh, daemon=True).start()
    return jsonify({"ok": True, "message": f"正在刷新 [{name}] 的群组列表，请稍候..."})


async def _fetch_groups_async(name, api_id, api_hash, proxy):
    from telethon import TelegramClient
    from telethon.tl.types import Chat, Channel
    add_log("info", f"[{name}] 正在刷新群组列表...")
    session_path = str((DATA_DIR / name / "session").with_suffix(""))
    try:
        async with TelegramClient(session_path, api_id, api_hash,
                                   proxy=proxy, system_lang_code="en") as client:
            await client.connect()
            if not await client.is_user_authorized():
                add_log("error", f"[{name}] 未登录，无法获取群组")
                return
            me = await client.get_me()
            gcache = []
            async for dialog in client.iter_dialogs():
                if isinstance(dialog.entity, (Chat, Channel)):
                    entity = dialog.entity
                    title = getattr(entity, "title", getattr(entity, "name", "Unknown"))
                    g_type = "group" if isinstance(entity, Chat) \
                        else ("channel" if getattr(entity, "broadcast", False) else "supergroup")
                    pfc = False
                    try:
                        pfc_obj = await client.get_permissions(entity, me)
                        pfc = bool(pfc_obj and getattr(pfc_obj, "send_messages", True) is not False)
                    except Exception:
                        pass
                    gcache.append({
                        "id": dialog.id,
                        "name": title,
                        "type": g_type,
                        "can_send": pfc,
                    })
            save_groups_cache(name, gcache)
            can_count = sum(1 for g in gcache if g["can_send"])
            add_log("success", f"[{name}] 群组已刷新: 共{len(gcache)}个, 可发{can_count}个")
    except Exception as e:
        add_log("error", f"[{name}] 刷新群组失败: {e}")


@app.route("/api/accounts/<name>/groups/<gid>/toggle_ban", methods=["POST"])
def api_toggle_group_ban(name, gid):
    # v6.4: 改用字符串路由再转int，因为TG超级群组ID为负数，Flask <int:> 不匹配负号
    try:
        gid = int(gid)
    except (ValueError, TypeError):
        return jsonify({"ok": False, "error": "群组ID无效"}), 400
    d = DATA_DIR / name
    d.mkdir(parents=True, exist_ok=True)
    bf = d / "banned_groups.json"
    banned = []
    if bf.exists():
        try:
            banned = json.loads(bf.read_text(encoding="utf-8"))
        except Exception:
            pass
    cache = load_groups_cache(name)
    gname = next((g["name"] for g in cache if g["id"] == gid), f"群组_{gid}")
    existing = next((b for b in banned if b["id"] == gid), None)
    if existing:
        banned = [b for b in banned if b["id"] != gid]
        action = "unbanned"
        add_log("info", f"[{name}] 已从黑名单移除: {gname}")
    else:
        banned.append({"id": gid, "name": gname, "banned_at": datetime.now().isoformat()})
        action = "banned"
        add_log("info", f"[{name}] 已加入黑名单: {gname}")
    bf.write_text(json.dumps(banned, ensure_ascii=False, indent=2), encoding="utf-8")
    return jsonify({"ok": True, "action": action, "name": gname})


# ============================================================
# API — 定时任务
# ============================================================
@app.route("/api/schedule", methods=["GET"])
def api_schedule_list():
    schedules = load_schedules()
    return jsonify({"schedules": schedules})


@app.route("/api/schedule", methods=["POST"])
def api_schedule_create():
    body = request.get_json() or {}
    name = body.get("name", "").strip()
    run_at = body.get("run_at", "").strip()
    accounts = body.get("accounts", [])
    ad_id = body.get("ad_id")
    interval_minutes = body.get("interval_minutes")  # None/0 = 一次性, int = 循环间隔（分钟）
    valid_until = body.get("valid_until", "").strip() or None  # v6.4: 结束时间
    if not name:
        return jsonify({"ok": False, "error": "请输入任务名称"}), 400
    if not run_at:
        return jsonify({"ok": False, "error": "请选择执行时间"}), 400
    try:
        datetime.fromisoformat(run_at)
    except Exception:
        return jsonify({"ok": False, "error": "时间格式无效"}), 400
    if interval_minutes is not None:
        try:
            interval_minutes = int(interval_minutes)
        except (ValueError, TypeError):
            return jsonify({"ok": False, "error": "间隔分钟数无效"}), 400
    # v6.4: 校验结束时间
    if valid_until:
        try:
            datetime.fromisoformat(valid_until)
        except Exception:
            return jsonify({"ok": False, "error": "结束时间格式无效"}), 400
    schedules = load_schedules()
    sid = f"s{int(time.time() * 1000)}"
    entry = {
        "id": sid,
        "name": name,
        "run_at": run_at,
        "accounts": accounts,
        "ad_id": ad_id,
        "status": "active",
        "created_at": datetime.now().isoformat(),
    }
    if interval_minutes and interval_minutes > 0:
        entry["type"] = "recurring"
        entry["interval_minutes"] = interval_minutes
        end_info = f" (至{valid_until[:16]})" if valid_until else ""
        add_log("info", f"⏰ 循环任务已创建: {name} @ {run_at[:16]} 每{interval_minutes}分钟{end_info}")
    else:
        add_log("info", f"⏰ 定时任务已创建: {name} @ {run_at[:16]}")
    if valid_until:
        entry["valid_until"] = valid_until
    schedules.append(entry)
    save_schedules(schedules)
    return jsonify({"ok": True, "schedule": entry})


@app.route("/api/schedule/<sid>", methods=["DELETE"])
def api_schedule_delete(sid):
    schedules = load_schedules()
    target = next((s for s in schedules if s["id"] == sid), None)
    if not target:
        return jsonify({"ok": False, "error": "定时任务不存在"}), 404
    schedules = [s for s in schedules if s["id"] != sid]
    save_schedules(schedules)
    add_log("info", f"定时任务已删除: {target['name']}")
    return jsonify({"ok": True, "message": f"已删除: {target['name']}"})


# ============================================================
# API — 设置
# ============================================================
@app.route("/api/settings", methods=["GET"])
def api_settings_get():
    data = load_accounts_config()
    global_cfg = data.get("global", {})
    # v5: 设备多样性检查
    devices = [a.get("device_data") for a in data.get("accounts", []) if a.get("device_data")]
    diversity = check_device_diversity(devices) if devices else {"total": 0, "ok": True}
    return jsonify({
        "proxy": global_cfg.get("proxy", "socks5://127.0.0.1:7897"),
        "send_interval_seconds": global_cfg.get("send_interval_seconds", 3),
        # v6.3: 速度范围（正态分布）
        "send_interval_min": global_cfg.get("send_interval_min", 1),
        "send_interval_max": global_cfg.get("send_interval_max", 30),
        "account_interval_seconds": global_cfg.get("account_interval_seconds", 5),
        "dedup_minutes": global_cfg.get("dedup_minutes", 70),
        "cycle_interval_minutes": global_cfg.get("cycle_interval_minutes", 70),  # v5
        "device_diversity": diversity,  # v5
    })


@app.route("/api/settings", methods=["POST"])
def api_settings_update():
    body = request.get_json()
    data = load_accounts_config()
    global_cfg = data.get("global", {})

    if "proxy" in body:
        global_cfg["proxy"] = body["proxy"].strip()
    if "send_interval_seconds" in body:
        val = float(body["send_interval_seconds"])
        if val < 1:
            return jsonify({"ok": False, "error": "发送间隔不能小于1秒"}), 400
        global_cfg["send_interval_seconds"] = val
    if "account_interval_seconds" in body:
        val = float(body["account_interval_seconds"])
        if val < 1:
            return jsonify({"ok": False, "error": "账号间隔不能小于1秒"}), 400
        global_cfg["account_interval_seconds"] = val
    if "dedup_minutes" in body:
        val = int(body["dedup_minutes"])
        if val < 10:
            return jsonify({"ok": False, "error": "去重窗口不能小于10分钟"}), 400
        global_cfg["dedup_minutes"] = val
    if "cycle_interval_minutes" in body:
        val = int(body["cycle_interval_minutes"])
        if val < 30:
            return jsonify({"ok": False, "error": "循环间隔不能小于30分钟"}), 400
        global_cfg["cycle_interval_minutes"] = val
    # v6.3: 速度范围（正态分布）
    if "send_interval_min" in body:
        val = float(body["send_interval_min"])
        if val < 0.5:
            return jsonify({"ok": False, "error": "最快速度不能小于0.5秒"}), 400
        global_cfg["send_interval_min"] = val
    if "send_interval_max" in body:
        val = float(body["send_interval_max"])
        if val < 1:
            return jsonify({"ok": False, "error": "最慢速度不能小于1秒"}), 400
        if val > 600:
            return jsonify({"ok": False, "error": "最慢速度不能超过600秒(10分钟)"}), 400
        global_cfg["send_interval_max"] = val
    # 联动约束：max ≥ min
    cur_min = global_cfg.get("send_interval_min", 1)
    cur_max = global_cfg.get("send_interval_max", 30)
    if cur_min > cur_max:
        global_cfg["send_interval_max"] = max(cur_max, cur_min)
        global_cfg["send_interval_min"] = min(cur_min, cur_max)

    data["global"] = global_cfg
    save_accounts_config(data)
    add_log("info", "⚙️ 设置已更新")
    return jsonify({"ok": True, "message": "设置已保存"})


@app.route("/api/settings/test-proxy", methods=["POST"])
def api_test_proxy():
    """测试代理连通性：TCP 直连 → 原始 HTTP → Telethon 双协议探测"""
    body = request.get_json() or {}
    proxy_url = body.get("proxy", "").strip()
    if not proxy_url:
        return jsonify({"ok": False, "error": "请输入代理地址"}), 400

    parsed = urlparse(proxy_url)
    # 自动补全协议
    if not parsed.scheme:
        proxy_url = "http://" + proxy_url
        parsed = urlparse(proxy_url)
    scheme = parsed.scheme.lower()
    if scheme not in ("socks5", "socks5h", "http", "https") or not parsed.hostname or not parsed.port:
        return jsonify({"ok": False, "error": "格式无效，示例: http://127.0.0.1:7897 或 socks5://127.0.0.1:7897"}), 400

    add_log("info", f"🔍 正在测试代理: {proxy_url}")

    # Step 1: TCP socket 预检
    host, port = parsed.hostname, parsed.port
    proxy_tcp = ("tcp", host, port)
    err = _check_proxy(proxy_tcp)
    if err:
        add_log("error", f"❌ 代理端口不通: {err}")
        return jsonify({"ok": False, "error": err, "detail": {"raw_http": None, "telethon": None}}), 400

    add_log("info", f"  ✅ TCP 端口 {host}:{port} 可达")

    # Step 1.5: 原始 HTTP 请求测试（不依赖 Telethon）
    add_log("info", "  → 测试代理外网请求（urllib）...")
    raw_result = _test_proxy_raw_http(host, port, scheme=scheme, timeout=8)
    if raw_result["ok"]:
        add_log("success", f"  ✅ 原始 HTTP 通过: {raw_result.get('message', '')}")
    else:
        add_log("error", f"  ❌ 原始 HTTP 失败: {raw_result.get('error', '?')}")

    # Step 1.6: 检查 SOCKS5 代理库是否已安装（Telethon 依赖此库）
    add_log("info", "  → 检查代理库...")
    has_python_socks = False
    has_pysocks = False
    try:
        import python_socks
        has_python_socks = True
    except Exception:
        pass
    try:
        import socks as _socks_mod
        has_pysocks = True
    except Exception:
        pass
    if has_python_socks:
        add_log("info", "  ✅ python-socks 已安装（异步 SOCKS5 推荐）")
    elif has_pysocks:
        add_log("warning", "  ⚠️ 仅检测到 pysocks（同步库，可能引发异步超时）")
    else:
        add_log("error", "  ❌ 未检测到 socks 库！请执行: pip install python-socks[asyncio]")

    # Step 2: Telethon 双协议探测
    user_type = "http" if scheme in ("http", "https") else "socks5"
    alt_type = "socks5" if user_type == "http" else "http"

    def _do_test(ptype):
        loop = _get_login_loop()
        proxy_tuple = (ptype, host, port)
        future = asyncio.run_coroutine_threadsafe(_test_proxy_telegram(proxy_tuple), loop)
        return future.result(timeout=15)

    # 先试用户类型
    add_log("info", f"  → Telethon {user_type.upper()} 协议测试...")
    result = _do_test(user_type)
    used_type = user_type

    # 如果失败，自动切换另一种协议
    if not result["ok"]:
        add_log("warning", f"  {user_type.upper()} 失败: {result.get('error', '?')}，尝试 {alt_type.upper()}...")
        result_alt = _do_test(alt_type)
        if result_alt["ok"]:
            result = result_alt
            used_type = alt_type
            suggested_url = f"{alt_type}://{host}:{port}"
            result["message"] += f"（建议将代理地址改为 {suggested_url}）"
        else:
            result["error"] = f"{user_type.upper()}/{alt_type.upper()} 均失败: {result.get('error','?')} / {result_alt.get('error','?')}"

    if result["ok"]:
        add_log("success", f"✅ 代理测试通过 [{used_type.upper()}]: 延迟 {result.get('latency_ms', '?')}ms")
    else:
        add_log("error", f"❌ 代理测试失败: {result.get('error', '未知')}")

    # 返回详细的诊断信息
    return jsonify({
        **result,
        "detail": {
            "tcp": {"ok": True, "host": host, "port": port},
            "raw_http": raw_result,
            "telethon_protocol": used_type,
            "socks_libs": {"python_socks": has_python_socks, "pysocks": has_pysocks},
        }
    })


def _test_proxy_raw_http(host: str, port: int, timeout: int = 8, scheme: str = "http") -> dict:
    """用 urllib 通过代理发起一个简单请求（不依赖 Telethon）。
    测试 Python 本身能否通过代理访问外网，用于诊断是 Python 环境问题还是 Telethon 问题。
    scheme: "http"/"https" → HTTP 代理协议; "socks5"/"socks5h" → SOCKS5 代理协议"""
    import urllib.request
    import time as _time

    t0 = _time.monotonic()
    try:
        if scheme in ("socks5", "socks5h"):
            # 使用 PySocks 创建 SOCKS5 代理
            import socks
            import ssl
            proxy_url = f"{scheme}://{host}:{port}"
            # PySocks monkey-patch socket，然后 urllib 会自动走 SOCKS5
            orig_socket = socket.socket
            orig_create_connection = socket.create_connection
            try:
                socks.set_default_proxy(
                    socks.SOCKS5, host, port,
                    rdns=(scheme == "socks5h"),
                )
                socket.socket = socks.socksocket
                # urllib 使用 HTTP, 先测 httpbin.org:80
                req = urllib.request.Request("http://httpbin.org/ip")
                resp = urllib.request.urlopen(req, timeout=timeout)
                body = resp.read().decode("utf-8", errors="replace")
                latency_ms = int((_time.monotonic() - t0) * 1000)
                try:
                    ip_data = json.loads(body)
                    origin_ip = ip_data.get("origin", "未知")
                except Exception:
                    origin_ip = "未知"
                return {
                    "ok": True,
                    "latency_ms": latency_ms,
                    "message": f"通过 {scheme.upper()} 代理请求成功，出口 IP: {origin_ip}，延迟 {latency_ms}ms",
                }
            finally:
                socket.socket = orig_socket
                socket.create_connection = orig_create_connection
        else:
            # HTTP/HTTPS 代理
            proxy_url = f"http://{host}:{port}"
            proxy_handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            opener = urllib.request.build_opener(proxy_handler)
            req = urllib.request.Request("http://httpbin.org/ip")
            resp = opener.open(req, timeout=timeout)
            body = resp.read().decode("utf-8", errors="replace")
            latency_ms = int((_time.monotonic() - t0) * 1000)
            try:
                ip_data = json.loads(body)
                origin_ip = ip_data.get("origin", "未知")
            except Exception:
                origin_ip = "未知"
            return {
                "ok": True,
                "latency_ms": latency_ms,
                "message": f"通过 HTTP 代理请求成功，出口 IP: {origin_ip}，延迟 {latency_ms}ms",
            }
    except urllib.error.URLError as e:
        err_str = str(e.reason) if e.reason else str(e)
        err_type = type(e.reason).__name__ if e.reason else "URLError"
        return {
            "ok": False,
            "error": f"urllib 代理请求失败 [{err_type}]: {err_str[:200]}",
            "exception_type": err_type,
        }
    except Exception as e:
        return {
            "ok": False,
            "error": f"urllib 请求异常 [{type(e).__name__}]: {str(e)[:200]}",
            "exception_type": str(type(e).__name__),
        }


async def _test_proxy_telegram(proxy: tuple) -> dict:
    """通过代理连接 Telegram 测试服务器，测量延迟。proxy: ("http"|"socks5", host, port)"""
    import time as _time
    from telethon import TelegramClient

    # 使用一个临时 session，不污染任何账号数据
    tmp_session = str(USER_DATA_DIR / "data" / "_proxy_test_session")
    t0 = _time.monotonic()
    raw_error = None  # 保留原始异常信息用于诊断
    try:
        client = TelegramClient(
            tmp_session, 1, "1",  # dummy api_id/hash 只用于连接测试
            proxy=proxy,
            connection_retries=0,
            system_lang_code="en",
        )
        await asyncio.wait_for(client.connect(), timeout=10)
        latency_ms = int((_time.monotonic() - t0) * 1000)
        await client.disconnect()
        # 清理临时 session 文件
        for suffix in ("", ".session"):
            f = tmp_session + suffix
            if os.path.exists(f):
                try:
                    os.remove(f)
                except Exception:
                    pass
        return {"ok": True, "latency_ms": latency_ms, "message": f"连接成功，延迟 {latency_ms}ms"}
    except asyncio.TimeoutError:
        return {"ok": False, "error": "连接超时（10秒），请检查代理是否工作",
                "exception_type": "asyncio.TimeoutError", "raw_error": "等待 client.connect() 超时"}
    except Exception as e:
        err_msg = str(e)
        err_type = str(type(e).__name__)
        raw_error = f"[{err_type}] {err_msg[:300]}"
        # 保留原始类型和消息用于前端展示
        if "refused" in err_msg.lower() or "Refused" in err_type:
            return {"ok": False, "error": f"代理 {proxy[1]}:{proxy[2]} 拒绝连接",
                    "exception_type": err_type, "raw_error": raw_error}
        if "timeout" in err_msg.lower():
            return {"ok": False, "error": "连接超时，代理无响应",
                    "exception_type": err_type, "raw_error": raw_error}
        if "ProxyConnectionError" in err_type or "ConnectionClosed" in err_type:
            return {"ok": False, "error": f"{proxy[0].upper()} 代理连接失败，请用另一种协议试试",
                    "exception_type": err_type, "raw_error": raw_error}
        return {"ok": False, "error": err_msg[:200],
                "exception_type": err_type, "raw_error": raw_error}
    finally:
        # 确保清理
        for suffix in ("", ".session"):
            f = tmp_session + suffix
            if os.path.exists(f):
                try:
                    os.remove(f)
                except Exception:
                    pass


# ============================================================
# API — 日志
# ============================================================
@app.route("/api/logs")
def api_logs():
    since = request.args.get("since", "0")
    try:
        since_idx = int(since)
    except ValueError:
        since_idx = 0

    if since_idx >= len(logs_store):
        return jsonify({"logs": [], "index": len(logs_store)})

    new_logs = logs_store[since_idx:]
    return jsonify({"logs": new_logs, "index": len(logs_store)})


# ============================================================
# API — 发送日志留存
# ============================================================
@app.route("/api/send-logs/files")
def api_send_logs_files():
    """列出所有发送日志文件"""
    files = list_send_log_files()
    return jsonify({"ok": True, "files": files})


@app.route("/api/send-logs/view")
def api_send_logs_view():
    """查看指定日期的发送日志（分页）"""
    date_str = request.args.get("date", datetime.now().strftime("%Y-%m-%d"))
    page = int(request.args.get("page", 1))
    page_size = int(request.args.get("page_size", 50))
    result_filter = request.args.get("result", "")  # success / fail / 空=全部

    records = read_send_logs(date_str)
    if result_filter:
        records = [r for r in records if r.get("result") == result_filter]

    total = len(records)
    start = (page - 1) * page_size
    end = start + page_size
    page_records = records[start:end]

    # 统计
    stats = {"success": 0, "fail": 0}
    for r in records:
        res = r.get("result", "")
        if res in stats:
            stats[res] += 1

    return jsonify({
        "ok": True,
        "date": date_str,
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": (total + page_size - 1) // page_size,
        "stats": stats,
        "records": page_records,
    })


@app.route("/api/send-logs/download")
def api_send_logs_download():
    """下载指定日期的发送日志文件"""
    date_str = request.args.get("date", datetime.now().strftime("%Y-%m-%d"))
    log_path = SEND_LOG_DIR / f"send_log_{date_str}.jsonl"
    if not log_path.exists():
        return jsonify({"ok": False, "error": f"未找到 {date_str} 的发送日志"}), 404
    return send_from_directory(str(SEND_LOG_DIR), log_path.name, as_attachment=True)


@app.route("/api/send-logs/batch/<batch_id>")
def api_send_logs_by_batch(batch_id):
    """按批次 ID 查询发送记录"""
    # 搜索所有日志文件
    all_records = []
    for f in SEND_LOG_DIR.glob("send_log_*.jsonl"):
        with open(f, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        rec = json.loads(line)
                        if rec.get("batch_id") == batch_id:
                            all_records.append(rec)
                    except json.JSONDecodeError:
                        continue
    all_records.sort(key=lambda x: x.get("time", ""))
    return jsonify({"ok": True, "batch_id": batch_id, "count": len(all_records), "records": all_records})


# ============================================================
# 静态文件服务
# ============================================================
@app.route("/static/<path:path>")
def serve_static(path):
    return send_from_directory(str(BASE_DIR), path)

# v5: 广告图片静态文件
@app.route("/static/ads/images/<path:filename>")
def serve_ad_image(filename):
    images_dir = ADS_DIR / "images"
    if images_dir.exists():
        return send_from_directory(str(images_dir), filename)
    return ("", 404)

# ============================================================
# 主入口
# ============================================================
def main():
    import argparse
    parser = argparse.ArgumentParser(description="TG Auto Ad v4 - Web 控制面板")
    parser.add_argument("--port", type=int, default=5000, help="Web 服务端口 (默认: 5000)")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="监听地址 (默认: 127.0.0.1)")
    args = parser.parse_args()

    print(f"\n{'='*55}")
    print(f"  🎛️  TG Auto Ad v4 — Web 控制面板")
    print(f"  🌐 地址: http://{args.host}:{args.port}")
    print(f"  📁 数据目录: {BASE_DIR}")
    print(f"  💡 在浏览器中打开上述地址即可使用")
    print(f"{'='*55}\n")

    app.run(host=args.host, port=args.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
