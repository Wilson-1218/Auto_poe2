"""
core/item_parser.py
POE2 官方剪貼簿物品解析器（支援 Ctrl+C / Ctrl+Alt+C、繁體中文與英文客戶端）與通用規則比對引擎。

共用支援未來 v3.0 三大鍵鼠自動化模組：
  1. 自動祭祀（Ritual）快速選貨：依名稱／分類／基底／稀有度／詞綴規則決定兌換或延後
  2. 半自動做裝（Crafting）：解析前綴／後綴數量、階層（Tier）、數值門檻，命中目標立刻停手
  3. 換界石（Waystone）洗詞與分類：解析階級、復活數、掉落率、怪群、危險詞綴黑名單與分頁歸類
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

_SECTION_SEP = "--------"

_RARITY_NORMALIZE: dict[str, str] = {
    "普通": "normal",
    "中": "normal",  # POE2 繁中客戶端將白裝稀有度翻譯為「中」
    "normal": "normal",
    "魔法": "magic",
    "magic": "magic",
    "稀有": "rare",
    "rare": "rare",
    "傳奇": "unique",
    "unique": "unique",
    "通貨": "currency",
    "currency": "currency",
    "寶石": "gem",
    "gem": "gem",
}

# 欄位關鍵字（繁中 + 英文）
_RE_ITEM_CLASS = re.compile(r"^(?:物品種類|Item Class)\s*[:：]\s*(.+)$")
_RE_RARITY = re.compile(r"^(?:稀有度|Rarity)\s*[:：]\s*(.+)$")
_RE_ITEM_LEVEL = re.compile(r"^(?:物品等級|Item Level)\s*[:：]\s*(\d+)")
_RE_QUALITY = re.compile(r"^(?:品質|Quality)\s*[:：]\s*\+?(\d+)%")
_RE_STACK = re.compile(r"^(?:堆疊數量|Stack Size)\s*[:：]\s*([\d,]+)\s*/\s*([\d,]+)")
_RE_WAYSTONE_TIER_HEADER = re.compile(
    r"(?:換界石（階級\s*(\d+)）|換界石\(階級\s*(\d+)\)|Waystone\s*\(Tier\s*(\d+)\)|Waystone Tier\s*[:：]\s*(\d+))"
)
_RE_WAYSTONE_DROP = re.compile(
    r"^(?:換界石掉落機率|Waystone Drop Chance)\s*[:：]\s*\+?(-?\d+(?:\.\d+)?)%"
)
_RE_ITEM_RARITY_STAT = re.compile(
    r"^(?:物品稀有度|Item Rarity)\s*[:：]\s*\+?(-?\d+(?:\.\d+)?)%"
)
_RE_PACK_SIZE = re.compile(
    r"^(?:怪群大小|Monster Pack Size|Pack Size)\s*[:：]\s*\+?(-?\d+(?:\.\d+)?)%"
)
_RE_MONSTER_EFF = re.compile(
    r"^(?:怪物效能|Monster Effectiveness)\s*[:：]\s*\+?(-?\d+(?:\.\d+)?)%"
)
_RE_REVIVES = re.compile(
    r"^(?:可用的復活數|Revives Available)\s*[:：]\s*(\d+)"
)

# Ctrl+Alt+C 詞綴標頭：
#   { 前綴 "侯爵的"(階層：5) — 傷害,暴擊 }
#   { 後綴 "疲勞之"(階層：1) }
#   { 傳奇詞綴 — 寶石 }
#   { Prefix Modifier "Lord's" (Tier: 5) — Damage }
_RE_MOD_HEADER = re.compile(
    r"^\{\s*(前綴|後綴|基底詞綴|傳奇詞綴|破裂詞綴|附魔|"
    r"Prefix(?:\s+Modifier)?|Suffix(?:\s+Modifier)?|Implicit(?:\s+Modifier)?|"
    r"Unique(?:\s+Modifier)?|Fractured(?:\s+Modifier)?|Enchant(?:\s+Modifier)?)"
    r'(?:\s*"([^"]+)")?'
    r"(?:\s*\((?:階層|Tier)\s*[:：]\s*(\d+)\))?"
    r"(?:\s*[—\-]\s*([^}]+?))?"
    r"\s*\}$"
)

# 去除 Ctrl+Alt+C 數值範圍括號：例如 "增加41(39-44)%精魂" → "增加41%精魂"
_RE_ROLL_RANGE = re.compile(r"\(\s*-?\d+(?:\.\d+)?\s*[-–—]\s*-?\d+(?:\.\d+)?\s*\)")
_RE_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")

_MOD_KIND_MAP: dict[str, str] = {
    "前綴": "prefix",
    "prefix": "prefix",
    "prefix modifier": "prefix",
    "後綴": "suffix",
    "suffix": "suffix",
    "suffix modifier": "suffix",
    "基底詞綴": "implicit",
    "implicit": "implicit",
    "implicit modifier": "implicit",
    "傳奇詞綴": "unique",
    "unique": "unique",
    "unique modifier": "unique",
    "破裂詞綴": "fractured",
    "fractured": "fractured",
    "fractured modifier": "fractured",
    "附魔": "enchant",
    "enchant": "enchant",
    "enchant modifier": "enchant",
}

_NON_MOD_LINE_PREFIXES: tuple[str, ...] = (
    "需求:",
    "需求：",
    "Requirements:",
    "物品等級:",
    "物品等級：",
    "Item Level:",
    "品質:",
    "品質：",
    "Quality:",
    "堆疊數量:",
    "堆疊數量：",
    "Stack Size:",
    "插槽:",
    "Sockets:",
    "賦予技能:",
    "Grants Skill:",
    "可用於地圖裝置",
    "Can be used in a Map Device",
    "在你的背包內右鍵點擊",
    "Right click this item",
)


@dataclass(frozen=True)
class ItemMod:
    """單條裝備／換界石詞綴（含 Ctrl+Alt+C 階層與數值提取）。"""

    text: str                         # 去除 (min-max) 範圍後的乾淨詞綴文字
    raw_text: str                     # 原始行（可能含 41(39-44)）
    kind: str = "explicit"            # prefix | suffix | implicit | unique | fractured | enchant | explicit
    mod_name: str = ""                # 例如 "侯爵的"
    tier: Optional[int] = None        # 例如 5
    tags: tuple[str, ...] = ()        # 例如 ("傷害", "暴擊")
    values: tuple[float, ...] = ()    # 從 text 提取的數值，例如 (41.0,)


@dataclass
class ParsedItem:
    """POE2 剪貼簿物品結構化解析結果。"""

    item_class: str = ""
    rarity_raw: str = ""
    rarity: str = "unknown"           # normal | magic | rare | unique | currency | gem | unknown
    name: str = ""                    # 物品名稱（通貨／普通裝備時與 base_type 相同）
    base_type: str = ""               # 基底名稱（例如 魔道權杖、鍛鐵之冠、換界石（階級 15））
    item_level: Optional[int] = None
    quality: int = 0
    stack_size: int = 1
    stack_max: int = 1
    corrupted: bool = False
    unidentified: bool = False

    # 換界石專用數值
    waystone_tier: Optional[int] = None
    waystone_drop_pct: float = 0.0
    item_rarity_pct: float = 0.0
    pack_size_pct: float = 0.0
    monster_effectiveness_pct: float = 0.0
    revives_available: Optional[int] = None

    # 詞綴與前／後綴計數
    mods: list[ItemMod] = field(default_factory=list)
    prefix_count: int = 0
    suffix_count: int = 0
    has_detailed_tiers: bool = False  # True 表示來源為 Ctrl+Alt+C，含精確前後綴與階層

    raw_text: str = ""
    fingerprint: str = ""

    @property
    def max_affixes_per_side(self) -> int:
        if self.rarity == "magic":
            return 1
        if self.rarity == "rare":
            return 3
        return 0

    @property
    def open_prefixes(self) -> int:
        return max(0, self.max_affixes_per_side - self.prefix_count)

    @property
    def open_suffixes(self) -> int:
        return max(0, self.max_affixes_per_side - self.suffix_count)

    @property
    def display_title(self) -> str:
        if self.name and self.base_type and self.name != self.base_type:
            return f"{self.name} · {self.base_type}"
        return self.name or self.base_type or self.item_class or "(未知物品)"


def _clean_mod_text(line: str) -> str:
    cleaned = _RE_ROLL_RANGE.sub("", line).strip()
    # 清理多餘空白
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned


def _extract_numbers(text: str) -> tuple[float, ...]:
    out: list[float] = []
    for m in _RE_NUMBER.finditer(text):
        try:
            out.append(float(m.group(0)))
        except ValueError:
            pass
    return tuple(out)


def _is_probable_mod_section(lines: list[str]) -> bool:
    """在非 Ctrl+Alt+C 純文字模式下，判斷某段落是否為詞綴區塊。"""
    if not lines:
        return False
    # 若含 { 前綴 / 後綴 / 傳奇詞綴 } 必定是詞綴區
    if any(_RE_MOD_HEADER.match(ln) for ln in lines):
        return True
    # 若整段都是屬性或說明，排除
    first = lines[0]
    if any(first.startswith(p) for p in _NON_MOD_LINE_PREFIXES):
        return False
    if first in ("已汙染", "已腐化", "Corrupted", "未鑑定", "Unidentified"):
        return False
    # 屬性段特徵（多數行帶冒號且含 (augmented) 或「需求:」）
    colon_lines = sum(1 for ln in lines if ":" in ln or "：" in ln)
    if colon_lines == len(lines) and not any("%" in ln and ("增加" in ln or "increased" in ln.lower()) for ln in lines):
        return False
    # 若包含數值或典型詞綴詞彙，視為詞綴段
    joined = " ".join(lines)
    if any(
        tok in joined
        for tok in (
            "+",
            "%",
            "增加",
            "減少",
            "更少",
            "更多",
            "怪物",
            "玩家",
            "區域中",
            "increased",
            "reduced",
            "more",
            "less",
            "Monsters",
            "Players",
        )
    ):
        return True
    return False


def parse_poe2_item(raw_text: str) -> Optional[ParsedItem]:
    """
    將 POE2 剪貼簿文字解析為 ParsedItem。若文字不像合法 POE2 物品，回傳 None。
    """
    if not raw_text or not raw_text.strip():
        return None
    norm = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    sections = [
        [ln.strip() for ln in sec.split("\n") if ln.strip()]
        for sec in norm.split(_SECTION_SEP)
    ]
    sections = [sec for sec in sections if sec]
    if not sections:
        return None

    header = sections[0]
    item_class = ""
    rarity_raw = ""
    name_lines: list[str] = []

    for ln in header:
        m_cls = _RE_ITEM_CLASS.match(ln)
        if m_cls:
            item_class = m_cls.group(1).strip()
            continue
        m_rar = _RE_RARITY.match(ln)
        if m_rar:
            rarity_raw = m_rar.group(1).strip()
            continue
        name_lines.append(ln)

    if not item_class and not rarity_raw:
        return None

    rarity = _RARITY_NORMALIZE.get(rarity_raw.lower(), _RARITY_NORMALIZE.get(rarity_raw, "unknown"))
    name = name_lines[0] if name_lines else ""
    base_type = name_lines[1] if len(name_lines) >= 2 else name

    item = ParsedItem(
        item_class=item_class,
        rarity_raw=rarity_raw,
        rarity=rarity,
        name=name,
        base_type=base_type,
        raw_text=norm,
        fingerprint=hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16],
    )

    # 檢查標題行是否有換界石階級（例如 換界石（階級 15））
    for ln in name_lines:
        m_wt = _RE_WAYSTONE_TIER_HEADER.search(ln)
        if m_wt:
            tier_str = next((g for g in m_wt.groups() if g), None)
            if tier_str:
                item.waystone_tier = int(tier_str)

    # 解析後續各段落
    seen_ilvl = False
    for sec in sections[1:]:
        # 1. 狀態旗標與固定數值欄位
        for ln in sec:
            if ln in ("已汙染", "已腐化", "Corrupted"):
                item.corrupted = True
                continue
            if ln in ("未鑑定", "Unidentified"):
                item.unidentified = True
                continue
            if m := _RE_ITEM_LEVEL.match(ln):
                item.item_level = int(m.group(1))
                seen_ilvl = True
                continue
            if m := _RE_QUALITY.match(ln):
                item.quality = int(m.group(1))
                continue
            if m := _RE_STACK.match(ln):
                item.stack_size = int(m.group(1).replace(",", ""))
                item.stack_max = int(m.group(2).replace(",", ""))
                continue
            if m := _RE_WAYSTONE_TIER_HEADER.search(ln):
                tier_str = next((g for g in m.groups() if g), None)
                if tier_str and item.waystone_tier is None:
                    item.waystone_tier = int(tier_str)
            if m := _RE_WAYSTONE_DROP.match(ln):
                item.waystone_drop_pct = float(m.group(1))
                continue
            if m := _RE_ITEM_RARITY_STAT.match(ln):
                item.item_rarity_pct = float(m.group(1))
                continue
            if m := _RE_PACK_SIZE.match(ln):
                item.pack_size_pct = float(m.group(1))
                continue
            if m := _RE_MONSTER_EFF.match(ln):
                item.monster_effectiveness_pct = float(m.group(1))
                continue
            if m := _RE_REVIVES.match(ln):
                item.revives_available = int(m.group(1))
                continue

        # 2. 解析詞綴段（支援 Ctrl+Alt+C 帶階層標頭與多行複合詞綴）
        has_headers = any(_RE_MOD_HEADER.match(ln) for ln in sec)
        if has_headers:
            item.has_detailed_tiers = True
            cur_kind = "explicit"
            cur_name = ""
            cur_tier: Optional[int] = None
            cur_tags: tuple[str, ...] = ()
            for ln in sec:
                mh = _RE_MOD_HEADER.match(ln)
                if mh:
                    raw_kind = mh.group(1).strip()
                    cur_kind = _MOD_KIND_MAP.get(
                        raw_kind.lower(), _MOD_KIND_MAP.get(raw_kind, "explicit")
                    )
                    cur_name = (mh.group(2) or "").strip()
                    cur_tier = int(mh.group(3)) if mh.group(3) else None
                    tags_raw = (mh.group(4) or "").strip()
                    cur_tags = (
                        tuple(t.strip() for t in tags_raw.split(",") if t.strip())
                        if tags_raw
                        else ()
                    )
                    if cur_kind == "prefix":
                        item.prefix_count += 1
                    elif cur_kind == "suffix":
                        item.suffix_count += 1
                    continue
                clean = _clean_mod_text(ln)
                item.mods.append(
                    ItemMod(
                        text=clean,
                        raw_text=ln,
                        kind=cur_kind,
                        mod_name=cur_name,
                        tier=cur_tier,
                        tags=cur_tags,
                        values=_extract_numbers(clean),
                    )
                )
        elif seen_ilvl and item.rarity != "currency" and _is_probable_mod_section(sec):
            for ln in sec:
                if any(ln.startswith(p) for p in _NON_MOD_LINE_PREFIXES):
                    continue
                clean = _clean_mod_text(ln)
                item.mods.append(
                    ItemMod(
                        text=clean,
                        raw_text=ln,
                        kind="explicit",
                        values=_extract_numbers(clean),
                    )
                )

    return item


# ── 通用規則比對引擎（祭祀／做裝／換界石共用）─────────────────────────────


@dataclass(frozen=True)
class ModCondition:
    """單條詞綴匹配條件（支援子字串或正則＋最小數值＋最大階層）。"""

    pattern: str
    is_regex: bool = False
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    kind: Optional[str] = None        # 可選限定 "prefix" | "suffix" | "unique"
    min_tier: Optional[int] = None    # POE2 中階層數字越大越強（例如 T5+）；若設值則要求 tier >= min_tier

    def matches(self, mod: ItemMod) -> bool:
        if self.kind and mod.kind != self.kind:
            return False
        if self.min_tier is not None and (mod.tier is None or mod.tier < self.min_tier):
            return False
        if self.is_regex:
            if not re.search(self.pattern, mod.text, re.IGNORECASE):
                return False
        elif "#" in self.pattern:
            # 支援 GGG 官方詞綴佔位符 '#'（例如「增加#%精魂」精準匹配「增加41%精魂」）
            parts = [re.sub(r"\\ ", r"\\s*", re.escape(p)) for p in self.pattern.split("#")]
            rx = r"\s*[+-]?\d+(?:\.\d+)?\s*".join(parts)
            if not re.search(rx, mod.text, re.IGNORECASE):
                return False
        else:
            if self.pattern.lower() not in mod.text.lower():
                return False
        if self.min_value is not None:
            if not mod.values or max(mod.values) < self.min_value:
                return False
        if self.max_value is not None:
            if not mod.values or min(mod.values) > self.max_value:
                return False
        return True

    @classmethod
    def from_dict(cls, d: dict[str, Any] | str) -> ModCondition:
        if isinstance(d, str):
            return cls(pattern=d)
        return cls(
            pattern=str(d.get("pattern", "")),
            is_regex=bool(d.get("is_regex", False)),
            min_value=float(d["min_value"]) if d.get("min_value") is not None else None,
            max_value=float(d["max_value"]) if d.get("max_value") is not None else None,
            kind=str(d["kind"]) if d.get("kind") else None,
            min_tier=int(d["min_tier"]) if d.get("min_tier") is not None else None,
        )


@dataclass(frozen=True)
class ItemRule:
    """可由外部 JSON 載入的物品分類／選貨／做裝停手規則。"""

    id: str
    label: str
    action: str                                # 例如 "buy" | "defer" | "stop_craft" | "keep" | "reroll" | "stash:2"
    priority: int = 100                        # 數字越大越優先
    enabled: bool = True
    item_classes: tuple[str, ...] = ()         # 符合其一（空＝不限）
    rarities: tuple[str, ...] = ()             # normal/magic/rare/unique/currency（空＝不限）
    name_contains: tuple[str, ...] = ()        # 名稱或基底包含其一（空＝不限）
    min_item_level: Optional[int] = None
    min_stack_size: Optional[int] = None
    min_waystone_tier: Optional[int] = None
    min_waystone_drop_pct: Optional[float] = None
    min_item_rarity_pct: Optional[float] = None
    min_pack_size_pct: Optional[float] = None
    forbid_corrupted: bool = False
    require_corrupted: bool = False
    min_open_prefixes: Optional[int] = None
    min_open_suffixes: Optional[int] = None
    all_mods: tuple[ModCondition, ...] = ()    # 全部皆需命中（AND）
    any_mods: tuple[ModCondition, ...] = ()    # 至少命中 any_mods_min_count 條（OR / K-of-N）
    any_mods_min_count: int = 1
    forbid_mods: tuple[ModCondition, ...] = () # 命中任一即排除（危險詞黑名單）

    def matches(self, item: ParsedItem) -> bool:
        if not self.enabled:
            return False
        if self.item_classes:
            cls_l = item.item_class.lower()
            if not any(c.lower() in cls_l for c in self.item_classes):
                return False
        if self.rarities and item.rarity not in self.rarities:
            return False
        if self.name_contains:
            hay = f"{item.name} {item.base_type}".lower()
            if not any(tok.lower() in hay for tok in self.name_contains):
                return False
        if self.min_item_level is not None and (
            item.item_level is None or item.item_level < self.min_item_level
        ):
            return False
        if self.min_stack_size is not None and item.stack_size < self.min_stack_size:
            return False
        if self.min_waystone_tier is not None and (
            item.waystone_tier is None or item.waystone_tier < self.min_waystone_tier
        ):
            return False
        if self.min_waystone_drop_pct is not None and item.waystone_drop_pct < self.min_waystone_drop_pct:
            return False
        if self.min_item_rarity_pct is not None and item.item_rarity_pct < self.min_item_rarity_pct:
            return False
        if self.min_pack_size_pct is not None and item.pack_size_pct < self.min_pack_size_pct:
            return False
        if self.forbid_corrupted and item.corrupted:
            return False
        if self.require_corrupted and not item.corrupted:
            return False
        if self.min_open_prefixes is not None and item.open_prefixes < self.min_open_prefixes:
            return False
        if self.min_open_suffixes is not None and item.open_suffixes < self.min_open_suffixes:
            return False

        # 危險詞黑名單
        for cond in self.forbid_mods:
            if any(cond.matches(m) for m in item.mods):
                return False

        # AND 必要詞綴
        for cond in self.all_mods:
            if not any(cond.matches(m) for m in item.mods):
                return False

        # K-of-N 選配詞綴
        if self.any_mods:
            hits = sum(1 for cond in self.any_mods if any(cond.matches(m) for m in item.mods))
            if hits < max(1, int(self.any_mods_min_count)):
                return False

        return True

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ItemRule:
        return cls(
            id=str(d.get("id", "rule")),
            label=str(d.get("label", d.get("id", "rule"))),
            action=str(d.get("action", "keep")),
            priority=int(d.get("priority", 100)),
            enabled=bool(d.get("enabled", True)),
            item_classes=tuple(str(x) for x in d.get("item_classes", ())),
            rarities=tuple(str(x).lower() for x in d.get("rarities", ())),
            name_contains=tuple(str(x) for x in d.get("name_contains", ())),
            min_item_level=int(d["min_item_level"]) if d.get("min_item_level") is not None else None,
            min_stack_size=int(d["min_stack_size"]) if d.get("min_stack_size") is not None else None,
            min_waystone_tier=int(d["min_waystone_tier"]) if d.get("min_waystone_tier") is not None else None,
            min_waystone_drop_pct=float(d["min_waystone_drop_pct"]) if d.get("min_waystone_drop_pct") is not None else None,
            min_item_rarity_pct=float(d["min_item_rarity_pct"]) if d.get("min_item_rarity_pct") is not None else None,
            min_pack_size_pct=float(d["min_pack_size_pct"]) if d.get("min_pack_size_pct") is not None else None,
            forbid_corrupted=bool(d.get("forbid_corrupted", False)),
            require_corrupted=bool(d.get("require_corrupted", False)),
            min_open_prefixes=int(d["min_open_prefixes"]) if d.get("min_open_prefixes") is not None else None,
            min_open_suffixes=int(d["min_open_suffixes"]) if d.get("min_open_suffixes") is not None else None,
            all_mods=tuple(ModCondition.from_dict(x) for x in d.get("all_mods", ())),
            any_mods=tuple(ModCondition.from_dict(x) for x in d.get("any_mods", ())),
            any_mods_min_count=int(d.get("any_mods_min_count", 1)),
            forbid_mods=tuple(ModCondition.from_dict(x) for x in d.get("forbid_mods", ())),
        )


def load_rules_from_json(path: str | Path) -> list[ItemRule]:
    """從外部 JSON 規則檔載入並依 priority 由高到低排序。"""
    p = Path(path)
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    raw_rules = data.get("rules", data) if isinstance(data, dict) else data
    rules = [ItemRule.from_dict(r) for r in raw_rules if isinstance(r, dict)]
    rules.sort(key=lambda r: r.priority, reverse=True)
    return rules


def evaluate_item_rules(
    item: ParsedItem, rules: list[ItemRule]
) -> Optional[ItemRule]:
    """依優先權由高至低找出第一條命中的規則；無命中回傳 None。"""
    for rule in sorted(rules, key=lambda r: r.priority, reverse=True):
        if rule.matches(item):
            return rule
    return None
