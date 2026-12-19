"""
core/stash_catalog.py
POE2 倉庫持久化倉存清單與即時檢索引擎（儲存於 config/stash_catalog.json）。

功能：
  - 自動記錄每次掃描（Dry-Run 唯讀清點）或實戰搬運後的各分頁物品明細（含完整詞綴、物等、品質、插槽、估價與更新時間）
  - 搬運成功時自動將物品從來源頁移至目標頁，讓 APP 內倉存清單隨時與真實倉庫保持同步
  - 提供多維度即時檢索：關鍵字（品名／基底／完整詞綴）、倉庫分頁、大分類（飾品／珠寶／防具／武器／通貨）、稀有度、最低物等、最低估價
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from core.item_appraiser import AppraisalConfig, appraise_item_fields
from core.paths import app_base_dir

logger = logging.getLogger(__name__)

# 物品種類大分類對應表
_GROUP_ACCESSORY = {"戒指", "項鍊", "腰帶", "rings", "amulets", "belts"}
_GROUP_JEWEL = {"珠寶", "jewels"}
_GROUP_ARMOUR = {
    "胸甲",
    "頭部",
    "手套",
    "鞋子",
    "盾",
    "塔盾",
    "輕盾",
    "法器",
    "箭袋",
    "護符",
    "body armours",
    "helmets",
    "gloves",
    "boots",
    "shields",
    "bucklers",
    "foci",
    "quivers",
    "charms",
}
_GROUP_WEAPON = {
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
    "匕首",
    "爪",
    "戰鎚",
    "單手鎚",
    "雙手鎚",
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
_GROUP_CURRENCY_MAP = {
    "通貨",
    "預兆",
    "換界石",
    "藥劑",
    "技能寶石",
    "輔助寶石",
    "精魂寶石",
    "符文",
    "靈魂核心",
    "碑牌",
    "currency",
    "omen",
    "waystones",
    "flasks",
    "life flasks",
    "mana flasks",
    "skill gems",
    "support gems",
    "runes",
    "tablets",
}

CATALOG_GROUPS: tuple[str, ...] = (
    "飾品",
    "珠寶",
    "防具",
    "武器",
    "通貨／地圖",
    "其他",
)


def classify_item_group(item_class: str) -> str:
    """將 POE2 物品種類歸類為便於檢索的六大分類。"""
    cls_l = (item_class or "").strip().lower()
    if not cls_l:
        return "其他"
    if cls_l in _GROUP_ACCESSORY:
        return "飾品"
    if cls_l in _GROUP_JEWEL:
        return "珠寶"
    if cls_l in _GROUP_ARMOUR:
        return "防具"
    if cls_l in _GROUP_WEAPON:
        return "武器"
    if cls_l in _GROUP_CURRENCY_MAP:
        return "通貨／地圖"
    return "其他"


@dataclass
class CatalogEntry:
    """倉存總覽中的單件物品紀錄。"""

    tab: str
    col: int
    row: int
    item_class: str
    rarity: str
    name: str
    base_type: str
    display_title: str
    item_level: int = 0
    quality: int = 0
    sockets: int = 0
    corrupted: bool = False
    stack_size: int = 1
    mods: list[str] = field(default_factory=list)
    price_ex: float = 0.0
    price_div: float = 0.0
    fingerprint: str = ""
    updated_at: str = ""
    # 方案 2 本地評分與處置建議
    appraisal_score: int = 0
    appraisal_grade: str = ""
    appraisal_action: str = ""
    appraisal_reasons: list[str] = field(default_factory=list)
    # 方案 3 官方 Trade2 背景查價結果
    trade_price_text: str = ""
    trade_url: str = ""
    trade_checked_at: str = ""

    @property
    def category_group(self) -> str:
        return classify_item_group(self.item_class)

    @property
    def mods_text(self) -> str:
        return "\n".join(self.mods)

    def refresh_appraisal(self, config: Optional[AppraisalConfig] = None) -> None:
        """重新計算本地部位＋詞綴評分（< 0.1ms），更新分數、評級與處置建議。"""
        ap = appraise_item_fields(
            item_class=self.item_class,
            rarity=self.rarity,
            base_type=self.base_type,
            display_title=self.display_title,
            item_level=self.item_level,
            quality=self.quality,
            sockets=self.sockets,
            corrupted=self.corrupted,
            mods=self.mods,
            price_ex=self.price_ex,
            config=config,
        )
        self.appraisal_score = ap.score
        self.appraisal_grade = ap.grade
        self.appraisal_action = ap.action
        self.appraisal_reasons = list(ap.reasons)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tab": self.tab,
            "col": int(self.col),
            "row": int(self.row),
            "item_class": self.item_class,
            "rarity": self.rarity,
            "name": self.name,
            "base_type": self.base_type,
            "display_title": self.display_title,
            "item_level": int(self.item_level),
            "quality": int(self.quality),
            "sockets": int(self.sockets),
            "corrupted": bool(self.corrupted),
            "stack_size": int(self.stack_size),
            "mods": list(self.mods),
            "price_ex": round(float(self.price_ex), 2),
            "price_div": round(float(self.price_div), 4),
            "fingerprint": self.fingerprint,
            "updated_at": self.updated_at,
            "appraisal_score": int(self.appraisal_score),
            "appraisal_grade": self.appraisal_grade,
            "appraisal_action": self.appraisal_action,
            "appraisal_reasons": list(self.appraisal_reasons),
            "trade_price_text": self.trade_price_text,
            "trade_url": self.trade_url,
            "trade_checked_at": self.trade_checked_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CatalogEntry:
        ent = cls(
            tab=str(raw.get("tab", "temp1") or "temp1").lower(),
            col=int(raw.get("col", 0) or 0),
            row=int(raw.get("row", 0) or 0),
            item_class=str(raw.get("item_class", "") or ""),
            rarity=str(raw.get("rarity", "unknown") or "unknown").lower(),
            name=str(raw.get("name", "") or ""),
            base_type=str(raw.get("base_type", "") or ""),
            display_title=str(raw.get("display_title", "") or ""),
            item_level=int(raw.get("item_level", 0) or 0),
            quality=int(raw.get("quality", 0) or 0),
            sockets=int(raw.get("sockets", 0) or 0),
            corrupted=bool(raw.get("corrupted", False)),
            stack_size=int(raw.get("stack_size", 1) or 1),
            mods=[str(m) for m in (raw.get("mods") or []) if str(m).strip()],
            price_ex=float(raw.get("price_ex", 0.0) or 0.0),
            price_div=float(raw.get("price_div", 0.0) or 0.0),
            fingerprint=str(raw.get("fingerprint", "") or ""),
            updated_at=str(raw.get("updated_at", "") or ""),
            appraisal_score=int(raw.get("appraisal_score", 0) or 0),
            appraisal_grade=str(raw.get("appraisal_grade", "") or ""),
            appraisal_action=str(raw.get("appraisal_action", "") or ""),
            appraisal_reasons=[
                str(r) for r in (raw.get("appraisal_reasons") or []) if str(r).strip()
            ],
            trade_price_text=str(raw.get("trade_price_text", "") or ""),
            trade_url=str(raw.get("trade_url", "") or ""),
            trade_checked_at=str(raw.get("trade_checked_at", "") or ""),
        )
        if not ent.appraisal_grade:
            ent.refresh_appraisal()
        return ent


def now_timestamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())


class StashCatalog:
    """持久化倉庫倉存清單（JSON 儲存 + 多條件檢索 + 搬運同步）。"""

    SCHEMA_VERSION = 1

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path: Path = Path(path) if path is not None else self.default_path()
        self.entries: list[CatalogEntry] = []
        self.tab_updated_at: dict[str, str] = {}

    @staticmethod
    def default_path() -> Path:
        return Path(app_base_dir()) / "config" / "stash_catalog.json"

    def load(self) -> int:
        """由磁碟載入倉存清單，回傳筆數。檔案不存在時清空並回傳 0。"""
        self.entries = []
        self.tab_updated_at = {}
        if not self.path.is_file():
            return 0
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.tab_updated_at = {
                    str(k).lower(): str(v)
                    for k, v in (raw.get("tab_updated_at") or {}).items()
                }
                for item in raw.get("entries") or []:
                    if isinstance(item, dict):
                        self.entries.append(CatalogEntry.from_dict(item))
        except Exception as exc:
            logger.warning("[StashCatalog] 載入 %s 失敗：%s", self.path, exc)
            self.entries = []
            self.tab_updated_at = {}
        return len(self.entries)

    def save(self) -> None:
        """原子寫入 JSON，防止寫入中斷造成倉存檔損毀。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": self.SCHEMA_VERSION,
            "saved_at": now_timestamp(),
            "tab_updated_at": dict(self.tab_updated_at),
            "entries": [e.to_dict() for e in self.entries],
        }
        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                suffix=".tmp",
                dir=str(self.path.parent),
                delete=False,
            ) as tf:
                tmp_path = tf.name
                json.dump(payload, tf, indent=2, ensure_ascii=False)
            os.replace(tmp_path, self.path)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def replace_tab_entries(
        self, tab: str, new_entries: list[CatalogEntry], *, persist: bool = True
    ) -> None:
        """以最新整頁掃描結果完整取代指定分頁的倉存紀錄。"""
        tab_k = tab.strip().lower()
        ts = now_timestamp()
        self.entries = [e for e in self.entries if e.tab.lower() != tab_k]
        for e in new_entries:
            e.tab = tab_k
            if not e.updated_at:
                e.updated_at = ts
            if not e.appraisal_grade:
                e.refresh_appraisal()
            self.entries.append(e)
        self.tab_updated_at[tab_k] = ts
        if persist:
            self.save()

    def refresh_all_appraisals(
        self, config: Optional[AppraisalConfig] = None, *, persist: bool = False
    ) -> None:
        """批次重算所有倉存物品的本地評分與處置建議。"""
        for e in self.entries:
            e.refresh_appraisal(config)
        if persist:
            self.save()

    def apply_sort_result(
        self,
        source_tab: str,
        kept_entries: list[CatalogEntry],
        moved_entries: list[tuple[str, CatalogEntry]],
        *,
        persist: bool = True,
    ) -> None:
        """
        實戰搬運完成後同步更新倉存清單：
          - source_tab 改為只剩留原頁／未搬走的物品
          - 每件成功搬運的物品寫入目標頁 target_tab（以 -1,-1 標記待重掃精確格位，保留完整詞綴與估價）
        """
        src_k = source_tab.strip().lower()
        ts = now_timestamp()

        # 1. 更新來源頁
        self.entries = [e for e in self.entries if e.tab.lower() != src_k]
        for e in kept_entries:
            e.tab = src_k
            e.updated_at = ts
            self.entries.append(e)
        self.tab_updated_at[src_k] = ts

        # 2. 追加至各目標頁（同一目標頁若已存在相同 fingerprint 且非白裝普通物品，先移除舊條目避免重複）
        for tgt_tab, entry in moved_entries:
            tgt_k = tgt_tab.strip().lower()
            if not tgt_k or tgt_k == "keep":
                continue
            entry.tab = tgt_k
            entry.col = -1
            entry.row = -1
            entry.updated_at = ts
            if entry.fingerprint and entry.rarity != "normal":
                # 僅於完全相同指紋與舊紀錄衝突時去重；保留同基底多顆白裝或同名 1×1 珠寶
                existing_idx = next(
                    (
                        i
                        for i, ex in enumerate(self.entries)
                        if ex.tab == tgt_k
                        and ex.fingerprint == entry.fingerprint
                        and ex.col == -1
                        and ex.updated_at != ts
                    ),
                    None,
                )
                if existing_idx is not None:
                    self.entries.pop(existing_idx)
            self.entries.append(entry)
            self.tab_updated_at[tgt_k] = ts

        if persist:
            self.save()

    def remove_entries(
        self, targets: list[CatalogEntry], *, persist: bool = True
    ) -> int:
        """從倉存清單移除已反向取出至背包的特定條目（先比對物件參考，再比對 tab+指紋/品名+格位）。"""
        removed = 0
        for tgt in targets:
            idx = next((i for i, e in enumerate(self.entries) if e is tgt), None)
            if idx is None:
                tgt_tab = tgt.tab.lower()
                idx = next(
                    (
                        i
                        for i, e in enumerate(self.entries)
                        if e.tab.lower() == tgt_tab
                        and (
                            (tgt.fingerprint and e.fingerprint == tgt.fingerprint)
                            or (
                                e.display_title == tgt.display_title
                                and e.item_class == tgt.item_class
                                and e.item_level == tgt.item_level
                                and e.col == tgt.col
                                and e.row == tgt.row
                            )
                        )
                    ),
                    None,
                )
            if idx is not None:
                self.entries.pop(idx)
                removed += 1
        if removed > 0 and persist:
            self.save()
        return removed

    def clear_tab(self, tab: str, *, persist: bool = True) -> int:
        tab_k = tab.strip().lower()
        before = len(self.entries)
        self.entries = [e for e in self.entries if e.tab.lower() != tab_k]
        self.tab_updated_at.pop(tab_k, None)
        if persist:
            self.save()
        return before - len(self.entries)

    def clear_all(self, *, persist: bool = True) -> int:
        before = len(self.entries)
        self.entries = []
        self.tab_updated_at = {}
        if persist:
            self.save()
        return before

    def tab_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for e in self.entries:
            counts[e.tab] = counts.get(e.tab, 0) + 1
        return dict(sorted(counts.items()))

    def distinct_tabs(self) -> list[str]:
        return sorted({e.tab for e in self.entries if e.tab})

    def distinct_classes(self) -> list[str]:
        return sorted({e.item_class for e in self.entries if e.item_class})

    def query(
        self,
        *,
        keyword: str = "",
        tab: str = "",
        group: str = "",
        item_class: str = "",
        rarity: str = "",
        grade: str = "",
        action: str = "",
        min_ilvl: int = 0,
        min_price_ex: float = 0.0,
        corrupted_filter: str = "any",
    ) -> list[CatalogEntry]:
        """
        多維度即時檢索倉存清單。
        keyword 支援以空白分隔多個 AND 關鍵字（同時比對品名、基底、物品種類、分頁名、評分理由與完整詞綴）。
        """
        tokens = [t.strip().lower() for t in (keyword or "").split() if t.strip()]
        tab_l = (tab or "").strip().lower()
        group_s = (group or "").strip()
        cls_l = (item_class or "").strip().lower()
        rar_l = (rarity or "").strip().lower()
        grade_u = (grade or "").strip().upper()
        action_s = (action or "").strip()

        out: list[CatalogEntry] = []
        for e in self.entries:
            if not e.appraisal_grade:
                e.refresh_appraisal()
            if tab_l and e.tab.lower() != tab_l:
                continue
            if group_s and e.category_group != group_s:
                continue
            if cls_l and e.item_class.lower() != cls_l:
                continue
            if rar_l and e.rarity.lower() != rar_l:
                continue
            if grade_u and e.appraisal_grade.upper() != grade_u:
                continue
            if action_s and e.appraisal_action != action_s:
                continue
            if min_ilvl > 0 and e.item_level < min_ilvl:
                continue
            if min_price_ex > 0.0 and e.price_ex < min_price_ex:
                continue
            if corrupted_filter == "only_corrupted" and not e.corrupted:
                continue
            if corrupted_filter == "only_uncorrupted" and e.corrupted:
                continue
            if tokens:
                hay = " ".join(
                    (
                        e.display_title,
                        e.name,
                        e.base_type,
                        e.item_class,
                        e.tab,
                        e.appraisal_grade,
                        e.appraisal_action,
                        " ".join(e.appraisal_reasons),
                        e.trade_price_text,
                        e.mods_text,
                    )
                ).lower()
                if not all(tok in hay for tok in tokens):
                    continue
            out.append(e)
        return out

    @staticmethod
    def export_markdown(
        entries: list[CatalogEntry], *, title: str = "Auto_POE2 倉庫倉存總覽"
    ) -> str:
        lines = [
            f"# {title}（{now_timestamp()}）",
            "",
            f"共 {len(entries)} 件物品",
            "",
            "| 分頁 | 格位 | 分類 | 種類 | 稀有度 | 物等 | 物品名稱／基底 | 品質/洞 | 估價(Ex) | 主要詞綴 |",
            "|---|---|---|---|---|---:|---|---|---:|---|",
        ]
        for e in entries:
            pos = f"({e.col},{e.row})" if e.col >= 0 and e.row >= 0 else "—"
            extra = []
            if e.quality > 0:
                extra.append(f"+{e.quality}%")
            if e.sockets > 0:
                extra.append(f"{e.sockets}洞")
            if e.corrupted:
                extra.append("腐化")
            extra_txt = " ".join(extra) or "—"
            ex_txt = f"{e.price_ex:.1f}" if e.price_ex >= 0.1 else "—"
            mod_snip = " / ".join(e.mods[:3]).replace("|", "/")
            if len(e.mods) > 3:
                mod_snip += f" …(+{len(e.mods) - 3})"
            lines.append(
                f"| {e.tab.upper()} | {pos} | {e.category_group} | {e.item_class} | "
                f"{e.rarity} | {e.item_level or '—'} | {e.display_title} | "
                f"{extra_txt} | {ex_txt} | {mod_snip or '—'} |"
            )
        return "\n".join(lines) + "\n"
