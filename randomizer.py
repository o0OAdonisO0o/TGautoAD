#!/usr/bin/env python3
"""
TG Auto Ad v5 — 发送策略随机化引擎
====================================
3.1 正态分布时间间隔（均值=设定值，范围1-2.5h）
3.2 随机跳过轮次（1-2次/天，禁止全跳）
3.3 多账号交错（同时≤3账号）
3.4 随机群子集（每轮跳过0-2个群）
3.5 群内消息随机间隔（最短=设定值，最长5分钟）
3.6 Flood Wait 强制执行退避
"""
import random
import math
import time
from datetime import datetime, timedelta
from typing import Optional

# ============================================================
# 3.1 正态分布时间间隔
# ============================================================

def normal_interval(mean_minutes: float, min_val: float = 60, max_val: float = 150) -> float:
    """
    生成正态分布的时间间隔（分钟）。
    mean_minutes: 用户设定的循环间隔（分布均值）
    min_val: 最小值 60分钟(1h)
    max_val: 最大值 150分钟(2.5h)
    
    使用 Box-Muller 变换 + 截断重采样，确保值在 [min_val, max_val] 范围内。
    """
    if mean_minutes <= 0:
        mean_minutes = 70  # 默认70分钟
    # 标准差设为均值的 25%，保证 95% 的值落在均值 ±50% 范围
    sigma = mean_minutes * 0.25
    for _ in range(20):  # 最多重试20次
        # Box-Muller 生成正态分布随机数
        u1 = random.random()
        u2 = random.random()
        z = math.sqrt(-2 * math.log(max(u1, 0.0001))) * math.cos(2 * math.pi * u2)
        val = mean_minutes + z * sigma
        if min_val <= val <= max_val:
            return val
    # 兜底：在 [min_val, max_val] 均匀采样
    return random.uniform(min_val, max_val)


def normal_interval_seconds(mean_seconds: float, min_seconds: float = 3600, max_seconds: float = 9000) -> float:
    """以秒为单位生成正态分布间隔"""
    return normal_interval(mean_seconds / 60.0, min_seconds / 60.0, max_seconds / 60.0) * 60.0


# ============================================================
# 3.2 随机跳过轮次
# ============================================================

class SkipTracker:
    """跟踪每天的跳过次数，确保每天1-2次，且不全账号同时跳过"""
    
    def __init__(self):
        self._today = datetime.now().strftime("%Y-%m-%d")
        self._skips_today = 0
        self._max_skips = random.randint(1, 2)  # 每天随机1-2次
        self._last_skip_round = 0
    
    def _reset_if_new_day(self):
        today = datetime.now().strftime("%Y-%m-%d")
        if today != self._today:
            self._today = today
            self._skips_today = 0
            self._max_skips = random.randint(1, 2)
    
    def should_skip(self, total_accounts: int, round_num: int) -> bool:
        """
        判断当前轮次是否应该跳过。
        total_accounts: 总账号数
        round_num: 当前轮次计数
        
        策略：
        - 每天限跳过 max_skips (1-2) 轮
        - 不连续跳过（至少间隔2轮）
        - 如果总账号≤3，减小跳过概率（防止全跳）
        """
        self._reset_if_new_day()
        if self._skips_today >= self._max_skips:
            return False
        if round_num - self._last_skip_round < 2 and self._last_skip_round > 0:
            return False
        # 基础跳过概率：每天轮次约10-20轮，目标1-2次跳过 => ~10%概率
        prob = 0.10
        if total_accounts <= 3:
            prob *= 0.5  # 账号少时降低概率
        if random.random() < prob:
            self._skips_today += 1
            self._last_skip_round = round_num
            return True
        return False


_skip_tracker = SkipTracker()


def should_skip_round(total_accounts: int, round_num: int) -> bool:
    """全局跳过检查"""
    return _skip_tracker.should_skip(total_accounts, round_num)


# ============================================================
# 3.3 多账号交错发送
# ============================================================

class ConcurrencyController:
    """控制同时工作的账号数 ≤ 3，协调发送时机"""
    
    def __init__(self, max_concurrent: int = 3):
        self.max_concurrent = max_concurrent
        self._active_count = 0
        self._lock = None  # 实际使用时由调用方提供 asyncio.Lock
    
    @property
    def active_count(self):
        return self._active_count
    
    def can_start(self) -> bool:
        return self._active_count < self.max_concurrent
    
    def acquire(self):
        self._active_count += 1
    
    def release(self):
        if self._active_count > 0:
            self._active_count -= 1
    
    def stagger_delay(self, total_accounts: int, account_index: int, mean_interval: float) -> float:
        """
        计算交错延迟（秒）。
        将总时间窗口（mean_interval分钟）划分为 total_accounts 份，
        每个账号在其时段内随机偏移。
        但最多3个账号同时有效，其他在等待状态。
        """
        window_seconds = mean_interval * 60
        # 每个账号的时间槽
        slot_seconds = window_seconds / max(total_accounts, 1)
        # 基础偏移
        base_offset = account_index * slot_seconds
        # 添加随机抖动 (±30% 的 slot)
        jitter = (random.random() - 0.5) * 2 * slot_seconds * 0.3
        return max(0, base_offset + jitter)
    
    def pick_active_accounts(self, all_accounts: list, current_round: int) -> list:
        """
        从所有账号中选出本轮工作的账号（最多max_concurrent个）。
        使用轮转策略保证公平性。
        """
        n = len(all_accounts)
        if n <= self.max_concurrent:
            return list(range(n))
        # 轮转起始位置
        start = (current_round * self.max_concurrent) % n
        indices = []
        for i in range(self.max_concurrent):
            idx = (start + i) % n
            indices.append(idx)
        return sorted(indices)


_concurrency = ConcurrencyController(max_concurrent=3)


def get_concurrency() -> ConcurrencyController:
    return _concurrency


# ============================================================
# 3.4 随机群子集
# ============================================================

def random_group_subset(groups: list, skip_range: tuple = (0, 2)) -> list:
    """
    从群列表中随机排除 skip_range[0]~skip_range[1] 个群。
    返回子集（排除后的群列表）。
    """
    if not groups:
        return groups
    skip_count = random.randint(skip_range[0], min(skip_range[1], len(groups) - 1))
    if skip_count <= 0:
        return list(groups)
    # 随机选择要排除的群（保留原始顺序）
    exclude_indices = set(random.sample(range(len(groups)), min(skip_count, len(groups))))
    return [g for i, g in enumerate(groups) if i not in exclude_indices]


# ============================================================
# 3.5 群内消息随机间隔（v6.3: 正态分布）
# ============================================================

def random_message_interval(min_seconds: float, max_seconds: float = 300) -> float:
    """
    生成单个群间消息的随机间隔（秒），使用正态分布。
    min_seconds: 最快速度（最短间隔）
    max_seconds: 最慢速度（最长间隔）
    
    v6.3: 改用正态分布（Box-Muller），均值=(min+max)/2，标准差=(max-min)/5。
    约68%落在均值±1σ范围，95%落在均值±2σ范围，截断到[min, max]。
    这比指数分布更自然——大多数间隔集中在中间值附近，极端快/慢较少见。
    """
    if min_seconds <= 0:
        min_seconds = 1
    if max_seconds <= min_seconds:
        return max(min_seconds, 1.0)
    
    mean = (min_seconds + max_seconds) / 2.0
    sigma = (max_seconds - min_seconds) / 5.0  # 95% 落在 [min, max]
    if sigma <= 0:
        sigma = 1.0
    
    for _ in range(20):  # 截断重采样
        u1 = random.random()
        u2 = random.random()
        z = math.sqrt(-2 * math.log(max(u1, 0.0001))) * math.cos(2 * math.pi * u2)
        val = mean + z * sigma
        if min_seconds <= val <= max_seconds:
            return round(val, 1)
    # 兜底：均匀分布
    return round(random.uniform(min_seconds, max_seconds), 1)


# ============================================================
# 3.6 Flood Wait 退避强制执行
# ============================================================

class FloodWaitController:
    """
    强制 Flood Wait 退避策略。
    当 Telegram 返回 FLOOD_WAIT_X 错误时：
    - 解析等待秒数
    - 强制等待（不缩短）
    - 递增退避计数
    - 多次触发后增加额外冷却
    """
    
    def __init__(self):
        self._flood_count = 0          # 当前会话触发次数
        self._total_flood_time = 0     # 累计等待秒数
        self._last_flood_time = 0      # 上次 flood wait 时间戳
        self._cooldown_until = 0       # 冷却到何时
    
    def parse_flood_wait(self, error_message: str) -> Optional[int]:
        """
        从错误消息中解析 FLOOD_WAIT_ 等待秒数。
        例如: "A wait of 42 seconds is required" -> 42
        """
        import re
        # 匹配 FLOOD_WAIT_X 或 "wait of X seconds"
        m = re.search(r'FLOOD_WAIT_(\d+)', error_message)
        if m:
            return int(m.group(1))
        m = re.search(r'wait of (\d+) seconds', error_message, re.IGNORECASE)
        if m:
            return int(m.group(1))
        m = re.search(r'(\d+) second', error_message, re.IGNORECASE)
        if m:
            return int(m.group(1))
        return None
    
    def handle_flood(self, wait_seconds: int):
        """记录并执行 flood wait 退避（v6.5: 硬上限 300s）"""
        self._flood_count += 1
        self._total_flood_time += wait_seconds
        self._last_flood_time = time.time()
        # 累进惩罚：每触发一次多加 30% 冷却，硬上限 300 秒（5分钟）
        raw_penalty = wait_seconds * (1 + 0.3 * (self._flood_count - 1))
        penalty = min(raw_penalty, 300)
        self._cooldown_until = time.time() + penalty
    
    def is_cooling_down(self) -> bool:
        """是否仍在冷却期"""
        return time.time() < self._cooldown_until
    
    def remaining_cooldown(self) -> float:
        """剩余冷却秒数"""
        return max(0, self._cooldown_until - time.time())
    
    def should_slow_down(self) -> float:
        """
        返回建议的额外等待秒数。
        随着触发次数增加，建议的冷却逐步上升。
        """
        if self._flood_count == 0:
            return 0
        return min(120, self._flood_count * 15)
    
    def reset(self):
        """重置退避状态（新会话开始时调用）"""
        self._flood_count = 0
        self._total_flood_time = 0
        self._cooldown_until = 0
    
    def stats(self) -> dict:
        return {
            "flood_count": self._flood_count,
            "total_wait": self._total_flood_time,
            "cooldown_remaining": self.remaining_cooldown(),
        }


# ============================================================
# 综合调度器
# ============================================================

class SendingScheduler:
    """
    集成了所有离散化策略的调度器。
    每个 SenderManager 实例化一个，跟踪本轮发送的所有随机决策。
    """
    
    def __init__(
        self,
        send_interval: float = 3,
        account_interval: float = 5,
        cycle_interval_minutes: float = 70,
        total_accounts: int = 1,
        # v6.3: 速度范围（最快/最慢）
        send_interval_min: float = None,
        send_interval_max: float = None,
    ):
        self.send_interval = send_interval      # 兼容旧版：最短消息间隔（秒）
        self.account_interval = account_interval  # 账号间隔（秒）
        self.cycle_interval_minutes = cycle_interval_minutes  # 循环间隔（分钟）
        # v6.3: 速度范围（正态分布区间）
        if send_interval_min is None:
            send_interval_min = max(1, send_interval * 0.5)  # 默认：设定值的一半
        if send_interval_max is None:
            send_interval_max = min(300, send_interval * 5)  # 默认：设定值的5倍（上限5分钟）
        self.send_interval_min = send_interval_min
        self.send_interval_max = send_interval_max
        self.total_accounts = total_accounts
        self.flood_ctrl = FloodWaitController()
        self.round_num = 0
    
    def next_cycle_interval(self) -> float:
        """计算下一轮循环的间隔（分钟），使用正态分布"""
        return normal_interval(self.cycle_interval_minutes)
    
    def should_skip_this_round(self) -> bool:
        """判断本轮是否跳过（3.2）"""
        self.round_num += 1
        return should_skip_round(self.total_accounts, self.round_num)
    
    def pick_working_accounts(self, accounts: list) -> list:
        """选出本轮工作的账号（3.3，最多3个）"""
        indices = _concurrency.pick_active_accounts(accounts, self.round_num)
        return [accounts[i] for i in indices if i < len(accounts)]
    
    def randomize_groups(self, groups: list) -> list:
        """随机排除0-2个群（3.4）"""
        return random_group_subset(groups)
    
    def next_message_interval(self) -> float:
        """生成下一条消息的随机间隔（秒），v6.3: 正态分布 [min, max]"""
        return random_message_interval(self.send_interval_min, self.send_interval_max)
    
    def account_stagger_delay(self, account_index: int) -> float:
        """计算账号交错延迟（3.3）"""
        return _concurrency.stagger_delay(
            self.total_accounts, account_index, self.cycle_interval_minutes
        )
    
    def handle_flood(self, error_msg: str):
        """处理 flood wait 错误（3.6）"""
        wait = self.flood_ctrl.parse_flood_wait(error_msg)
        if wait:
            self.flood_ctrl.handle_flood(wait)
    
    def wait_for_flood_cooldown(self):
        """如果需要，等待 flood cooldown"""
        if self.flood_ctrl.remaining_cooldown() > 0:
            return self.flood_ctrl.remaining_cooldown()
        return 0
    
    def stats(self) -> dict:
        return {
            "round_num": self.round_num,
            "next_interval": self.next_cycle_interval(),
            "flood": self.flood_ctrl.stats(),
        }


# ============================================================
# v6.1: 正常用户行为模拟器
# ============================================================

class BehaviorSimulator:
    """
    v6.1: 模拟正常用户行为，降低机器人检测风险。

    策略1 — 发送前浏览群聊：
      在 send_message 前先 get_messages 拉取 1-3 条群消息，
      模拟用户"先看一眼群内容再发言"的自然行为。
      Telethon 的 get_messages 会触发"已读"标记，这正是我们要的效果。

    策略2 — 随机已读穿插：
      每轮发送完成后，从本轮未发送的群中随机选 20%-50%，
      只调用 get_messages 拉消息（不发言），模拟"只看不发的群"。
      真实用户不会在每个群都发言，纯广告号会被标记为此特征。
    """

    def __init__(
        self,
        browse_before_send: bool = True,
        lurk_read: bool = True,
    ):
        self.browse_before_send = browse_before_send
        self.lurk_read = lurk_read
        self._lurk_counts: dict = {}   # account_name -> 本轮已读穿插群数

    # ── 策略1: 发送前浏览 ──

    def browse_delay(self) -> float:
        """生成'浏览群聊'的模拟延迟（秒），模拟阅读消息的时间。
        80% 概率 0.5~1.5s（快速扫一眼），20% 概率 1.5~4s（仔细看）。"""
        if random.random() < 0.8:
            return round(random.uniform(0.5, 1.5), 2)
        else:
            return round(random.uniform(1.5, 4.0), 2)

    def browse_message_limit(self) -> int:
        """模拟浏览的消息条数：1条最常见(50%), 2条(35%), 3条(15%)。"""
        return random.choices([1, 2, 3], weights=[0.50, 0.35, 0.15], k=1)[0]

    # ── 策略2: 随机已读穿插 ──

    def pick_lurk_groups(
        self,
        all_groups: list,
        sent_group_indices: set,
        account_name: str = "",
    ) -> list:
        """
        从非发送群中随机选出"只看不发"的群。
        all_groups: 全部群列表 (含 'entity' 和 'name' 键的 dict)
        sent_group_indices: 本轮已发送群的索引集合（set of int）
        account_name: 账号名，用于日志追踪

        Returns: [(index, group_dict), ...]，按原顺序排列
        """
        if not self.lurk_read:
            return []
        if len(all_groups) <= 1:
            return []

        # 尚未发送的群
        unsent = [
            (i, g) for i, g in enumerate(all_groups)
            if i not in sent_group_indices
        ]
        if not unsent:
            return []

        # 随机选 20%-50% 的非发送群
        ratio = random.uniform(0.20, 0.50)
        count = max(1, min(int(len(unsent) * ratio), len(unsent)))
        lurked = random.sample(unsent, min(count, len(unsent)))

        # 按原索引排序，模拟"按列表顺序浏览"
        lurked.sort(key=lambda x: x[0])

        self._lurk_counts[account_name] = len(lurked)
        return lurked

    def get_lurk_stats(self) -> dict:
        """获取本轮已读穿插统计"""
        return dict(self._lurk_counts)

    def reset_round(self):
        """每轮开始时重置计数器"""
        self._lurk_counts.clear()


# ── 全局行为模拟器实例 ──
_behavior = BehaviorSimulator()


def get_behavior() -> BehaviorSimulator:
    return _behavior
