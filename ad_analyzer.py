#!/usr/bin/env python3
"""
TG Auto Ad v5 — 广告指纹分析器
===============================
1. 内容多样化：哈希指纹检测器
- 对多条广告计算 MinHash + SimHash 相似度
- 在广告管理界面标记高相关性广告
- 提示修改过于相似的广告文案
"""
import hashlib
import re
import json
from collections import Counter
from typing import Optional

# ============================================================
# SimHash — 快速相似度检测
# ============================================================

def _tokenize(text: str, n: int = 3) -> list:
    """将文本切分为 n-gram 词元"""
    text = text.lower().strip()
    # 移除表情符号和特殊字符的干扰
    text = re.sub(r'[^\w\s\u4e00-\u9fff]', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    if len(text) < n:
        return [text]
    tokens = []
    for i in range(len(text) - n + 1):
        tokens.append(text[i:i+n])
    return tokens


def simhash(text: str, bits: int = 64) -> int:
    """
    计算文本的 SimHash 值。
    使用 n-gram (n=3) + 加权投票。
    返回 64位整数哈希。
    """
    tokens = _tokenize(text, n=3)
    if not tokens:
        return 0
    v = [0] * bits
    for token in tokens:
        h = int(hashlib.md5(token.encode()).hexdigest(), 16)
        for i in range(bits):
            if h & (1 << i):
                v[i] += 1
            else:
                v[i] -= 1
    result = 0
    for i in range(bits):
        if v[i] > 0:
            result |= (1 << i)
    return result


def hamming_distance(a: int, b: int, bits: int = 64) -> int:
    """计算两个 SimHash 之间的汉明距离"""
    xor = a ^ b
    return bin(xor).count("1")


def simhash_similarity(a: int, b: int, bits: int = 64) -> float:
    """
    计算两个 SimHash 的相似度（0~1）。
    汉明距离越小，相似度越高。
    """
    dist = hamming_distance(a, b, bits)
    return max(0, 1 - dist / bits)


# ============================================================
# MinHash — 精确 Jaccard 相似度
# ============================================================

def minhash_signature(text: str, num_hashes: int = 128, seed: int = 42) -> list:
    """
    计算文本的 MinHash 签名。
    返回 num_hashes 长度的签名列表。
    """
    tokens = _tokenize(text, n=3)
    if not tokens:
        return [float('inf')] * num_hashes
    
    tokens_set = set(tokens)
    signatures = []
    for i in range(num_hashes):
        min_val = float('inf')
        for token in tokens_set:
            h = int(hashlib.sha256(f"{token}_{seed}_{i}".encode()).hexdigest(), 16)
            if h < min_val:
                min_val = h
        signatures.append(min_val)
    return signatures


def jaccard_estimate(sig_a: list, sig_b: list) -> float:
    """
    从 MinHash 签名估算 Jaccard 相似度。
    """
    if len(sig_a) != len(sig_b):
        return 0.0
    matches = sum(1 for a, b in zip(sig_a, sig_b) if a == b)
    return matches / len(sig_a)


# ============================================================
# 综合分析
# ============================================================

def analyze_ads(ads_texts: list) -> dict:
    """
    分析多条广告文案的相似度。
    
    参数:
        ads_texts: [{"id": str, "name": str, "content": str}, ...]
    
    返回:
        {
            "ads": [{id, name, sha256, simhash, minhash_sig, preview}, ...],
            "pairs": [{ad_a, ad_b, simhash_sim, jaccard_sim, level, warning}, ...],
            "summary": {avg_simhash_sim, high_similarity_count, ...}
        }
    """
    if not ads_texts:
        return {"ads": [], "pairs": [], "summary": {}}
    
    n = len(ads_texts)
    
    # 计算每个广告的指纹
    records = []
    for ad in ads_texts:
        content = ad.get("content", "")
        records.append({
            "id": ad.get("id", ""),
            "name": ad.get("name", ""),
            "sha256": hashlib.sha256(content.encode()).hexdigest()[:16],
            "simhash": simhash(content),
            "minhash_sig": minhash_signature(content),
            "preview": content[:80].replace("\n", " "),
            "length": len(content),
        })
    
    # 两两比较
    pairs = []
    for i in range(n):
        for j in range(i + 1, n):
            sim = simhash_similarity(records[i]["simhash"], records[j]["simhash"])
            jac = jaccard_estimate(records[i]["minhash_sig"], records[j]["minhash_sig"])
            
            # 分级
            if sim > 0.85 or jac > 0.7:
                level = "high"
                warning = "⚠️ 广告内容高度相似，建议修改其中一条以降低检测风险"
            elif sim > 0.70 or jac > 0.5:
                level = "medium"
                warning = "⚡ 广告内容相似度中等，建议做差异化处理"
            elif sim > 0.50:
                level = "low"
                warning = None
            else:
                level = "safe"
                warning = None
            
            pairs.append({
                "ad_a": records[i]["id"],
                "ad_b": records[j]["id"],
                "ad_a_name": records[i]["name"],
                "ad_b_name": records[j]["name"],
                "simhash_sim": round(sim, 3),
                "jaccard_sim": round(jac, 3),
                "level": level,
                "warning": warning,
            })
    
    # 汇总
    high_count = sum(1 for p in pairs if p["level"] == "high")
    medium_count = sum(1 for p in pairs if p["level"] == "medium")
    avg_sim = sum(p["simhash_sim"] for p in pairs) / max(len(pairs), 1)
    
    return {
        "ads": records,
        "pairs": pairs,
        "summary": {
            "total_ads": n,
            "total_pairs": len(pairs),
            "high_similarity": high_count,
            "medium_similarity": medium_count,
            "avg_simhash_sim": round(avg_sim, 3),
            "overall_risk": "high" if high_count > 0 else ("medium" if medium_count > 1 else "low"),
        }
    }


# ============================================================
# 差异建议生成
# ============================================================

def suggest_diversification(ad_a: str, ad_b: str) -> list:
    """
    分析两条广告的差异，给出修改建议。
    """
    suggestions = []
    
    # 提取链接
    links_a = set(re.findall(r'https?://\S+', ad_a))
    links_b = set(re.findall(r'https?://\S+', ad_b))
    
    # 提取行
    lines_a = [l.strip() for l in ad_a.split("\n") if l.strip()]
    lines_b = [l.strip() for l in ad_b.split("\n") if l.strip()]
    
    # 检查是否几乎一样
    common_lines = set(lines_a) & set(lines_b)
    total_unique = len(set(lines_a) | set(lines_b))
    if total_unique > 0 and len(common_lines) / total_unique > 0.5:
        suggestions.append("🔧 两条广告超过50%的行相同，建议改写其中一条，替换为不同表达方式")
    
    if links_a == links_b and links_a:
        suggestions.append("🔗 两条广告使用了完全相同的链接，建议使用不同的推广链接或去掉部分链接")
    
    if len(ad_a.split()) > 0 and len(ad_b.split()) > 0:
        len_ratio = max(len(ad_a), len(ad_b)) / max(min(len(ad_a), len(ad_b)), 1)
        if len_ratio < 1.1:
            suggestions.append("📏 两条广告长度几乎一致，建议调整其中一条的长度以增加差异")
    
    if abs(len(lines_a) - len(lines_b)) <= 1:
        suggestions.append("📝 两条广告行数相同，建议增减行数或调整结构")
    
    if not suggestions:
        suggestions.append("✅ 两条广告整体结构有足够差异")
    
    return suggestions
