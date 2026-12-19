"""
core/item_appraiser.py
POE2 本地部位＋詞綴協同評分引擎（方案 2：支援外部 JSON 權重熱更新、自訂當季熱門詞加分與毫秒級離線初篩）。

權重設定檔位置：config/item_appraisal_rules.json（首次載入自動建立預設檔；玩家或 AI Agent 修改後可一鍵熱重載並重算全倉評分）。
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from core.item_parser import ParsedItem
from core.paths import app_base_dir

logger = logging.getLogger(__name__)

APPRAISAL_RULES_PATH = Path(app_base_dir()) / "config" / "item_appraisal_rules.json"

CHANCE_ORB_BASES: frozenset[str] = frozenset(
    {
        "重革腰帶",
        "珠光項鍊",
        "藍寶石戒指",
        "金光戒指",
        "帝金護身符",
        "heavy belt",
        "stellar amulet",
        "sapphire ring",
        "gold ring",
        "gold amulet",
    }
)

DEFAULT_WEIGHTS: dict[str, int] = {
    "skill_lvl_4": 48,
    "skill_lvl_3_core": 44,
    "skill_lvl_3_other": 36,
    "skill_lvl_2_core": 36,
    "skill_lvl_2_other": 26,
    "skill_lvl_1_core": 18,
    "skill_lvl_1_other": 12,
    "move_speed_35": 46,
    "move_speed_30": 38,
    "move_speed_25": 24,
    "move_speed_20": 14,
    "boot_no_ms_penalty": 14,
    "spirit_high": 30,
    "spirit_mid": 22,
    "spirit_low": 14,
    "rarity_high": 26,
    "rarity_mid": 18,
    "rarity_low": 10,
    "life_high": 24,
    "life_mid": 16,
    "life_low": 9,
    "defense_pct_high": 24,
    "defense_pct_mid": 16,
    "defense_flat_high": 18,
    "mana_high": 18,
    "crit_high": 22,
    "crit_mid": 14,
    "speed_high": 22,
    "speed_mid": 14,
    "phys_pct_high": 34,
    "phys_pct_mid": 24,
    "flat_dmg_high": 22,
    "flat_dmg_mid": 14,
    "inc_dmg_high": 22,
    "inc_dmg_mid": 14,
    "res_105": 34,
    "res_75": 24,
    "res_50": 15,
    "res_30": 8,
    "attr_60": 20,
    "attr_35": 11,
    "synergy_4": 16,
    "synergy_3": 10,
    "ilvl_high_bonus": 10,
    "ilvl_mid_bonus": 5,
    "magic_high_craft_bonus": 10,
    "jewel_4_synergy": 18,
    "jewel_3_synergy": 10,
}

_RE_NUM = re.compile(r"(\d+(?:\.\d+)?)")
_RE_RANGE_DMG = re.compile(r"(\d+)\s*(?:至|到|to|-)\s*(\d+)")
_RE_MOD_META_HEADER = re.compile(r"^\{.*\}$")

_BOOT_CLASSES = {"鞋子", "boots"}
_AMULET_CLASSES = {"項鍊", "amulets"}
_RING_CLASSES = {"戒指", "rings"}
_BELT_CLASSES = {"腰帶", "belts"}
_JEWEL_CLASSES = {"珠寶", "jewels"}
_ARMOUR_CLASSES = {
    "胸甲",
    "頭部",
    "手套",
    "鞋子",
    "盾",
    "塔盾",
    "輕盾",
    "法器",
    "箭袋",
    "body armours",
    "helmets",
    "gloves",
    "boots",
    "shields",
    "bucklers",
    "foci",
    "quivers",
}
_WEAPON_CLASSES = {
    "弓",
    "十字弓",
    "法杖",
    "權杖",
    "長杖",
    "細杖",
    "長矛",
    "單手劍",
    "雙手劍",
    "單手斧",
    "雙手斧",
    "單手錘",
    "雙手錘",
    "單手鎚",
    "雙手鎚",
    "匕首",
    "爪",
    "魔符",
    "bows",
    "crossbows",
    "wands",
    "sceptres",
    "staves",
    "quarterstaves",
    "spears",
    "maces",
    "one hand maces",
    "two hand maces",
    "swords",
    "axes",
    "daggers",
    "claws",
}
_CURRENCY_CLASSES = {"通貨", "預兆", "換界石", "currency", "omen", "waystones"}


@dataclass(frozen=True)
class CustomModBonus:
    """可由玩家或 AI Agent 隨時新增的當季熱門詞綴加減分條目（免改 Python 程式碼）。"""

    keyword: str
    points: int
    item_classes: tuple[str, ...] = ()  # 留空代表適用全部裝備部位
    min_value: float = 0.0
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "keyword": self.keyword,
            "points": int(self.points),
            "item_classes": list(self.item_classes),
            "min_value": float(self.min_value),
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Optional[CustomModBonus]:
        kw = str(raw.get("keyword", "") or "").strip()
        if not kw:
            return None
        return cls(
            keyword=kw,
            points=int(raw.get("points", 0) or 0),
            item_classes=tuple(
                str(c).strip() for c in (raw.get("item_classes") or []) if str(c).strip()
            ),
            min_value=float(raw.get("min_value", 0.0) or 0.0),
            note=str(raw.get("note", "") or ""),
        )


@dataclass(frozen=True)
class AppraisalConfig:
    """評分與分級權重設定（支援外部 JSON 熱載入，供玩家或 Agent 定期依查價 LOG 校準）。"""

    version: int = 1
    league_note: str = "POE2 預設終局評分權重（可自由修改後於倉存頁點「熱重載評分」）"
    grade_s_min: int = 70
    grade_a_min: int = 48
    grade_b_min: int = 28
    white_craft_min_ilvl: int = 81
    high_craft_min_ilvl: int = 82
    chance_bases: frozenset[str] = CHANCE_ORB_BASES
    weights: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    custom_mod_bonuses: tuple[CustomModBonus, ...] = ()

    def w(self, key: str) -> int:
        return int(self.weights.get(key, DEFAULT_WEIGHTS.get(key, 0)))

    def to_dict(self) -> dict[str, Any]:
        merged_w = dict(DEFAULT_WEIGHTS)
        merged_w.update(self.weights)
        return {
            "version": int(self.version),
            "league_note": self.league_note,
            "grade_s_min": int(self.grade_s_min),
            "grade_a_min": int(self.grade_a_min),
            "grade_b_min": int(self.grade_b_min),
            "white_craft_min_ilvl": int(self.white_craft_min_ilvl),
            "high_craft_min_ilvl": int(self.high_craft_min_ilvl),
            "chance_bases": sorted(self.chance_bases),
            "weights": merged_w,
            "custom_mod_bonuses": [b.to_dict() for b in self.custom_mod_bonuses],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AppraisalConfig:
        if not isinstance(raw, dict):
            return cls()
        merged_w = dict(DEFAULT_WEIGHTS)
        if isinstance(raw.get("weights"), dict):
            for k, v in raw["weights"].items():
                try:
                    merged_w[str(k)] = int(v)
                except (TypeError, ValueError):
                    continue
        raw_bases = raw.get("chance_bases")
        bases = (
            frozenset(str(x).strip() for x in raw_bases if str(x).strip())
            if isinstance(raw_bases, list) and raw_bases
            else CHANCE_ORB_BASES
        )
        bonuses: list[CustomModBonus] = []
        for item in raw.get("custom_mod_bonuses") or []:
            if isinstance(item, dict):
                b = CustomModBonus.from_dict(item)
                if b is not None:
                    bonuses.append(b)
        return cls(
            version=int(raw.get("version", 1) or 1),
            league_note=str(
                raw.get(
                    "league_note",
                    "POE2 預設終局評分權重（可自由修改後於倉存頁點「熱重載評分」）",
                )
                or ""
            ),
            grade_s_min=int(raw.get("grade_s_min", 70) or 70),
            grade_a_min=int(raw.get("grade_a_min", 48) or 48),
            grade_b_min=int(raw.get("grade_b_min", 28) or 28),
            white_craft_min_ilvl=int(raw.get("white_craft_min_ilvl", 81) or 81),
            high_craft_min_ilvl=int(raw.get("high_craft_min_ilvl", 82) or 82),
            chance_bases=bases,
            weights=merged_w,
            custom_mod_bonuses=tuple(bonuses),
        )


_ACTIVE_CONFIG: Optional[AppraisalConfig] = None


def appraisal_rules_path(custom_path: Optional[Path] = None) -> Path:
    return Path(custom_path) if custom_path is not None else APPRAISAL_RULES_PATH


def save_appraisal_config(
    config: AppraisalConfig, path: Optional[Path] = None
) -> Path:
    """原子寫入評分權重設定檔至 config/item_appraisal_rules.json。"""
    dst = appraisal_rules_path(path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".tmp",
            dir=str(dst.parent),
            delete=False,
        ) as tf:
            tmp_path = tf.name
            json.dump(config.to_dict(), tf, indent=2, ensure_ascii=False)
        os.replace(tmp_path, dst)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return dst


def load_appraisal_config(
    path: Optional[Path] = None, *, ensure_file: bool = False
) -> AppraisalConfig:
    """讀取外部評分權重 JSON；若檔案不存在且 ensure_file=True 則自動建立預設檔方便修改。"""
    src = appraisal_rules_path(path)
    if src.is_file():
        try:
            raw = json.loads(src.read_text(encoding="utf-8"))
            return AppraisalConfig.from_dict(raw)
        except Exception as exc:
            logger.warning("[ItemAppraiser] 載入權重檔 %s 失敗，改用預設：%s", src, exc)
            return AppraisalConfig()
    cfg = AppraisalConfig()
    if ensure_file:
        try:
            save_appraisal_config(cfg, src)
        except Exception as exc:
            logger.debug("[ItemAppraiser] 建立預設權重檔略過：%s", exc)
    return cfg


def get_active_appraisal_config() -> AppraisalConfig:
    """取得目前生效中的全域評分權重設定（首次自動從 config/item_appraisal_rules.json 載入）。"""
    global _ACTIVE_CONFIG
    if _ACTIVE_CONFIG is None:
        _ACTIVE_CONFIG = load_appraisal_config(ensure_file=False)
    return _ACTIVE_CONFIG


def reload_active_appraisal_config(
    path: Optional[Path] = None, *, ensure_file: bool = True
) -> AppraisalConfig:
    """熱重載 config/item_appraisal_rules.json 並立即套用於後續所有評分。"""
    global _ACTIVE_CONFIG
    _ACTIVE_CONFIG = load_appraisal_config(path, ensure_file=ensure_file)
    return _ACTIVE_CONFIG


@dataclass
class ItemAppraisal:
    """單件物品的本地綜合評分與去留處置建議。"""

    score: int
    grade: str  # "S" | "A" | "B" | "C"
    action: str  # "高潛力待查價" | "機會石底材" | "高階做裝胚" | "留售／自用" | "3合1重鑄" | "拆品質／工匠" | "拆富豪／賣店"
    needs_trade_check: bool
    reasons: list[str] = field(default_factory=list)
    key_mod_lines: list[str] = field(default_factory=list)

    @property
    def badge(self) -> str:
        return f"{self.grade}({self.score}) {self.action}"


def _first_num(text: str) -> float:
    m = _RE_NUM.search(text)
    if not m:
        return 0.0
    try:
        return float(m.group(1))
    except ValueError:
        return 0.0


def _avg_range_num(text: str) -> float:
    m = _RE_RANGE_DMG.search(text)
    if m:
        return (float(m.group(1)) + float(m.group(2))) * 0.5
    return _first_num(text)


def _clean_mod_lines(mods: Iterable[str]) -> list[str]:
    out: list[str] = []
    for raw in mods:
        s = (raw or "").strip()
        if not s or _RE_MOD_META_HEADER.match(s):
            continue
        s_clean = re.sub(
            r"\s*\((?:implicit|rune|enchant|crafted|fractured)\)\s*$", "", s, flags=re.I
        ).strip()
        if s_clean:
            out.append(s_clean)
    return out


def _apply_custom_mod_bonuses(
    mod_lines: list[str],
    item_class: str,
    cfg: AppraisalConfig,
) -> tuple[int, list[str], list[tuple[int, str]]]:
    """套用外部 JSON 自訂詞綴加減分（供當季熱門詞或 Agent 動態校準）。"""
    if not cfg.custom_mod_bonuses:
        return 0, [], []
    cls_l = (item_class or "").strip().lower()
    delta = 0
    rsns: list[str] = []
    hits: list[tuple[int, str]] = []
    for bonus in cfg.custom_mod_bonuses:
        if bonus.item_classes and not any(c.lower() == cls_l for c in bonus.item_classes):
            continue
        kw_l = bonus.keyword.lower()
        for line in mod_lines:
            if kw_l in line.lower():
                if bonus.min_value > 0 and _first_num(line) < bonus.min_value:
                    continue
                delta += bonus.points
                sign = "+" if bonus.points >= 0 else ""
                tag = bonus.note or bonus.keyword
                rsns.append(f"自訂:{tag}({sign}{bonus.points})")
                if bonus.points > 0:
                    hits.append((bonus.points, line))
                break
    return delta, rsns, hits


def _score_to_grade(score: float, cfg: AppraisalConfig) -> str:
    if score >= cfg.grade_s_min:
        return "S"
    if score >= cfg.grade_a_min:
        return "A"
    if score >= cfg.grade_b_min:
        return "B"
    return "C"


def _score_jewel(
    mods: list[str],
    *,
    rarity: str,
    item_class: str,
    item_level: int,
    price_ex: float,
    cfg: AppraisalConfig,
) -> ItemAppraisal:
    """珠寶專用評分（三有效詞法則：同時命中 ≥3 條強效輸出／防禦詞才有高價）。"""
    matched_lines: list[tuple[int, str, str]] = []

    patterns: list[tuple[str, int, tuple[str, ...]]] = [
        ("暴擊傷害", 24, ("暴擊傷害", "critical damage", "critical strike multiplier")),
        ("暴擊率", 20, ("暴擊率", "critical hit chance", "critical strike chance")),
        ("攻速／施速", 22, ("攻擊速度", "施放速度", "attack speed", "cast speed")),
        ("最大護盾／生命", 22, ("最大能量護盾", "最大生命", "maximum energy shield", "maximum life")),
        ("精魂／保留", 24, ("精魂", "spirit", "保留")),
        (
            "抗性上限",
            26,
            (
                "最大火焰抗性",
                "最大冰冷抗性",
                "最大閃電抗性",
                "maximum fire",
                "maximum cold",
                "maximum lightning",
            ),
        ),
        (
            "元素穿透／異常",
            18,
            ("穿透", "異常狀態", "易燃幅度", "感電幅度", "冰凍累積", "penetrates", "ailment", "magnitude"),
        ),
        (
            "核心增傷",
            17,
            (
                "法術傷害",
                "投射物傷害",
                "元素傷害",
                "物理傷害",
                "召喚物造成的傷害",
                "攻擊傷害",
                "近戰傷害",
                "弓傷害",
                "火焰傷害",
                "冰冷傷害",
                "閃電傷害",
                "混沌傷害",
                "spell damage",
                "projectile damage",
                "minion",
                "elemental damage",
            ),
        ),
        ("範圍／技能速度", 16, ("效果區域", "技能速度", "area of effect", "skill speed")),
        ("抗性／格擋", 13, ("抗性", "格擋", "resistance", "block")),
        ("能力值／魔力", 10, ("魔力回復", "最大魔力", "力量", "敏捷", "智慧", "mana")),
    ]

    for line in mods:
        ll = line.lower()
        for cat, pts, kws in patterns:
            if any(k in ll for k in kws):
                matched_lines.append((pts, cat, line))
                break

    matched_lines.sort(key=lambda x: x[0], reverse=True)
    n_good = len(matched_lines)
    score = sum(p for p, _, _ in matched_lines[:4])
    reasons = [f"{cat}(+{pts})" for pts, cat, _ in matched_lines[:4]]

    if n_good >= 4:
        b = cfg.w("jewel_4_synergy")
        score += b
        reasons.append(f"4有效詞協同(+{b})")
    elif n_good == 3:
        b = cfg.w("jewel_3_synergy")
        score += b
        reasons.append(f"3有效詞(+{b})")
    elif rarity == "magic" and n_good == 2:
        score += 6
        reasons.append("雙有效詞藍珠寶(+6)")
    elif n_good <= 1:
        score = min(score, 22)

    c_delta, c_rsns, c_hits = _apply_custom_mod_bonuses(mods, item_class, cfg)
    score = max(0, score + c_delta)
    reasons.extend(c_rsns)

    if price_ex >= 50.0:
        score = max(score, 85)
        reasons.insert(0, f"市價≈{price_ex:.0f}Ex")
    elif price_ex >= 15.0:
        score = max(score, 62)
        reasons.insert(0, f"市價≈{price_ex:.0f}Ex")

    grade = _score_to_grade(score, cfg)
    if grade in ("S", "A"):
        action = "高潛力待查價"
        needs_trade = True
    elif grade == "B":
        action = "留售／自用"
        needs_trade = False
    else:
        action = "3合1重鑄"
        needs_trade = False

    key_lines = [ln for _, _, ln in matched_lines[:3]]
    for _, ln in c_hits:
        if ln not in key_lines:
            key_lines.insert(0, ln)
    return ItemAppraisal(
        score=int(round(score)),
        grade=grade,
        action=action,
        needs_trade_check=needs_trade,
        reasons=reasons[:6],
        key_mod_lines=key_lines[:3],
    )


def appraise_item_fields(
    *,
    item_class: str,
    rarity: str,
    base_type: str,
    display_title: str = "",
    item_level: int = 0,
    quality: int = 0,
    sockets: int = 0,
    corrupted: bool = False,
    mods: Iterable[str] = (),
    price_ex: float = 0.0,
    config: Optional[AppraisalConfig] = None,
) -> ItemAppraisal:
    """對任意物品欄位進行本地部位＋詞綴協同評分（CatalogEntry 與 ParsedItem 共用）。"""
    cfg = config or get_active_appraisal_config()
    cls_l = (item_class or "").strip().lower()
    rar_l = (rarity or "unknown").strip().lower()
    base_clean = (base_type or display_title or "").strip()
    base_l = base_clean.lower()
    mod_lines = _clean_mod_lines(mods)

    # 0. 通貨／預兆／換界石
    if cls_l in _CURRENCY_CLASSES or rar_l == "currency":
        sc = 85 if price_ex >= 30 else (60 if price_ex >= 5 else 40)
        gr = _score_to_grade(sc, cfg)
        rsn = [f"通貨／預兆 ≈{price_ex:.1f}Ex"] if price_ex >= 0.5 else ["通貨／功能道具"]
        return ItemAppraisal(
            score=sc,
            grade=gr,
            action="留售／自用",
            needs_trade_check=False,
            reasons=rsn,
        )

    # 1. 傳奇裝備
    if rar_l == "unique":
        if price_ex >= 50.0:
            return ItemAppraisal(
                score=92,
                grade="S",
                action="高潛力待查價",
                needs_trade_check=True,
                reasons=[f"高價傳奇 ≈{price_ex:.0f}Ex"],
            )
        if price_ex >= 12.0:
            return ItemAppraisal(
                score=66,
                grade="A",
                action="高潛力待查價",
                needs_trade_check=True,
                reasons=[f"傳奇市價 ≈{price_ex:.1f}Ex"],
            )
        if price_ex >= 2.0:
            return ItemAppraisal(
                score=38,
                grade="B",
                action="留售／自用",
                needs_trade_check=False,
                reasons=[f"一般傳奇 ≈{price_ex:.1f}Ex"],
            )
        if price_ex <= 0.0:
            return ItemAppraisal(
                score=52,
                grade="A",
                action="高潛力待查價",
                needs_trade_check=True,
                reasons=["未收錄市價傳奇（建議查價）"],
            )
        return ItemAppraisal(
            score=18,
            grade="C",
            action="拆富豪／賣店",
            needs_trade_check=False,
            reasons=[f"低價傳奇 ≈{price_ex:.1f}Ex（可拆機率碎片）"],
        )

    # 2. 白底普通裝備（機會石底材 vs ilvl 81/82 做裝胚）
    if rar_l == "normal":
        is_chance = any(b.lower() == base_l or b == base_clean for b in cfg.chance_bases)
        reasons: list[str] = []
        if is_chance:
            sc = 74 if item_level >= cfg.white_craft_min_ilvl else 58
            reasons.append(f"機會石熱門底材:{base_clean}")
            if item_level >= cfg.white_craft_min_ilvl:
                reasons.append(f"兼高物等 ilvl{item_level}")
            return ItemAppraisal(
                score=sc,
                grade=_score_to_grade(sc, cfg),
                action="機會石底材",
                needs_trade_check=False,
                reasons=reasons,
            )
        if item_level >= cfg.high_craft_min_ilvl:
            return ItemAppraisal(
                score=52,
                grade="A",
                action="高階做裝胚",
                needs_trade_check=False,
                reasons=[f"ilvl{item_level} 頂階白胚"],
            )
        if item_level >= cfg.white_craft_min_ilvl:
            return ItemAppraisal(
                score=36,
                grade="B",
                action="高階做裝胚",
                needs_trade_check=False,
                reasons=[f"ilvl{item_level} 白胚"],
            )
        act = "拆品質／工匠" if (quality >= 10 or sockets >= 1) else "拆富豪／賣店"
        return ItemAppraisal(
            score=12,
            grade="C",
            action=act,
            needs_trade_check=False,
            reasons=[f"非熱門低等白裝(ilvl{item_level})"],
        )

    # 3. 珠寶專用評分
    if cls_l in _JEWEL_CLASSES:
        return _score_jewel(
            mod_lines,
            rarity=rar_l,
            item_class=item_class,
            item_level=item_level,
            price_ex=price_ex,
            cfg=cfg,
        )

    # 4. 藍／黃裝備：依部位＋詞綴數值＋協同計算總分
    score = 0.0
    reasons = []
    scored_mods: list[tuple[int, str]] = []
    hit_categories: set[str] = set()

    is_boot = cls_l in _BOOT_CLASSES
    is_amulet = cls_l in _AMULET_CLASSES
    is_ring = cls_l in _RING_CLASSES
    is_belt = cls_l in _BELT_CLASSES
    is_weapon = cls_l in _WEAPON_CLASSES
    is_armour = cls_l in _ARMOUR_CLASSES

    total_eff_res = 0.0
    res_lines: list[str] = []
    total_attr = 0.0
    best_ms = 0.0

    for line in mod_lines:
        ll = line.lower()

        if ("技能" in line and "等級" in line and "+" in line) or (
            "level of all" in ll and "skill" in ll
        ):
            lv = _first_num(line)
            if lv >= 4:
                pts = cfg.w("skill_lvl_4")
            elif lv >= 3:
                pts = cfg.w("skill_lvl_3_core") if (is_amulet or is_weapon) else cfg.w("skill_lvl_3_other")
            elif lv >= 2:
                pts = cfg.w("skill_lvl_2_core") if (is_amulet or is_weapon) else cfg.w("skill_lvl_2_other")
            else:
                pts = cfg.w("skill_lvl_1_core") if (is_amulet or is_weapon) else cfg.w("skill_lvl_1_other")
            score += pts
            hit_categories.add("skill_lvl")
            reasons.append(f"+{int(lv)}技能等級(+{pts})")
            scored_mods.append((pts, line))
            continue

        if "移動速度" in line or "movement speed" in ll:
            ms = _first_num(line)
            best_ms = max(best_ms, ms)
            if ms >= 35:
                pts = cfg.w("move_speed_35")
            elif ms >= 30:
                pts = cfg.w("move_speed_30")
            elif ms >= 25:
                pts = cfg.w("move_speed_25")
            elif ms >= 20:
                pts = cfg.w("move_speed_20")
            else:
                pts = 5
            score += pts
            hit_categories.add("move_speed")
            reasons.append(f"{int(ms)}%跑速(+{pts})")
            scored_mods.append((pts, line))
            continue

        if ("精魂" in line or "spirit" in ll) and "寶石" not in line:
            val = _first_num(line)
            if "%" in line:
                pts = cfg.w("spirit_mid") + 4 if val >= 35 else (cfg.w("spirit_low") + 2 if val >= 20 else 8)
            else:
                pts = cfg.w("spirit_high") if val >= 45 else (cfg.w("spirit_mid") if val >= 30 else (cfg.w("spirit_low") if val >= 15 else 7))
            score += pts
            hit_categories.add("spirit")
            reasons.append(f"精魂({int(val)})(+{pts})")
            scored_mods.append((pts, line))
            continue

        if ("抗性" in line or "resistance" in ll) and "穿透" not in line and "最大" not in line:
            val = _first_num(line)
            if val > 0:
                if "所有元素" in line or "全部元素" in line or "all elemental" in ll:
                    total_eff_res += val * 3.0
                elif "混沌" in line or "chaos" in ll:
                    total_eff_res += val * 1.4
                else:
                    total_eff_res += val
                res_lines.append(line)
            continue

        if "物品稀有度" in line or "rarity of items" in ll:
            val = _first_num(line)
            pts = cfg.w("rarity_high") if val >= 35 else (cfg.w("rarity_mid") if val >= 22 else (cfg.w("rarity_low") if val >= 12 else 4))
            score += pts
            hit_categories.add("rarity")
            reasons.append(f"{int(val)}%稀有度(+{pts})")
            scored_mods.append((pts, line))
            continue

        if ("最大生命" in line or "maximum life" in ll) and "%" not in line:
            val = _first_num(line)
            pts = cfg.w("life_high") if val >= 115 else (cfg.w("life_mid") if val >= 80 else (cfg.w("life_low") if val >= 50 else 3))
            score += pts
            hit_categories.add("life")
            reasons.append(f"+{int(val)}生命(+{pts})")
            scored_mods.append((pts, line))
            continue

        if (
            "能量護盾" in line
            or "閃避" in line
            or "護甲" in line
            or "energy shield" in ll
            or "evasion" in ll
            or "armour" in ll
        ) and is_armour:
            val = _first_num(line)
            if "%" in line:
                pts = cfg.w("defense_pct_high") if val >= 95 else (cfg.w("defense_pct_mid") if val >= 65 else (8 if val >= 35 else 2))
                if pts >= 8:
                    score += pts
                    hit_categories.add("defense_pct")
                    reasons.append(f"+{int(val)}%防禦(+{pts})")
                    scored_mods.append((pts, line))
            else:
                pts = cfg.w("defense_flat_high") if val >= 65 else (10 if val >= 35 else 3)
                if pts >= 10:
                    score += pts
                    hit_categories.add("defense_flat")
                    reasons.append(f"+{int(val)}基底防(+{pts})")
                    scored_mods.append((pts, line))
            continue

        if "最大魔力" in line or "maximum mana" in ll:
            val = _first_num(line)
            pts = cfg.w("mana_high") if val >= 120 else (11 if val >= 75 else 3)
            if pts >= 11:
                score += pts
                hit_categories.add("mana")
                reasons.append(f"+{int(val)}魔力(+{pts})")
                scored_mods.append((pts, line))
            continue

        if "暴擊傷害" in line or "critical damage" in ll or "暴擊率" in line or "critical hit chance" in ll:
            val = _first_num(line)
            pts = cfg.w("crit_high") if val >= 25 else (cfg.w("crit_mid") if val >= 14 else 6)
            score += pts
            hit_categories.add("crit")
            reasons.append(f"暴擊({int(val)})(+{pts})")
            scored_mods.append((pts, line))
            continue

        if "攻擊速度" in line or "施放速度" in line or "attack speed" in ll or "cast speed" in ll:
            val = _first_num(line)
            pts = cfg.w("speed_high") if val >= 16 else (cfg.w("speed_mid") if val >= 10 else 6)
            score += pts
            hit_categories.add("speed")
            reasons.append(f"攻/施速{int(val)}%(+{pts})")
            scored_mods.append((pts, line))
            continue

        if ("物理傷害" in line or "physical damage" in ll) and "%" in line and is_weapon:
            val = _first_num(line)
            pts = cfg.w("phys_pct_high") if val >= 130 else (cfg.w("phys_pct_mid") if val >= 90 else (12 if val >= 55 else 4))
            score += pts
            hit_categories.add("phys_pct")
            reasons.append(f"+{int(val)}%物傷(+{pts})")
            scored_mods.append((pts, line))
            continue

        if ("附加" in line and "傷害" in line) or ("adds" in ll and "damage" in ll):
            avg_v = _avg_range_num(line)
            if is_weapon:
                pts = cfg.w("flat_dmg_high") if avg_v >= 45 else (cfg.w("flat_dmg_mid") if avg_v >= 25 else 6)
            else:
                pts = max(1, cfg.w("flat_dmg_high") - 2) if avg_v >= 24 else (max(1, cfg.w("flat_dmg_mid") - 1) if avg_v >= 14 else 5)
            score += pts
            hit_categories.add("flat_dmg")
            if pts >= 13:
                reasons.append(f"高點傷(+{pts})")
                scored_mods.append((pts, line))
            continue

        if ("法術傷害" in line or "元素傷害" in line or "友方所造成的傷害" in line or "spell damage" in ll) and "%" in line:
            val = _first_num(line)
            pts = cfg.w("inc_dmg_high") if val >= 65 else (cfg.w("inc_dmg_mid") if val >= 38 else 5)
            if pts >= 14:
                score += pts
                hit_categories.add("inc_dmg")
                reasons.append(f"+{int(val)}%增傷(+{pts})")
                scored_mods.append((pts, line))
            continue

        if any(k in line for k in ("全能力", "力量", "敏捷", "智慧")) or any(
            k in ll for k in ("all attributes", "strength", "dexterity", "intelligence")
        ):
            if "需求" not in line and "requirement" not in ll:
                val = _first_num(line)
                if "全能力" in line or "all attributes" in ll:
                    total_attr += val * 3.0
                else:
                    total_attr += val

    if total_eff_res >= 105:
        pts = cfg.w("res_105")
    elif total_eff_res >= 75:
        pts = cfg.w("res_75")
    elif total_eff_res >= 50:
        pts = cfg.w("res_50")
    elif total_eff_res >= 30:
        pts = cfg.w("res_30")
    else:
        pts = 0
    if pts > 0:
        score += pts
        hit_categories.add("resists")
        reasons.append(f"總效抗{int(total_eff_res)}%(+{pts})")
        if res_lines:
            scored_mods.append((pts, res_lines[0]))

    if total_attr >= 60:
        pts = cfg.w("attr_60")
        score += pts
        hit_categories.add("attrs")
        reasons.append(f"總屬性+{int(total_attr)}(+{pts})")
    elif total_attr >= 35:
        pts = cfg.w("attr_35")
        score += pts
        hit_categories.add("attrs")
        reasons.append(f"總屬性+{int(total_attr)}(+{pts})")

    if is_boot and rar_l == "rare" and best_ms < 20:
        pen = cfg.w("boot_no_ms_penalty")
        score = max(0.0, score - pen)
        reasons.append(f"鞋無高跑速(-{pen})")

    if len(hit_categories) >= 4:
        b = cfg.w("synergy_4")
        score += b
        reasons.append(f"4體系協同(+{b})")
    elif len(hit_categories) == 3:
        b = cfg.w("synergy_3")
        score += b
        reasons.append(f"3體系協同(+{b})")

    if item_level >= cfg.high_craft_min_ilvl:
        b = cfg.w("ilvl_high_bonus")
        score += b
        reasons.append(f"ilvl{item_level}(+{b})")
    elif item_level >= cfg.white_craft_min_ilvl:
        b = cfg.w("ilvl_mid_bonus")
        score += b
        reasons.append(f"ilvl{item_level}(+{b})")

    if rar_l == "magic" and item_level >= cfg.white_craft_min_ilvl and score >= 28:
        b = cfg.w("magic_high_craft_bonus")
        score += b
        reasons.append(f"高物等單頂詞藍胚(+{b})")

    c_delta, c_rsns, c_hits = _apply_custom_mod_bonuses(mod_lines, item_class, cfg)
    score = max(0.0, score + c_delta)
    reasons.extend(c_rsns)
    scored_mods.extend(c_hits)

    if price_ex >= 50.0:
        score = max(score, 85.0)
        reasons.insert(0, f"市價≈{price_ex:.0f}Ex")
    elif price_ex >= 15.0:
        score = max(score, 60.0)
        reasons.insert(0, f"市價≈{price_ex:.0f}Ex")

    scored_mods.sort(key=lambda x: x[0], reverse=True)
    key_mods = [ln for _, ln in scored_mods[:3]]

    grade = _score_to_grade(score, cfg)
    if grade in ("S", "A"):
        action = (
            "高階做裝胚"
            if (rar_l == "magic" and item_level >= cfg.high_craft_min_ilvl and len(mod_lines) <= 2)
            else "高潛力待查價"
        )
        needs_trade = action == "高潛力待查價"
    elif grade == "B":
        action = "留售／自用"
        needs_trade = False
    else:
        if is_ring or is_amulet or is_belt:
            action = "3合1重鑄" if item_level >= 65 else "拆富豪／賣店"
        elif quality >= 10 or sockets >= 1:
            action = "拆品質／工匠"
        else:
            action = "拆富豪／賣店"
        needs_trade = False

    return ItemAppraisal(
        score=int(round(score)),
        grade=grade,
        action=action,
        needs_trade_check=needs_trade,
        reasons=reasons[:6],
        key_mod_lines=key_mods,
    )


def appraise_parsed_item(
    item: ParsedItem,
    *,
    sockets: int = 0,
    price_ex: float = 0.0,
    config: Optional[AppraisalConfig] = None,
) -> ItemAppraisal:
    return appraise_item_fields(
        item_class=item.item_class,
        rarity=item.rarity,
        base_type=item.base_type,
        display_title=item.display_title,
        item_level=int(item.item_level or 0),
        quality=int(item.quality or 0),
        sockets=sockets,
        corrupted=item.corrupted,
        mods=[m.text for m in item.mods if m.text],
        price_ex=price_ex,
        config=config,
    )
