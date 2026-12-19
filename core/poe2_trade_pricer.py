"""
core/poe2_trade_pricer.py
POE2 官方繁體中文 Trade2 背景低速查價引擎（方案 3：防限流佇列，搭配 Temp2 待查價頁使用）。

設計原則：
  - 嚴格遵守 GGG 官方 HTTP 標頭限流（X-Rate-Limit-Ip / X-Rate-Limit-Ip-State / Retry-After）
  - 預設每件查詢間隔 ≥ 11.5 秒（約 26 次 / 300 秒，遠低於 30 次 / 300 秒紅線），絕不觸發 429 封鎖
  - 搭配本地 core/poe2_mod_db.py（5,400+ 條官方繁中 stat_id）與 core/item_appraiser.py 挑出的關鍵詞綴，
    自動組裝精準 Trade2 查詢（狀態設為 securable 過濾假掛單／離線，並去極端最低價取中位數）
  - 背景逐件查詢並寫回 config/stash_catalog.json，附帶官方市集直達連結供玩家一鍵核對
"""

from __future__ import annotations

import json
import logging
import math
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from core.item_appraiser import appraise_item_fields
from core.paths import app_base_dir
from core.poe2_mod_db import ModEntry, Poe2ModDatabase
from core.poe2_price_db import Poe2PriceDatabase
from core.stash_catalog import CatalogEntry, StashCatalog, now_timestamp

logger = logging.getLogger(__name__)

_USER_AGENT = "Auto_POE2/2.3 (Background-Trade2-Pricer; github.com/Wilson-1218/Auto_poe2)"
_TW_BASE = "https://pathofexile.tw"
_LEAGUES_URL = f"{_TW_BASE}/api/trade2/data/leagues"
TRADE_HISTORY_LOG_PATH = Path(app_base_dir()) / "logs" / "trade_price_history.jsonl"

# POE2 繁中物品種類 → 官方 Trade2 category.option
_CLASS_TO_TRADE_CATEGORY: dict[str, str] = {
    "戒指": "accessory.ring",
    "rings": "accessory.ring",
    "項鍊": "accessory.amulet",
    "amulets": "accessory.amulet",
    "腰帶": "accessory.belt",
    "belts": "accessory.belt",
    "珠寶": "jewel",
    "jewels": "jewel",
    "胸甲": "armour.chest",
    "body armours": "armour.chest",
    "頭部": "armour.helmet",
    "helmets": "armour.helmet",
    "手套": "armour.gloves",
    "gloves": "armour.gloves",
    "鞋子": "armour.boots",
    "boots": "armour.boots",
    "盾": "armour.shield",
    "塔盾": "armour.shield",
    "輕盾": "armour.buckler",
    "法器": "armour.focus",
    "箭袋": "armour.quiver",
    "弓": "weapon.bow",
    "十字弓": "weapon.crossbow",
    "法杖": "weapon.wand",
    "權杖": "weapon.sceptre",
    "長杖": "weapon.staff",
    "細杖": "weapon.warstaff",
    "長矛": "weapon.spear",
    "匕首": "weapon.dagger",
    "爪": "weapon.claw",
    "單手錘": "weapon.onemace",
    "單手鎚": "weapon.onemace",
    "雙手錘": "weapon.twomace",
    "雙手鎚": "weapon.twomace",
    "單手劍": "weapon.onesword",
    "雙手劍": "weapon.twosword",
    "單手斧": "weapon.oneaxe",
    "雙手斧": "weapon.twoaxe",
}

_RE_NUM_TOKEN = re.compile(r"[+-]?\d+(?:\.\d+)?")
_RE_RANGE_TOKEN = re.compile(r"(\d+(?:\.\d+)?)\s*(?:至|到|to|-)\s*(\d+(?:\.\d+)?)")


def normalize_mod_template(text: str) -> str:
    """將帶具體數值的詞綴正規化為與官方 stats 模板一致的 `#` 樣式（去除空白與正負號雜訊）。"""
    s = (text or "").strip()
    s = re.sub(r"\s*\((?:implicit|rune|enchant|crafted|fractured|augmented)\)\s*$", "", s, flags=re.I)
    # 範圍數值（如「附加 12 至 28 火焰傷害」）轉成「#至#」
    s = _RE_RANGE_TOKEN.sub("#至#", s)
    s = _RE_NUM_TOKEN.sub("#", s)
    s = re.sub(r"\s+", "", s).lower()
    s = s.replace("+#", "#")
    return s


def extract_mod_min_value(line: str) -> Optional[float]:
    """從詞綴文字提取適合送去 Trade2 查詢的保守下限值（技能等級取精確值，其餘取 80% 下限）。"""
    rm = _RE_RANGE_TOKEN.search(line)
    if rm:
        avg = (float(rm.group(1)) + float(rm.group(2))) * 0.5
        return max(1.0, math.floor(avg * 0.80))
    m = re.search(r"(\d+(?:\.\d+)?)", line)
    if not m:
        return None
    val = float(m.group(1))
    if val <= 0:
        return None
    if "技能" in line and "等級" in line:
        return float(int(val))
    if val <= 3:
        return val
    return float(max(1, int(math.floor(val * 0.80))))


def parse_rate_limit_headers(
    limit_hdr: str, state_hdr: str
) -> float:
    """
    解析 GGG 回傳的 X-Rate-Limit-Ip 與 X-Rate-Limit-Ip-State 標頭，
    計算若任何限流窗口接近上限時應額外等待的秒數（0.0 表示目前安全）。
    """
    if not limit_hdr or not state_hdr:
        return 0.0
    wait_sec = 0.0
    limits = [seg.strip() for seg in limit_hdr.split(",") if seg.strip()]
    states = [seg.strip() for seg in state_hdr.split(",") if seg.strip()]
    for lim_s, st_s in zip(limits, states):
        try:
            max_hits, period, penalty = (int(x) for x in lim_s.split(":"))
            cur_hits, _st_period, cur_penalty = (int(x) for x in st_s.split(":"))
        except (ValueError, TypeError):
            continue
        if cur_penalty > 0:
            wait_sec = max(wait_sec, float(cur_penalty) + 2.0)
        elif cur_hits >= max(1, max_hits - 1):
            # 距離該窗口上限只剩 ≤1 次時，保守讓出適當喘息時間避免踩紅線
            wait_sec = max(wait_sec, min(float(period) * 0.35, 35.0))
    return wait_sec


def currency_to_exalted(
    amount: float,
    currency: str,
    *,
    divine_to_ex: float = 200.0,
) -> float:
    """將 Trade2 掛單通貨單位換算為約略崇高石（Ex）數值。"""
    c = (currency or "").strip().lower()
    if c in ("exalted", "ex", "exalted-orb"):
        return amount
    if c in ("divine", "div", "divine-orb"):
        return amount * max(1.0, divine_to_ex)
    if c in ("chaos", "chaos-orb"):
        return amount * max(1.0, divine_to_ex / 45.0)
    if c in ("annul", "orb-of-annulment"):
        return amount * max(1.0, divine_to_ex / 25.0)
    if c in ("chance", "orb-of-chance"):
        return amount * max(1.0, divine_to_ex / 30.0)
    if c in ("alch", "alchemy", "orb-of-alchemy"):
        return amount * 0.5
    if c in ("regal", "regal-orb"):
        return amount * 0.3
    if c in ("vaal", "vaal-orb"):
        return amount * 1.0
    if c in ("mirror", "mirror-of-kalandra"):
        return amount * divine_to_ex * 500.0
    return amount


@dataclass
class TradePriceResult:
    """單件物品官方 Trade2 查價結果。"""

    ok: bool
    total_listings: int = 0
    sample_count: int = 0
    median_ex: float = 0.0
    min_ex: float = 0.0
    max_ex: float = 0.0
    median_div: float = 0.0
    display_text: str = ""
    trade_url: str = ""
    queried_at: str = field(default_factory=now_timestamp)
    query_notes: list[str] = field(default_factory=list)
    error: str = ""


def append_trade_history(
    entry: CatalogEntry,
    result: TradePriceResult,
    *,
    league: str = "",
    sample_source: str = "potential",
    log_path: Optional[Path] = None,
) -> Path:
    """將單筆 Trade2 查價結果追加寫入 logs/trade_price_history.jsonl，供後續 Agent 分析調參。"""
    dst = Path(log_path) if log_path is not None else TRADE_HISTORY_LOG_PATH
    dst.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": result.queried_at or now_timestamp(),
        "league": league,
        "sample_source": sample_source,  # "potential" | "explore_low" | "manual"
        "tab": entry.tab,
        "item_class": entry.item_class,
        "rarity": entry.rarity,
        "base_type": entry.base_type,
        "display_title": entry.display_title,
        "item_level": int(entry.item_level),
        "quality": int(entry.quality),
        "sockets": int(entry.sockets),
        "corrupted": bool(entry.corrupted),
        "mods": list(entry.mods),
        "local_score": int(entry.appraisal_score),
        "local_grade": entry.appraisal_grade,
        "local_action": entry.appraisal_action,
        "local_reasons": list(entry.appraisal_reasons),
        "query_notes": list(result.query_notes),
        "trade_ok": bool(result.ok),
        "total_listings": int(result.total_listings),
        "sample_count": int(result.sample_count),
        "median_ex": float(result.median_ex),
        "min_ex": float(result.min_ex),
        "max_ex": float(result.max_ex),
        "median_div": float(result.median_div),
        "display_text": result.display_text,
        "trade_url": result.trade_url,
        "error": result.error,
    }
    with open(dst, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return dst


def load_trade_history(log_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """載入所有歷史 Trade2 查價 JSONL 紀錄。"""
    src = Path(log_path) if log_path is not None else TRADE_HISTORY_LOG_PATH
    if not src.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        with open(src, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if isinstance(obj, dict):
                        out.append(obj)
                except json.JSONDecodeError:
                    continue
    except OSError as exc:
        logger.warning("[Trade2Pricer] 讀取查價紀錄失敗：%s", exc)
    return out


def select_low_score_exploration_samples(
    all_entries: list[CatalogEntry],
    primary_entries: list[CatalogEntry],
    *,
    ratio: float = 0.20,
    max_samples: int = 8,
    min_ilvl: int = 60,
    seed: Optional[int] = None,
) -> list[CatalogEntry]:
    """
    ε-greedy 分層抽查低評分物品（防漏網之魚＋替 Agent 累積負樣本校準評分權重）：
      - 依主佇列筆數抽出約 20%（最少 1 件、最多 max_samples 件）尚未查價的 B / 邊緣 C 級物品
      - 優先 70% 抽 B 級（28–47 分）、30% 抽較高物等 C 級（避免把珍貴配額浪費在低等垃圾白裝）
    """
    if not primary_entries or ratio <= 0:
        return []
    target_n = min(max_samples, max(1, int(round(len(primary_entries) * ratio))))
    primary_ids = {id(e) for e in primary_entries}

    b_pool: list[CatalogEntry] = []
    c_pool: list[CatalogEntry] = []
    for e in all_entries:
        if id(e) in primary_ids or e.trade_checked_at:
            continue
        if e.rarity in ("currency", "normal") or not e.mods:
            continue
        if not e.appraisal_grade:
            e.refresh_appraisal()
        if e.appraisal_grade == "B":
            b_pool.append(e)
        elif e.appraisal_grade == "C" and (e.item_level >= min_ilvl or e.appraisal_score >= 16):
            c_pool.append(e)

    rng = random.Random(seed)
    rng.shuffle(b_pool)
    rng.shuffle(c_pool)

    picked: list[CatalogEntry] = []
    want_b = max(1, int(round(target_n * 0.7))) if b_pool else 0
    picked.extend(b_pool[:want_b])
    rem = target_n - len(picked)
    if rem > 0 and c_pool:
        picked.extend(c_pool[:rem])
    rem = target_n - len(picked)
    if rem > 0 and len(b_pool) > want_b:
        picked.extend(b_pool[want_b : want_b + rem])
    return picked[:target_n]


def analyze_trade_price_history(
    log_path: Optional[Path] = None,
    *,
    fp_max_ex: float = 3.0,
    fn_min_ex: float = 15.0,
) -> dict[str, Any]:
    """
    分析 logs/trade_price_history.jsonl 中的本地評分與真實 Trade2 市價偏差：
      - false_positives（虛高）：本地 S/A 級但實際直購價 ≤ fp_max_ex Ex
      - false_negatives（漏網之魚）：本地 B/C 級（抽查命中）但實際直購價 ≥ fn_min_ex Ex
    """
    rows = [r for r in load_trade_history(log_path) if r.get("trade_ok")]
    by_grade: dict[str, list[float]] = {"S": [], "A": [], "B": [], "C": []}
    by_source: dict[str, int] = {}
    false_positives: list[dict[str, Any]] = []
    false_negatives: list[dict[str, Any]] = []
    fp_reason_counts: dict[str, int] = {}

    for r in rows:
        src = str(r.get("sample_source", "potential") or "potential")
        by_source[src] = by_source.get(src, 0) + 1
        gr = str(r.get("local_grade", "") or "").upper()
        med_ex = float(r.get("median_ex", 0.0) or 0.0)
        sc = int(r.get("local_score", 0) or 0)
        total = int(r.get("total_listings", 0) or 0)
        if gr in by_grade and med_ex > 0:
            by_grade[gr].append(med_ex)

        # 虛高高估：S/A 級且市場上有掛單但均價很低
        if gr in ("S", "A") and total >= 2 and 0 < med_ex <= fp_max_ex:
            false_positives.append(r)
            for rsn in r.get("local_reasons") or []:
                tag = str(rsn).split("(")[0].strip()
                if tag:
                    fp_reason_counts[tag] = fp_reason_counts.get(tag, 0) + 1

        # 漏網之魚：B/C 級但實際賣得出高價
        if (gr in ("B", "C") or sc < 48) and med_ex >= fn_min_ex:
            false_negatives.append(r)

    grade_stats: dict[str, dict[str, float | int]] = {}
    for g, vals in by_grade.items():
        if not vals:
            grade_stats[g] = {"count": 0, "median_ex": 0.0, "avg_ex": 0.0}
            continue
        vs = sorted(vals)
        mid = len(vs) // 2
        med = vs[mid] if len(vs) % 2 == 1 else (vs[mid - 1] + vs[mid]) * 0.5
        grade_stats[g] = {
            "count": len(vs),
            "median_ex": round(med, 1),
            "avg_ex": round(sum(vs) / len(vs), 1),
        }

    false_negatives.sort(key=lambda x: float(x.get("median_ex", 0.0)), reverse=True)
    false_positives.sort(key=lambda x: int(x.get("local_score", 0)), reverse=True)
    top_fp_reasons = sorted(fp_reason_counts.items(), key=lambda kv: kv[1], reverse=True)[:8]

    return {
        "total_valid": len(rows),
        "by_source": by_source,
        "grade_stats": grade_stats,
        "false_positives": false_positives,
        "false_negatives": false_negatives,
        "top_fp_reasons": top_fp_reasons,
        "log_path": str(Path(log_path) if log_path is not None else TRADE_HISTORY_LOG_PATH),
    }


def format_calibration_report_markdown(analysis: dict[str, Any]) -> str:
    """將評分偏差分析格式化為精簡 Markdown，方便玩家檢視或直接貼給 AI Agent 調整權重檔。"""
    lines = [
        f"# Auto_POE2 評分標準校準分析報告（{now_timestamp()}）",
        "",
        f"- 有效 Trade2 查價樣本：**{analysis['total_valid']} 筆**（來源分佈：{analysis['by_source']}）",
        f"- 原始 JSONL 日誌：`{analysis['log_path']}`",
        "- 權重設定檔：`config/item_appraisal_rules.json`",
        "",
        "## 各評級真實市價分佈",
        "| 本地評級 | 有價樣本數 | 真實中位數 (Ex) | 真實平均 (Ex) |",
        "|---|---:|---:|---:|",
    ]
    for g in ("S", "A", "B", "C"):
        st = analysis["grade_stats"].get(g) or {}
        lines.append(
            f"| **{g}** | {st.get('count', 0)} | {st.get('median_ex', 0.0):.1f} | {st.get('avg_ex', 0.0):.1f} |"
        )

    fns = analysis.get("false_negatives") or []
    lines.append("")
    lines.append(f"## 🟢 漏網之魚（本地評分 B/C 但實價高，共 {len(fns)} 件 — 建議加權或加入 custom_mod_bonuses）")
    if not fns:
        lines.append("- 目前尚無明顯低估漏網之魚（建議維持開啟 20% 低分隨機抽查持續收集樣本）。")
    else:
        for r in fns[:12]:
            mods = " / ".join((r.get("mods") or [])[:4])
            lines.append(
                f"- **{r.get('display_text')}** · 本地 `{r.get('local_grade')}({r.get('local_score')})` · "
                f"[{r.get('item_class')} ilvl{r.get('item_level')}] {r.get('display_title')} — 詞綴：`{mods}`"
            )

    fps = analysis.get("false_positives") or []
    lines.append("")
    lines.append(f"## 🔴 虛高高估（本地評分 S/A 但實價低，共 {len(fps)} 件 — 建議調降對應詞權重）")
    if not fps:
        lines.append("- 目前尚無明顯高估虛胖案例。")
    else:
        if analysis.get("top_fp_reasons"):
            top_r = " · ".join(f"{k}({v}次)" for k, v in analysis["top_fp_reasons"])
            lines.append(f"- 最常造成虛高的評分項目：{top_r}")
        for r in fps[:12]:
            rsns = " / ".join((r.get("local_reasons") or [])[:4])
            lines.append(
                f"- **{r.get('display_text')}** · 本地 `{r.get('local_grade')}({r.get('local_score')})` · "
                f"[{r.get('item_class')} ilvl{r.get('item_level')}] {r.get('display_title')} — 理由：`{rsns}`"
            )
    return "\n".join(lines) + "\n"


class ModStatIndex:
    """將 Poe2ModDatabase 建置為 O(1) 正規化模板查表，快速映射繁中詞綴 → 官方 stat_id。"""

    def __init__(self, mod_db: Optional[Poe2ModDatabase] = None) -> None:
        self._db = mod_db or Poe2ModDatabase()
        self._by_norm: dict[str, list[ModEntry]] = {}
        self._built = False

    def ensure_loaded(self, *, allow_network_sync: bool = False) -> bool:
        if self._built:
            return bool(self._by_norm)
        loaded = self._db.is_loaded or self._db.load_cache()
        if not loaded and allow_network_sync:
            loaded = self._db.sync_from_official()
        if loaded:
            self._build_index()
        self._built = True
        return bool(self._by_norm)

    def _build_index(self) -> None:
        self._by_norm.clear()
        for entry in self._db.all_entries():
            if not entry.id or entry.id.endswith(":neg"):
                continue
            norm = normalize_mod_template(entry.text)
            if norm:
                self._by_norm.setdefault(norm, []).append(entry)

    def match_stat_id(self, mod_line: str) -> Optional[str]:
        """將一條裝備詞綴比對至官方 stat_id（優先 explicit，再嘗試 implicit/desecrated）。"""
        norm = normalize_mod_template(mod_line)
        if not norm:
            return None
        cands = self._by_norm.get(norm)
        if not cands:
            # 容錯：去除開頭 '+' 再比一次
            cands = self._by_norm.get(norm.lstrip("+")) or self._by_norm.get("+" + norm)
        if not cands:
            return None
        for grp in ("explicit", "desecrated", "implicit", "fractured"):
            for e in cands:
                if e.group == grp and e.id:
                    return e.id
        return cands[0].id or None


def build_trade2_query(
    entry: CatalogEntry,
    stat_index: Optional[ModStatIndex] = None,
    *,
    max_stat_filters: int = 2,
) -> tuple[dict[str, Any], list[str]]:
    """
    依倉存條目組裝官方 Trade2 POST 查詢 JSON 與用到的篩選摘要。
    預設取前 2 條最具代表性高分詞綴（80% 保守下限），兼顧精準度與一次命中率。
    """
    query: dict[str, Any] = {
        "status": {"option": "securable"},
        "stats": [{"type": "and", "filters": []}],
    }
    filters: dict[str, Any] = {}
    used_notes: list[str] = []

    rar = (entry.rarity or "").lower()
    if rar == "unique":
        if entry.name:
            query["name"] = entry.name
        if entry.base_type:
            query["type"] = entry.base_type
        used_notes.append(f"傳奇:{entry.name or entry.base_type}")
    elif rar == "normal":
        if entry.base_type:
            query["type"] = entry.base_type
        filters["type_filters"] = {"filters": {"rarity": {"option": "normal"}}}
        if entry.item_level >= 75:
            filters["misc_filters"] = {"filters": {"ilvl": {"min": entry.item_level}}}
            used_notes.append(f"白底 {entry.base_type} ilvl≥{entry.item_level}")
        else:
            used_notes.append(f"白底 {entry.base_type}")
    else:
        cat_opt = _CLASS_TO_TRADE_CATEGORY.get((entry.item_class or "").strip().lower())
        if cat_opt:
            filters["type_filters"] = {"filters": {"category": {"option": cat_opt}}}
            used_notes.append(entry.item_class)
        elif entry.base_type:
            query["type"] = entry.base_type
            used_notes.append(entry.base_type)

        if entry.item_level >= 81:
            filters["misc_filters"] = {"filters": {"ilvl": {"min": entry.item_level}}}

        appraisal = appraise_item_fields(
            item_class=entry.item_class,
            rarity=entry.rarity,
            base_type=entry.base_type,
            display_title=entry.display_title,
            item_level=entry.item_level,
            quality=entry.quality,
            sockets=entry.sockets,
            corrupted=entry.corrupted,
            mods=entry.mods,
            price_ex=entry.price_ex,
        )
        candidate_lines = appraisal.key_mod_lines or list(entry.mods[:4])
        stat_filters: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        if stat_index is not None:
            for line in candidate_lines:
                if len(stat_filters) >= max_stat_filters:
                    break
                sid = stat_index.match_stat_id(line)
                if not sid or sid in seen_ids:
                    continue
                seen_ids.add(sid)
                sf: dict[str, Any] = {"id": sid}
                min_v = extract_mod_min_value(line)
                if min_v is not None:
                    sf["value"] = {"min": min_v}
                stat_filters.append(sf)
                used_notes.append(line[:18])
        query["stats"][0]["filters"] = stat_filters

    if filters:
        query["filters"] = filters

    return {"query": query, "sort": {"price": "asc"}}, used_notes


class Poe2TradePricer:
    """單件官方 Trade2 查價客戶端（含動態標頭限流保護與連線逾時容錯）。"""

    def __init__(
        self,
        *,
        mod_db: Optional[Poe2ModDatabase] = None,
        price_db: Optional[Poe2PriceDatabase] = None,
        min_search_interval_sec: float = 11.5,
        timeout_sec: float = 12.0,
        league: str = "",
    ) -> None:
        self._stat_index = ModStatIndex(mod_db)
        self._price_db = price_db
        self.min_search_interval_sec = max(2.0, float(min_search_interval_sec))
        self.timeout_sec = float(timeout_sec)
        self._league = league.strip()
        self._last_search_ts: float = 0.0
        self._next_allowed_search_ts: float = 0.0
        self._next_allowed_fetch_ts: float = 0.0

    @property
    def league(self) -> str:
        return self._league

    def resolve_active_league(self) -> str:
        if self._league:
            return self._league
        req = urllib.request.Request(
            _LEAGUES_URL,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            rows = data.get("result") or []
            for row in rows:
                lid = str(row.get("id", "") or "").strip()
                if lid and "標準" not in lid and "專家" not in lid and "Standard" not in lid and "Hardcore" not in lid:
                    self._league = lid
                    return self._league
            if rows:
                self._league = str(rows[0].get("id", "") or "標準模式")
        except Exception as exc:
            logger.warning("[Trade2Pricer] 自動偵測賽季失敗，回退預設賽季：%s", exc)
            self._league = "瓦爾克拉斯征服者"
        return self._league

    def _wait_until(self, target_ts: float, stop_event: Optional[threading.Event]) -> bool:
        """可中斷等待至目標時間戳；若收到 stop_event 提前中止回傳 False。"""
        while True:
            if stop_event is not None and stop_event.is_set():
                return False
            rem = target_ts - time.monotonic()
            if rem <= 0:
                return True
            time.sleep(min(0.25, rem))

    def price_entry(
        self,
        entry: CatalogEntry,
        *,
        stop_event: Optional[threading.Event] = None,
    ) -> TradePriceResult:
        """對單件倉存條目執行一次低速安全的官方 Trade2 查價。"""
        self._stat_index.ensure_loaded(allow_network_sync=True)
        league = self.resolve_active_league()
        payload, used_notes = build_trade2_query(entry, self._stat_index, max_stat_filters=2)

        # 嚴格遵守最低查價間隔與前次限流標頭建議等待時間
        earliest = max(
            self._last_search_ts + self.min_search_interval_sec,
            self._next_allowed_search_ts,
        )
        if not self._wait_until(earliest, stop_event):
            return TradePriceResult(ok=False, display_text="已中止", error="stopped")

        search_url = f"{_TW_BASE}/api/trade2/search/poe2/{urllib.parse.quote(league)}"
        hdrs = {
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(search_url, data=body, headers=hdrs, method="POST")

        self._last_search_ts = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                extra_wait = parse_rate_limit_headers(
                    resp.headers.get("X-Rate-Limit-Ip", ""),
                    resp.headers.get("X-Rate-Limit-Ip-State", ""),
                )
                if extra_wait > 0:
                    self._next_allowed_search_ts = time.monotonic() + extra_wait
                s_data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                retry = float(exc.headers.get("Retry-After", "60") or "60")
                self._next_allowed_search_ts = time.monotonic() + retry + 2.0
                return TradePriceResult(
                    ok=False,
                    display_text=f"限流冷卻 ({int(retry)}s)",
                    error=f"HTTP 429 Retry-After={retry}",
                )
            return TradePriceResult(
                ok=False,
                display_text=f"查價錯誤 ({exc.code})",
                error=f"HTTP {exc.code}",
            )
        except Exception as exc:
            return TradePriceResult(ok=False, display_text="連線逾時", error=str(exc))

        qid = str(s_data.get("id", "") or "")
        total = int(s_data.get("total", 0) or 0)
        ids = [str(x) for x in (s_data.get("result") or [])[:8]]
        web_url = (
            f"{_TW_BASE}/trade2/search/poe2/{urllib.parse.quote(league)}/{urllib.parse.quote(qid)}"
            if qid
            else ""
        )
        if not ids:
            return TradePriceResult(
                ok=True,
                total_listings=total,
                sample_count=0,
                display_text="無相近直購 (0筆)",
                trade_url=web_url,
                query_notes=used_notes,
            )

        # Fetch 階段同樣遵守 fetch 專屬限流
        if not self._wait_until(
            max(time.monotonic() + 0.35, self._next_allowed_fetch_ts), stop_event
        ):
            return TradePriceResult(ok=False, display_text="已中止", error="stopped")

        fetch_url = (
            f"{_TW_BASE}/api/trade2/fetch/{','.join(ids)}"
            f"?query={urllib.parse.quote(qid)}"
        )
        try:
            with urllib.request.urlopen(
                urllib.request.Request(fetch_url, headers=hdrs), timeout=self.timeout_sec
            ) as fresp:
                f_wait = parse_rate_limit_headers(
                    fresp.headers.get("X-Rate-Limit-Ip", ""),
                    fresp.headers.get("X-Rate-Limit-Ip-State", ""),
                )
                if f_wait > 0:
                    self._next_allowed_fetch_ts = time.monotonic() + f_wait
                f_data = json.loads(fresp.read().decode("utf-8"))
        except Exception as exc:
            return TradePriceResult(
                ok=False,
                total_listings=total,
                display_text=f"找到 {total} 筆（讀取價格失敗）",
                trade_url=web_url,
                error=str(exc),
            )

        div_to_ex = (
            float(self._price_db.divine_in_exalted)
            if (self._price_db is not None and self._price_db.divine_in_exalted > 1.0)
            else 200.0
        )
        ex_vals: list[float] = []
        for row in f_data.get("result") or []:
            price = (row.get("listing") or {}).get("price") or {}
            amt = price.get("amount")
            cur = price.get("currency")
            if isinstance(amt, (int, float)) and amt > 0 and cur:
                ex_vals.append(currency_to_exalted(float(amt), str(cur), divine_to_ex=div_to_ex))

        if not ex_vals:
            return TradePriceResult(
                ok=True,
                total_listings=total,
                sample_count=0,
                display_text=f"有 {total} 筆（無標價）",
                trade_url=web_url,
                query_notes=used_notes,
            )

        ex_vals.sort()
        # 樣本 ≥4 筆時踢除最低 1 筆防假掛壓價
        trimmed = ex_vals[1:] if len(ex_vals) >= 4 else ex_vals
        mid = len(trimmed) // 2
        median_ex = (
            trimmed[mid]
            if len(trimmed) % 2 == 1
            else (trimmed[mid - 1] + trimmed[mid]) * 0.5
        )
        min_ex = trimmed[0]
        max_ex = trimmed[-1]
        median_div = median_ex / max(1.0, div_to_ex)

        if median_div >= 1.0:
            disp = f"~{median_div:.2f} Div ({total}筆)"
        elif min_ex != max_ex and max_ex <= 999:
            disp = f"~{median_ex:.0f} Ex ({min_ex:.0f}–{max_ex:.0f} · {total}筆)"
        else:
            disp = f"~{median_ex:.1f} Ex ({total}筆)"

        return TradePriceResult(
            ok=True,
            total_listings=total,
            sample_count=len(ex_vals),
            median_ex=round(median_ex, 2),
            min_ex=round(min_ex, 2),
            max_ex=round(max_ex, 2),
            median_div=round(median_div, 4),
            display_text=disp,
            trade_url=web_url,
            query_notes=used_notes,
        )


class BackgroundTradePriceQueue:
    """
    背景低速 Trade2 查價佇列管理器：
      - 讓玩家將潛力裝備集中放入 Temp2 後，於背景每 ~12 秒安全查 1 件
      - 支援混入 ~20% B/C 低分件隨機抽查（sample_source='explore_low'），防止新賽季漏網之魚
      - 每查完 1 件立即更新 CatalogEntry、寫回 config/stash_catalog.json 並追加寫入 logs/trade_price_history.jsonl
    """

    def __init__(
        self,
        *,
        catalog: StashCatalog,
        pricer: Optional[Poe2TradePricer] = None,
        history_log_path: Optional[Path] = None,
        on_item_priced: Optional[Callable[[CatalogEntry, TradePriceResult], None]] = None,
        on_progress: Optional[Callable[[int, int, str], None]] = None,
        on_finished: Optional[Callable[[int, int, bool], None]] = None,
    ) -> None:
        self._catalog = catalog
        self._pricer = pricer or Poe2TradePricer()
        self._history_log_path = history_log_path
        self._on_item_priced = on_item_priced
        self._on_progress = on_progress
        self._on_finished = on_finished

        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._done_count = 0
        self._total_count = 0

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._stop_evt.set()

    def start(
        self,
        entries: list[CatalogEntry],
        *,
        sample_sources: Optional[dict[int, str]] = None,
    ) -> bool:
        """啟動背景低速查價佇列；若已有佇列在執行中則回傳 False。"""
        with self._lock:
            if self.is_running or not entries:
                return False
            self._stop_evt.clear()
            targets = list(entries)
            sources = dict(sample_sources or {})
            self._done_count = 0
            self._total_count = len(targets)
            self._thread = threading.Thread(
                target=self._worker,
                args=(targets, sources),
                daemon=True,
                name="BackgroundTrade2Pricer",
            )
            self._thread.start()
            return True

    def _worker(
        self, targets: list[CatalogEntry], sources: dict[int, str]
    ) -> None:
        total = len(targets)
        done = 0
        succeeded = 0
        explore_cnt = sum(1 for e in targets if sources.get(id(e)) == "explore_low")
        est_min = max(1, int(round((total * self._pricer.min_search_interval_sec) / 60.0)))
        exp_note = f"（含 {explore_cnt} 件低分抽查）" if explore_cnt else ""
        if self._on_progress is not None:
            self._on_progress(
                0,
                total,
                f"🌐 背景查價佇列已啟動：共 {total} 件{exp_note}（間隔 {self._pricer.min_search_interval_sec:.0f}s 防限流，預估約 {est_min} 分鐘）…",
            )

        for idx, entry in enumerate(targets, start=1):
            if self._stop_evt.is_set():
                break
            src_tag = sources.get(id(entry), "potential")
            tag_disp = "[低分抽查]" if src_tag == "explore_low" else ""
            if self._on_progress is not None:
                self._on_progress(
                    done,
                    total,
                    f"🌐 背景查價 ({idx}/{total}){tag_disp}：正在查詢 [{entry.tab.upper()}] {entry.display_title}…",
                )
            res = self._pricer.price_entry(entry, stop_event=self._stop_evt)
            if self._stop_evt.is_set() and res.error == "stopped":
                break

            done += 1
            if res.ok:
                succeeded += 1
                entry.trade_price_text = res.display_text
                entry.trade_url = res.trade_url
                entry.trade_checked_at = res.queried_at
                if res.median_ex > 0:
                    entry.price_ex = res.median_ex
                    entry.price_div = res.median_div
                try:
                    self._catalog.save()
                except Exception as exc:
                    logger.warning("[BackgroundTrade2Pricer] 儲存查價結果失敗：%s", exc)
            else:
                entry.trade_price_text = res.display_text or "查價略過"

            # 每筆查詢皆寫入結構化 JSONL 日誌，供後續 Agent 分析偏差並校準評分權重
            try:
                append_trade_history(
                    entry,
                    res,
                    league=getattr(self._pricer, "league", ""),
                    sample_source=src_tag,
                    log_path=self._history_log_path,
                )
            except Exception as exc:
                logger.warning("[BackgroundTrade2Pricer] 寫入查價 JSONL 紀錄失敗：%s", exc)

            if self._on_item_priced is not None:
                self._on_item_priced(entry, res)

        aborted = self._stop_evt.is_set()
        if self._on_finished is not None:
            self._on_finished(succeeded, total, aborted)
