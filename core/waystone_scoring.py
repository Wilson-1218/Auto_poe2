"""
core/waystone_scoring.py
POE2 換界石可自訂評分引擎、多配置管理與 WayStones 資料夾 1～6 頁自動分區路由器。

特性：
  - 支援多套命名評分配置（例如「均衡刷圖」、「打寶稀有度特化」、「怪群經驗特化」），新季改 Meta 可於彈窗隨時調整權重。
  - 支援官方詞綴庫 `#` 佔位符進行危險詞判定與額外詞綴加減分。
  - 自動計算總分、細項拆解（breakdown）並依優先序路由至 WayStones 資料夾子頁 1～6。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from core.item_parser import ModCondition, ParsedItem

# 高級定向換界石製作所使用的 4 種混沌預兆（key, 官方繁中名, 官方英文名）
WAYSTONE_CHAOS_OMENS: tuple[tuple[str, str, str], ...] = (
    ("chaotic_quantity", "混沌數量之兆", "Omen of Chaotic Quantity"),
    ("chaotic_rarity", "混沌稀有度之兆", "Omen of Chaotic Rarity"),
    ("chaotic_monsters", "混沌怪物之兆", "Omen of Chaotic Monsters"),
    ("chaotic_effectiveness", "混沌效用之兆", "Omen of Chaotic Effectiveness"),
)

DEFAULT_SCORING_DANGER_MODS: tuple[str, ...] = (
    "點燃地面",
    "玩家有#%更少冷卻時間恢復率",
    "減少#%玩家獲得的藥劑充能",
    "無法回復",
    "元素要害",
    "時間鎖鏈",
)

_RE_RARE_MONSTERS = re.compile(
    r"(?:稀有怪物數量增加\s*(\d+(?:\.\d+)?)%|增加\s*(\d+(?:\.\d+)?)%\s*稀有怪物|"
    r"(\d+(?:\.\d+)?)%\s*increased\s+(?:number\s+of\s+)?Rare\s+Monsters)",
    re.IGNORECASE,
)
_RE_MAGIC_MONSTERS = re.compile(
    r"(?:魔法怪物(?:群|數量)?增加\s*(\d+(?:\.\d+)?)%|增加\s*(\d+(?:\.\d+)?)%\s*魔法怪物|"
    r"(\d+(?:\.\d+)?)%\s*increased\s+(?:number\s+of\s+)?Magic\s+(?:Monsters|Packs))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ScoreModRule:
    """額外詞綴加減分規則（支援手動關鍵字或官方 '#' 詞綴模板）。"""

    pattern: str
    points: float = 0.0
    min_value: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pattern": self.pattern,
            "points": float(self.points),
            "min_value": float(self.min_value) if self.min_value is not None else None,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ScoreModRule:
        mv = d.get("min_value")
        return cls(
            pattern=str(d.get("pattern", "")).strip(),
            points=float(d.get("points", 0.0)),
            min_value=float(mv) if mv is not None else None,
        )


@dataclass(frozen=True)
class FolderBucketRule:
    """WayStones 資料夾單一子頁（1～6）分區規則。"""

    subtab: int                        # 1..6
    label: str
    enabled: bool = True
    rule_type: str = "score"           # "score" | "danger" | "t16"
    min_score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "subtab": int(self.subtab),
            "label": self.label,
            "enabled": bool(self.enabled),
            "rule_type": self.rule_type,
            "min_score": float(self.min_score),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> FolderBucketRule:
        rt = str(d.get("rule_type", "score"))
        if rt not in ("score", "danger", "t16"):
            rt = "score"
        return cls(
            subtab=max(1, min(6, int(d.get("subtab", 1)))),
            label=str(d.get("label", f"分頁 {d.get('subtab', 1)}")),
            enabled=bool(d.get("enabled", True)),
            rule_type=rt,
            min_score=float(d.get("min_score", 0.0)),
        )


@dataclass
class WaystoneScoringProfile:
    """一套完整的換界石評分權重、危險詞與 WayStones 資料夾分區配置。"""

    name: str = "預設均衡刷圖"
    w_rarity: float = 1.0              # 物品稀有度 %
    w_pack_size: float = 1.5           # 怪群大小 %
    w_drop: float = 0.2                # 換界石掉落機率 %
    w_monster_eff: float = 0.5         # 怪物效能 %
    w_rare_monsters: float = 1.2       # 稀有怪物數量 %
    w_magic_monsters: float = 0.6      # 魔法怪物群 %
    w_revives: float = 0.0             # 可用復活數
    w_mod_count: float = 0.0           # 總詞綴條數
    bonus_t16: float = 50.0            # 瓦出 T16 額外加分
    danger_mods: tuple[str, ...] = DEFAULT_SCORING_DANGER_MODS
    mod_rules: tuple[ScoreModRule, ...] = ()
    buckets: tuple[FolderBucketRule, ...] = field(default_factory=lambda: _default_buckets())

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "w_rarity": float(self.w_rarity),
            "w_pack_size": float(self.w_pack_size),
            "w_drop": float(self.w_drop),
            "w_monster_eff": float(self.w_monster_eff),
            "w_rare_monsters": float(self.w_rare_monsters),
            "w_magic_monsters": float(self.w_magic_monsters),
            "w_revives": float(self.w_revives),
            "w_mod_count": float(self.w_mod_count),
            "bonus_t16": float(self.bonus_t16),
            "danger_mods": list(self.danger_mods),
            "mod_rules": [r.to_dict() for r in self.mod_rules if r.pattern],
            "buckets": [b.to_dict() for b in self.buckets],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> WaystoneScoringProfile:
        raw_buckets = [FolderBucketRule.from_dict(x) for x in (d.get("buckets") or []) if isinstance(x, dict)]
        by_tab = {b.subtab: b for b in raw_buckets}
        defaults = {b.subtab: b for b in _default_buckets()}
        merged_buckets = tuple(by_tab.get(i, defaults[i]) for i in range(1, 7))
        raw_rules = tuple(
            ScoreModRule.from_dict(x)
            for x in (d.get("mod_rules") or [])
            if isinstance(x, dict) and str(x.get("pattern", "")).strip()
        )
        raw_dangers = tuple(
            str(x).strip()
            for x in (d.get("danger_mods") if "danger_mods" in d else DEFAULT_SCORING_DANGER_MODS)
            if str(x).strip()
        )
        return cls(
            name=str(d.get("name", "自訂配置")).strip() or "自訂配置",
            w_rarity=float(d.get("w_rarity", 1.0)),
            w_pack_size=float(d.get("w_pack_size", 1.5)),
            w_drop=float(d.get("w_drop", 0.2)),
            w_monster_eff=float(d.get("w_monster_eff", 0.5)),
            w_rare_monsters=float(d.get("w_rare_monsters", 1.2)),
            w_magic_monsters=float(d.get("w_magic_monsters", 0.6)),
            w_revives=float(d.get("w_revives", 0.0)),
            w_mod_count=float(d.get("w_mod_count", 0.0)),
            bonus_t16=float(d.get("bonus_t16", 50.0)),
            danger_mods=raw_dangers,
            mod_rules=raw_rules,
            buckets=merged_buckets,
        )


def _default_buckets() -> tuple[FolderBucketRule, ...]:
    return (
        FolderBucketRule(1, "💎 S 級神圖", True, "score", 160.0),
        FolderBucketRule(2, "🔥 A 級高分圖", True, "score", 100.0),
        FolderBucketRule(3, "✓ B 級日常圖", True, "score", 50.0),
        FolderBucketRule(4, "📦 C 級低分圖", True, "score", -999.0),
        FolderBucketRule(5, "🟣 T16 升階專區", False, "t16", 0.0),
        FolderBucketRule(6, "☣ 危險詞回收", True, "danger", 0.0),
    )


def default_waystone_scoring_profiles() -> list[WaystoneScoringProfile]:
    """內建 3 套可直接套用或微調的預設換界石評分配置。"""
    return [
        WaystoneScoringProfile(name="預設均衡刷圖"),
        WaystoneScoringProfile(
            name="打寶稀有度特化",
            w_rarity=2.0,
            w_pack_size=1.0,
            w_drop=0.1,
            w_monster_eff=0.4,
            w_rare_monsters=1.8,
            w_magic_monsters=0.3,
            bonus_t16=40.0,
            buckets=(
                FolderBucketRule(1, "💎 頂級打寶圖", True, "score", 240.0),
                FolderBucketRule(2, "🔥 優良打寶圖", True, "score", 150.0),
                FolderBucketRule(3, "✓ 一般刷圖", True, "score", 70.0),
                FolderBucketRule(4, "📦 低分備用", True, "score", -999.0),
                FolderBucketRule(5, "🟣 T16 專區", False, "t16", 0.0),
                FolderBucketRule(6, "☣ 危險詞回收", True, "danger", 0.0),
            ),
        ),
        WaystoneScoringProfile(
            name="怪群經驗衝等特化",
            w_rarity=0.4,
            w_pack_size=2.5,
            w_drop=0.3,
            w_monster_eff=0.8,
            w_rare_monsters=1.5,
            w_magic_monsters=1.5,
            bonus_t16=80.0,
            buckets=(
                FolderBucketRule(1, "🟣 T16 衝等專區", True, "t16", 0.0),
                FolderBucketRule(2, "🔥 高怪群衝等", True, "score", 140.0),
                FolderBucketRule(3, "✓ 中怪群日常", True, "score", 80.0),
                FolderBucketRule(4, "📦 低分圖", True, "score", -999.0),
                FolderBucketRule(5, "預留分頁", False, "score", 0.0),
                FolderBucketRule(6, "☣ 危險詞回收", True, "danger", 0.0),
            ),
        ),
    ]


@dataclass(frozen=True)
class WaystoneScoreResult:
    """單顆換界石的完整評分結果與目標資料夾子頁路由。"""

    total_score: float
    target_subtab: Optional[int]        # 1..6（None 表示不搬運）
    bucket_label: str
    is_danger: bool
    matched_danger_mod: str
    breakdown: tuple[tuple[str, float], ...]


def extract_waystone_metrics(item: ParsedItem) -> dict[str, float]:
    """從 ParsedItem 擷取全部可用於換界石評分的數值維度。"""
    rare_pct = 0.0
    magic_pct = 0.0
    for m in item.mods:
        mr = _RE_RARE_MONSTERS.search(m.text)
        if mr:
            val = next((g for g in mr.groups() if g is not None), None)
            if val is not None:
                rare_pct += float(val)
        mm = _RE_MAGIC_MONSTERS.search(m.text)
        if mm:
            val = next((g for g in mm.groups() if g is not None), None)
            if val is not None:
                magic_pct += float(val)

    return {
        "rarity": float(item.item_rarity_pct),
        "pack_size": float(item.pack_size_pct),
        "drop": float(item.waystone_drop_pct),
        "monster_eff": float(item.monster_effectiveness_pct),
        "rare_monsters": rare_pct,
        "magic_monsters": magic_pct,
        "revives": float(item.revives_available or 0),
        "mod_count": float(len(item.mods)),
        "tier": float(item.waystone_tier or 0),
    }


def score_and_route_waystone(
    item: ParsedItem,
    profile: WaystoneScoringProfile,
) -> WaystoneScoreResult:
    """依評分配置計算總分、拆解細項並決定應歸入 WayStones 資料夾哪一子頁（1～6）。"""
    metrics = extract_waystone_metrics(item)
    breakdown: list[tuple[str, float]] = []
    total = 0.0

    weight_rows: tuple[tuple[str, str, float, str], ...] = (
        ("rarity", "物品稀有度", profile.w_rarity, "%"),
        ("pack_size", "怪群大小", profile.w_pack_size, "%"),
        ("drop", "換界石掉落", profile.w_drop, "%"),
        ("monster_eff", "怪物效能", profile.w_monster_eff, "%"),
        ("rare_monsters", "稀有怪物", profile.w_rare_monsters, "%"),
        ("magic_monsters", "魔法怪物", profile.w_magic_monsters, "%"),
        ("revives", "可用復活", profile.w_revives, ""),
        ("mod_count", "詞綴數", profile.w_mod_count, "詞"),
    )
    for key, label, weight, unit in weight_rows:
        val = metrics[key]
        if weight != 0.0 and val != 0.0:
            pts = val * weight
            total += pts
            breakdown.append((f"{label} {val:g}{unit} ×{weight:g}", pts))

    if int(metrics["tier"]) >= 16 and profile.bonus_t16 != 0.0:
        total += profile.bonus_t16
        breakdown.append(("升階 T16 加成", profile.bonus_t16))

    # 額外詞綴加減分規則
    for rule in profile.mod_rules:
        if not rule.pattern or rule.points == 0.0:
            continue
        cond = ModCondition(pattern=rule.pattern, min_value=rule.min_value)
        if any(cond.matches(m) for m in item.mods):
            total += rule.points
            sign = "+" if rule.points > 0 else ""
            breakdown.append((f"詞綴 [{rule.pattern}] {sign}{rule.points:g}", rule.points))

    total = round(total, 1)

    # 1. 檢查危險詞黑名單（支援 '#' 官方模板）
    matched_danger = ""
    for bad in profile.danger_mods:
        tok = bad.strip()
        if not tok:
            continue
        cond = ModCondition(pattern=tok)
        if any(cond.matches(m) for m in item.mods):
            matched_danger = tok
            break
    is_danger = bool(matched_danger)

    enabled_buckets = [b for b in profile.buckets if b.enabled]

    # 2. 路由優先序：危險詞專區 → T16 專區（若啟用）→ 分數由高到低區間
    if is_danger:
        danger_bk = next((b for b in enabled_buckets if b.rule_type == "danger"), None)
        if danger_bk is not None:
            return WaystoneScoreResult(
                total_score=total,
                target_subtab=danger_bk.subtab,
                bucket_label=danger_bk.label,
                is_danger=True,
                matched_danger_mod=matched_danger,
                breakdown=tuple(breakdown),
            )
        return WaystoneScoreResult(
            total_score=total,
            target_subtab=None,
            bucket_label="☣ 危險詞（未設回收頁）",
            is_danger=True,
            matched_danger_mod=matched_danger,
            breakdown=tuple(breakdown),
        )

    if int(metrics["tier"]) >= 16:
        t16_bk = next((b for b in enabled_buckets if b.rule_type == "t16"), None)
        if t16_bk is not None:
            return WaystoneScoreResult(
                total_score=total,
                target_subtab=t16_bk.subtab,
                bucket_label=t16_bk.label,
                is_danger=False,
                matched_danger_mod="",
                breakdown=tuple(breakdown),
            )

    score_buckets = sorted(
        (b for b in enabled_buckets if b.rule_type == "score"),
        key=lambda b: (b.min_score, -b.subtab),
        reverse=True,
    )
    for bk in score_buckets:
        if total >= bk.min_score:
            return WaystoneScoreResult(
                total_score=total,
                target_subtab=bk.subtab,
                bucket_label=bk.label,
                is_danger=False,
                matched_danger_mod="",
                breakdown=tuple(breakdown),
            )

    return WaystoneScoreResult(
        total_score=total,
        target_subtab=None,
        bucket_label="未命中任何分區",
        is_danger=False,
        matched_danger_mod="",
        breakdown=tuple(breakdown),
    )


def match_waystone_omen_key(item: ParsedItem) -> Optional[str]:
    """判斷 ParsedItem 是否為 4 種混沌換界石預兆之一，命中回傳 key。"""
    hay = f"{item.name} {item.base_type}".lower()
    for key, zh, en in WAYSTONE_CHAOS_OMENS:
        if zh.lower() in hay or en.lower() in hay:
            return key
    return None
