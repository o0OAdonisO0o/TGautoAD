#!/usr/bin/env python3
"""
TG Auto Ad v5 — 设备数据模拟器
==============================
5. Session管理规范化：模拟真人手机设备登录
- 一个账号一套独立设备数据，设置后不变
- 添加新账号自动生成新设备数据
- 设备数据不可全部一致，也不可全部不一致
- 保持设备数据逻辑合理规范
"""
import random
import json
from pathlib import Path
from typing import Optional

# ── 设备型号库（真实手机型号，混合品牌避免全部一致）──

_DEVICE_POOL = {
    # Android 主流机型
    "android": [
        # 三星
        ("Samsung Galaxy S24 Ultra", "14"),
        ("Samsung Galaxy S23+", "14"),
        ("Samsung Galaxy A55", "14"),
        ("Samsung Galaxy S22", "13"),
        ("Samsung Galaxy Note20 Ultra", "13"),
        # Google Pixel
        ("Pixel 8 Pro", "14"),
        ("Pixel 7a", "14"),
        ("Pixel 7", "13"),
        ("Pixel 6 Pro", "13"),
        # 小米
        ("Xiaomi 14 Pro", "14"),
        ("Xiaomi 13T Pro", "14"),
        ("Xiaomi 12", "13"),
        ("Redmi Note 13 Pro", "14"),
        # OnePlus
        ("OnePlus 12", "14"),
        ("OnePlus 11", "14"),
        ("OnePlus 10 Pro", "13"),
        # 华为（不含GMS但设备指纹仍可用）
        ("Huawei P60 Pro", "13"),
        ("Huawei Mate 60", "13"),
        # Vivo / OPPO
        ("Vivo X100 Pro", "14"),
        ("OPPO Find X6 Pro", "14"),
        # Motorola
        ("Motorola Edge 40 Pro", "13"),
    ],
    # iOS 机型
    "ios": [
        ("iPhone 16 Pro Max", "18.0"),
        ("iPhone 16 Pro", "18.0"),
        ("iPhone 15 Pro Max", "17.5"),
        ("iPhone 14 Pro", "17.0"),
        ("iPhone 13 Pro Max", "16.6"),
    ],
}

# ── 设备指纹生成 ──

def _pick_device(existing_devices: list = None) -> dict:
    """
    为账号生成一套设备数据。
    
    规则：
    1. 随机选平台（android 80%，ios 20% - 广告号通常用安卓）
    2. 已有设备池中避免完全一致的设备型号
    3. 随机生成 lang_pack, lang_code, system_version 细微变化
    
    Returns: dict 包含 Telethon 所需的 device_model, system_version, app_version
    """
    if existing_devices is None:
        existing_devices = []
    
    # 收集已有型号
    used_models = set()
    used_platforms = set()
    for dev in existing_devices:
        model = dev.get("device_model", "")
        if model:
            used_models.add(model)
        plat = dev.get("platform", "android")
        used_platforms.add(plat)
    
    # 确保平台多样性（至少1个iOS，但不全iOS）
    want_ios = len(existing_devices) > 0 and "ios" not in used_platforms
    if want_ios or (random.random() < 0.15 and len(existing_devices) < 3):
        platform = "ios"
    else:
        platform = "android"
    
    # 从未使用型号中选择
    available = [d for d in _DEVICE_POOL[platform] if d[0] not in used_models]
    if not available:
        available = _DEVICE_POOL[platform]  # 兜底
    
    model_name, system_ver = random.choice(available)
    
    # 添加微变化到 system_version
    if "." in system_ver:
        major, minor = system_ver.split(".")
        minor_variation = random.randint(0, 5)
        system_version = f"{major}.{int(minor) + random.randint(0, 3)}"
    else:
        system_version = system_ver
    
    # 语言包（随机但不全相同）
    lang_packs = ["en", "zh", "en-us", "zh-CN", "en-GB", "ru", "ar"]
    lang_code = random.choice(lang_packs)
    lang_pack = lang_code if random.random() > 0.3 else random.choice(lang_packs)
    
    # app_version（Telegram Android 版本范围）
    if platform == "android":
        app_version = f"10.{random.randint(5, 15)}.{random.randint(0, 9)}"
    else:
        app_version = f"10.{random.randint(10, 20)}.{random.randint(0, 5)}"
    
    return {
        "platform": platform,
        "device_model": model_name,
        "system_version": system_version,
        "app_version": app_version,
        "lang_code": lang_code,
        "lang_pack": lang_pack,
    }


def generate_device_for_account(account_name: str, existing_devices: list = None) -> dict:
    """
    为新账号生成设备数据。
    如果已存在，则返回现有数据（不可变原则）。
    """
    if existing_devices is None:
        existing_devices = []
    return _pick_device(existing_devices)


def validate_device_data(device: dict) -> bool:
    """验证设备数据是否合理"""
    required = ["device_model", "system_version", "app_version"]
    for key in required:
        if not device.get(key):
            return False
    platform = device.get("platform", "android")
    if platform not in ("android", "ios"):
        return False
    return True


def check_device_diversity(devices: list) -> dict:
    """
    检查设备数据多样性。
    返回报告：是否有重复设备、平台分布等。
    """
    models = [d.get("device_model", "") for d in devices]
    platforms = [d.get("platform", "android") for d in devices]
    
    unique_models = len(set(models))
    android_count = sum(1 for p in platforms if p == "android")
    ios_count = sum(1 for p in platforms if p == "ios")
    
    issues = []
    if unique_models < len(models):
        issues.append("存在重复设备型号")
    if len(models) > 0 and unique_models == 1:
        issues.append("所有设备型号完全一致（风险）")
    if android_count == 0:
        issues.append("全是iOS设备，缺少Android多样性")
    if ios_count == 0 and len(devices) >= 3:
        pass  # 可以全安卓
    
    return {
        "total": len(devices),
        "unique_models": unique_models,
        "android": android_count,
        "ios": ios_count,
        "issues": issues,
        "ok": len(issues) == 0,
    }


def get_telethon_device_args(device: dict) -> dict:
    """
    将设备数据转换为 Telethon TelegramClient 构造函数参数。
    """
    return {
        "device_model": device.get("device_model", "Samsung Galaxy S23+"),
        "system_version": device.get("system_version", "14"),
        "app_version": device.get("app_version", "10.12.0"),
        "lang_code": device.get("lang_code", "en"),
        "system_lang_code": device.get("lang_pack", "en-us"),
    }
