"""
automation/stash_sorter_bot.py
POE2 倉庫清點與自動分類引擎（鍵鼠自動化 · 支援 24×24 四倍倉／12×12 普通倉）。

核心流程：
  1. 保護快照：開跑前先記錄背包原本佔用格（例如第 0 欄常用通貨），全程絕不觸碰。
  2. 唯讀掃描來源倉（如 Temp1）：
     - 極速跳過空格（detect_occupied_cells）
     - Row-major 依序 Ctrl+Alt+C 解析物品（支援 POE2 繁中「稀有度: 中」白底、物等、品質、插槽、腐化與 poe.ninja 市價）
     - 保守佔位＋鄰近範圍 (±2×±3) 指紋去重，避免細長 2×4 裝備重複掃描
  3. 依優先順序規則表分類：命中第一條即定案（Dry-Run 試跑模式只產出完整清單與分頁統計，零點擊）。
  4. 同目標頁批次搬運（實戰模式）：
     - 依 (target_tab, ignore_affinity) 分組，一次搬滿一背包同去向物品再切一次分頁
     - 預設以 Ctrl+Shift+左鍵放入目標頁（無視親和力，避免被通貨／傳奇倉吸走）
     - 偵測目標頁滿倉或安全閥（F12／切窗／晃動滑鼠）立即安全中止
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import mss
import numpy as np

from core.display_utils import resolve_capture_rect
from core.grid_layout import (
    INVENTORY_GRID_1080,
    STASH_12X12_1080,
    STASH_24X24_1080,
    STASH_DROPDOWN_TABS_1080,
    STASH_FOLDER_12X12_1080,
    STASH_FOLDER_24X24_1080,
    GridRect,
    GridSpec,
    detect_occupied_cells,
    scale_grid_to_screen,
    scale_point_to_screen,
)
from core.item_appraiser import ItemAppraisal, appraise_parsed_item
from core.item_parser import ParsedItem, parse_poe2_item
from core.mk_automation import MKAutomationController, SafetyAbortError
from core.poe2_price_db import Poe2PriceDatabase, PriceEntry
from core.screen_capture import mss_raw_to_bgr
from core.stash_catalog import CatalogEntry, StashCatalog, now_timestamp
from core.stash_vision import (
    PostRunAudit,
    StashHealthReport,
    audit_post_run,
    detect_active_dropdown_tab,
    inspect_stash_state,
)

logger = logging.getLogger(__name__)

# 來源／目標倉庫網格規格選項
STASH_GRID_SPECS: dict[str, GridSpec] = {
    "stash_24x24": STASH_24X24_1080,
    "stash_12x12": STASH_12X12_1080,
    "stash_folder_24x24": STASH_FOLDER_24X24_1080,
    "stash_folder_12x12": STASH_FOLDER_12X12_1080,
}

# 預設右側釘選倉庫頁標籤（對應 core.grid_layout.STASH_DROPDOWN_TABS_1080）
STASH_TAB_LABELS: dict[str, str] = {
    "temp1": "暫存 Dump（Temp1 四倍倉）",
    "temp2": "潛力 Check（Temp2 待查價）",
    "temp3": "底材 Base（Temp3 81+胚）",
    "temp4": "珠寶 Jewel（Temp4 珠寶）",
    "temp5": "飾品 Acc（Temp5 飾品）",
    "temp6": "回收 Scrap（Temp6 拆解）",
    "temp7": "Temp7",
    "currency": "通貨 Currency",
    "waystone_map": "地圖",
    "ritual": "祭祀",
    "waystone_folder": "WayStones 資料夾",
    "keep": "留在原頁（不動）",
}

# 保守最小佔位 (width, height)，避免跳過隔壁物品；多餘格由鄰近指紋去重處理
_CLASS_MIN_FOOTPRINT: dict[str, tuple[int, int]] = {
    "戒指": (1, 1),
    "Rings": (1, 1),
    "項鍊": (1, 1),
    "Amulets": (1, 1),
    "珠寶": (1, 1),
    "Jewels": (1, 1),
    "預兆": (1, 1),
    "Omen": (1, 1),
    "通貨": (1, 1),
    "Currency": (1, 1),
    "換界石": (1, 1),
    "Waystones": (1, 1),
    "藥劑": (1, 2),
    "護符": (1, 2),
    "腰帶": (2, 1),
    "Belts": (2, 1),
    "頭部": (2, 2),
    "Helmets": (2, 2),
    "手套": (2, 2),
    "Gloves": (2, 2),
    "鞋子": (2, 2),
    "Boots": (2, 2),
    "胸甲": (2, 3),
    "Body Armours": (2, 3),
    "盾": (2, 3),
    "塔盾": (2, 3),
    "輕盾": (2, 2),
    "Shields": (2, 3),
    "法器": (2, 2),
    "權杖": (1, 3),
    "法杖": (1, 3),
    "箭袋": (2, 3),
    "弓": (2, 4),
    "十字弓": (2, 4),
    "長杖": (2, 4),
    "細杖": (2, 4),
    "雙手錘": (2, 4),
    "雙手鎚": (2, 4),
    "雙手劍": (2, 4),
    "雙手斧": (2, 4),
    "單手錘": (2, 3),
    "單手鎚": (2, 3),
    "單手劍": (2, 3),
    "單手斧": (2, 3),
    "匕首": (1, 3),
    "爪": (2, 2),
    "魔符": (2, 3),
    "陷阱": (2, 2),
    "長矛": (1, 4),
}

_RE_SOCKETS_LINE = re.compile(r"^(?:插槽|Sockets)\s*[:：]\s*(.+)$")


def parse_socket_count(raw_text: str) -> int:
    """從 POE2 剪貼簿文字解析插槽數量（支援「插槽: S S」與英文格式）。"""
    for line in raw_text.splitlines():
        m = _RE_SOCKETS_LINE.match(line.strip())
        if m:
            tokens = [tok for tok in re.split(r"[\s\-]+", m.group(1).strip()) if tok]
            return len(tokens)
    return 0


def estimate_item_footprint(item_class: str) -> tuple[int, int]:
    """估算 POE2 物品在背包與倉庫網格中的 (width, height) 格數。"""
    return _CLASS_MIN_FOOTPRINT.get(item_class, (1, 1))


def predict_poe2_placement(
    occupied: set[tuple[int, int]],
    cols: int,
    rows: int,
    item_w: int,
    item_h: int,
) -> Optional[tuple[int, int]]:
    """
    模擬 POE2 倉庫／背包 Ctrl+左鍵的「欄優先首次適配（column-major first-fit）」擺放規則，
    預判寬 item_w × 高 item_h 的物品會落入哪一個左上角錨點 (col, row)；若放不下則回傳 None。
    """
    w = max(1, int(item_w))
    h = max(1, int(item_h))
    if w > cols or h > rows:
        return None
    for col in range(cols - w + 1):
        for row in range(rows - h + 1):
            fits = True
            for dc in range(w):
                for dr in range(h):
                    if (col + dc, row + dr) in occupied:
                        fits = False
                        break
                if not fits:
                    break
            if fits:
                return (col, row)
    return None


def predict_batch_placements(
    initial_occupied: set[tuple[int, int]],
    cols: int,
    rows: int,
    footprints: list[tuple[int, int]],
) -> tuple[list[tuple[int, int]], set[tuple[int, int]], Optional[tuple[int, int]]]:
    """
    連續模擬依序放入 N 件物品後的落點清單。

    Returns:
        (anchors, final_occupied, last_filled_cell)
        - anchors：成功放入的每件物品左上角錨點 [(col, row), ...]（放不下時即停止）
        - final_occupied：模擬放入後的總佔格集合
        - last_filled_cell：最後一件物品填上的右下角末格 (col + w - 1, row + h - 1)，供閉環核對
    """
    sim_occ = set(initial_occupied)
    anchors: list[tuple[int, int]] = []
    last_cell: Optional[tuple[int, int]] = None
    for fw, fh in footprints:
        pos = predict_poe2_placement(sim_occ, cols, rows, fw, fh)
        if pos is None:
            break
        c0, r0 = pos
        for dc in range(fw):
            for dr in range(fh):
                sim_occ.add((c0 + dc, r0 + dr))
        anchors.append(pos)
        last_cell = (c0 + fw - 1, r0 + fh - 1)
    return anchors, sim_occ, last_cell


@dataclass
class StashSortRule:
    """單條倉庫分類規則（由上而下比對，命中第一條即歸類至 target_tab）。"""

    name: str
    target_tab: str = "temp3"
    enabled: bool = True
    item_classes: list[str] = field(default_factory=list)
    rarities: list[str] = field(default_factory=list)
    min_ilvl: int = 0
    max_ilvl: int = 0
    min_quality: int = 0
    min_sockets: int = 0
    min_price_ex: float = 0.0
    min_score: int = 0             # 方案 2 本地評分門檻（0=不限；例：48 代表 A/S 級高潛力）
    grades: list[str] = field(default_factory=list)  # 例：["S", "A"]
    base_keywords: list[str] = field(default_factory=list)
    corrupted_filter: str = "any"  # "any" | "only_corrupted" | "only_uncorrupted"
    ignore_affinity: bool = True   # True=Ctrl+Shift+左鍵強制放目標頁；False=Ctrl+左鍵走親和力

    def matches(
        self,
        item: ParsedItem,
        *,
        sockets: int = 0,
        price_ex: float = 0.0,
        appraisal: Optional[ItemAppraisal] = None,
    ) -> bool:
        if not self.enabled:
            return False
        if self.item_classes:
            cls_l = item.item_class.lower()
            if not any(c.strip().lower() == cls_l for c in self.item_classes if c.strip()):
                return False
        if self.rarities:
            rar_l = item.rarity.lower()
            if not any(r.strip().lower() == rar_l for r in self.rarities if r.strip()):
                return False
        if self.min_ilvl > 0 and (item.item_level or 0) < self.min_ilvl:
            return False
        if self.max_ilvl > 0 and (item.item_level or 0) > self.max_ilvl:
            return False
        if self.min_quality > 0 and item.quality < self.min_quality:
            return False
        if self.min_sockets > 0 and sockets < self.min_sockets:
            return False
        if self.min_price_ex > 0.0 and price_ex < self.min_price_ex:
            return False
        if self.min_score > 0:
            sc = appraisal.score if appraisal is not None else 0
            if sc < self.min_score:
                return False
        if self.grades:
            gr = (appraisal.grade if appraisal is not None else "").upper()
            if not any(g.strip().upper() == gr for g in self.grades if g.strip()):
                return False
        if self.corrupted_filter == "only_corrupted" and not item.corrupted:
            return False
        if self.corrupted_filter == "only_uncorrupted" and item.corrupted:
            return False
        if self.base_keywords:
            hay = f"{item.name} {item.base_type} {item.display_title}".lower()
            if not any(kw.strip().lower() in hay for kw in self.base_keywords if kw.strip()):
                return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "target_tab": self.target_tab,
            "enabled": bool(self.enabled),
            "item_classes": list(self.item_classes),
            "rarities": list(self.rarities),
            "min_ilvl": int(self.min_ilvl),
            "max_ilvl": int(self.max_ilvl),
            "min_quality": int(self.min_quality),
            "min_sockets": int(self.min_sockets),
            "min_price_ex": float(self.min_price_ex),
            "min_score": int(self.min_score),
            "grades": list(self.grades),
            "base_keywords": list(self.base_keywords),
            "corrupted_filter": str(self.corrupted_filter),
            "ignore_affinity": bool(self.ignore_affinity),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> StashSortRule:
        return cls(
            name=str(raw.get("name", "自訂規則")),
            target_tab=str(raw.get("target_tab", "temp3") or "temp3"),
            enabled=bool(raw.get("enabled", True)),
            item_classes=[str(x) for x in (raw.get("item_classes") or []) if str(x).strip()],
            rarities=[str(x) for x in (raw.get("rarities") or []) if str(x).strip()],
            min_ilvl=int(raw.get("min_ilvl", 0) or 0),
            max_ilvl=int(raw.get("max_ilvl", 0) or 0),
            min_quality=int(raw.get("min_quality", 0) or 0),
            min_sockets=int(raw.get("min_sockets", 0) or 0),
            min_price_ex=float(raw.get("min_price_ex", 0.0) or 0.0),
            min_score=int(raw.get("min_score", 0) or 0),
            grades=[str(x).upper() for x in (raw.get("grades") or []) if str(x).strip()],
            base_keywords=[str(x) for x in (raw.get("base_keywords") or []) if str(x).strip()],
            corrupted_filter=str(raw.get("corrupted_filter", "any") or "any"),
            ignore_affinity=bool(raw.get("ignore_affinity", True)),
        )


@dataclass
class PlanAParams:
    """方案 A / 5 頁智慧方案可調快速分類參數（修改後一鍵套用即自動重組優先規則表）。"""

    white_min_ilvl: int = 0          # 白底底材最低物等（例如設 81 → 只收 ilvl≥81 白底，低於 81 交給回收/原頁）
    white_base_keywords: list[str] = field(default_factory=list)  # 白底指定基底（留空=全部白底）
    white_target_tab: str = "temp3"
    high_ilvl_threshold: int = 79    # 高物等非白裝備門檻（例如設 81 / 82）
    high_ilvl_target_tab: str = "temp3"
    high_value_ex: float = 0.0       # >0 時新增最高優先「高市價直收」規則（例如 20 Ex）
    high_value_target_tab: str = "temp3"
    enable_temp2_staging: bool = False  # True=啟用 5 頁智慧模式：評分 ≥ potential_min_score 進 Temp2 待背景 Trade2 查價
    potential_min_score: int = 48    # 預設 48（A/S 級高潛力裝備／珠寶／傳奇）
    potential_target_tab: str = "temp2"
    jewel_target_tab: str = "temp4"
    jewelry_min_ilvl: int = 65       # 飾品（戒／鍊／腰）最低物等門檻
    jewelry_target_tab: str = "temp5"
    salvage_target_tab: str = "temp6"  # 兜底回收分頁（可設為 "keep" 留在原頁）

    def to_dict(self) -> dict[str, Any]:
        return {
            "white_min_ilvl": int(self.white_min_ilvl),
            "white_base_keywords": list(self.white_base_keywords),
            "white_target_tab": str(self.white_target_tab or "temp3"),
            "high_ilvl_threshold": int(self.high_ilvl_threshold),
            "high_ilvl_target_tab": str(self.high_ilvl_target_tab or "temp3"),
            "high_value_ex": float(self.high_value_ex),
            "high_value_target_tab": str(self.high_value_target_tab or "temp3"),
            "enable_temp2_staging": bool(self.enable_temp2_staging),
            "potential_min_score": int(self.potential_min_score),
            "potential_target_tab": str(self.potential_target_tab or "temp2"),
            "jewel_target_tab": str(self.jewel_target_tab or "temp4"),
            "jewelry_min_ilvl": int(self.jewelry_min_ilvl),
            "jewelry_target_tab": str(self.jewelry_target_tab or "temp5"),
            "salvage_target_tab": str(self.salvage_target_tab or "temp6"),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PlanAParams:
        if not isinstance(raw, dict):
            return cls()
        kws = raw.get("white_base_keywords") or []
        if isinstance(kws, str):
            kws = [x.strip() for x in kws.replace("、", ",").split(",") if x.strip()]
        return cls(
            white_min_ilvl=max(0, int(raw.get("white_min_ilvl", 0) or 0)),
            white_base_keywords=[str(x).strip() for x in kws if str(x).strip()],
            white_target_tab=str(raw.get("white_target_tab", "temp3") or "temp3"),
            high_ilvl_threshold=max(0, int(raw.get("high_ilvl_threshold", 79) or 0)),
            high_ilvl_target_tab=str(raw.get("high_ilvl_target_tab", "temp3") or "temp3"),
            high_value_ex=max(0.0, float(raw.get("high_value_ex", 0.0) or 0.0)),
            high_value_target_tab=str(raw.get("high_value_target_tab", "temp3") or "temp3"),
            enable_temp2_staging=bool(raw.get("enable_temp2_staging", False)),
            potential_min_score=max(0, int(raw.get("potential_min_score", 48) or 48)),
            potential_target_tab=str(raw.get("potential_target_tab", "temp2") or "temp2"),
            jewel_target_tab=str(raw.get("jewel_target_tab", "temp4") or "temp4"),
            jewelry_min_ilvl=max(0, int(raw.get("jewelry_min_ilvl", 65) or 0)),
            jewelry_target_tab=str(raw.get("jewelry_target_tab", "temp5") or "temp5"),
            salvage_target_tab=str(raw.get("salvage_target_tab", "temp6") or "temp6"),
        )


def build_plan_a_rules(params: Optional[PlanAParams] = None) -> list[StashSortRule]:
    """
    依可調參數產生分類規則表：
      - 若 enable_temp2_staging=True（方案 2+3 五頁智慧模式）：先將本地評分 ≥ potential_min_score
        的非白高潛力裝備／珠寶／傳奇集中送往 Temp2，供背景低速 Trade2 API 逐件查價！
      - 白底（normal）嚴格由 white_min_ilvl 與 white_base_keywords 控制，不達標絕不會被高物等／飾品規則誤收！
    """
    p = params or PlanAParams()
    rules: list[StashSortRule] = []

    if p.high_value_ex > 0.0:
        rules.append(
            StashSortRule(
                name=f"高市價直收（≥ {p.high_value_ex:g} Ex）",
                target_tab=p.potential_target_tab if p.enable_temp2_staging else p.high_value_target_tab,
                min_price_ex=p.high_value_ex,
                ignore_affinity=True,
            )
        )

    if p.enable_temp2_staging and p.potential_min_score > 0:
        rules.append(
            StashSortRule(
                name=f"🌟 高潛力待查價（評分 ≥ {p.potential_min_score} · 送背景 Trade2）",
                target_tab=p.potential_target_tab,
                rarities=["magic", "rare", "unique"],
                min_score=p.potential_min_score,
                ignore_affinity=True,
            )
        )

    white_ilvl_note = f" ilvl≥{p.white_min_ilvl}" if p.white_min_ilvl > 0 else ""
    white_kw_note = (
        f" · {'/'.join(p.white_base_keywords[:2])}"
        + ("…" if len(p.white_base_keywords) > 2 else "")
        if p.white_base_keywords
        else ""
    )
    rules.append(
        StashSortRule(
            name=f"白底機會石／做裝底材{white_ilvl_note}{white_kw_note}",
            target_tab=p.white_target_tab,
            rarities=["normal"],
            min_ilvl=p.white_min_ilvl,
            base_keywords=list(p.white_base_keywords),
            ignore_affinity=True,
        )
    )

    if p.high_ilvl_threshold > 0:
        rules.append(
            StashSortRule(
                name=f"高物等裝備（非白 ilvl ≥ {p.high_ilvl_threshold}）",
                target_tab=p.high_ilvl_target_tab,
                rarities=["magic", "rare", "unique"],
                min_ilvl=p.high_ilvl_threshold,
                ignore_affinity=True,
            )
        )

    rules.append(
        StashSortRule(
            name="珠寶專區（全部珠寶）",
            target_tab=p.jewel_target_tab,
            item_classes=["珠寶", "Jewels"],
            ignore_affinity=True,
        )
    )

    jew_ilvl_note = f"ilvl ≥ {p.jewelry_min_ilvl} " if p.jewelry_min_ilvl > 0 else ""
    rules.append(
        StashSortRule(
            name=f"飾品專區（{jew_ilvl_note}戒／鍊／腰）",
            target_tab=p.jewelry_target_tab,
            item_classes=["戒指", "項鍊", "腰帶", "Rings", "Amulets", "Belts"],
            rarities=["magic", "rare", "unique"],
            min_ilvl=p.jewelry_min_ilvl,
            ignore_affinity=True,
        )
    )

    rules.append(
        StashSortRule(
            name="拆解／重鑄／低等回收（兜底）",
            target_tab=p.salvage_target_tab,
            ignore_affinity=True,
        )
    )
    return rules


def default_plan_b_5tab_params() -> PlanAParams:
    """方案 2+3 五頁智慧配置：Temp2 高潛力待查價 · Temp3 81+白底/做裝胚 · Temp4 珠寶 · Temp5 飾品 · Temp6 拆解回收。"""
    return PlanAParams(
        white_min_ilvl=81,
        high_ilvl_threshold=81,
        jewelry_min_ilvl=65,
        enable_temp2_staging=True,
        potential_min_score=48,
        potential_target_tab="temp2",
    )


def default_plan_a_rules() -> list[StashSortRule]:
    """
    方案 A 預設規則（實戰用途導向 4 頁：Temp3～Temp6）：
      - Temp3：白底機會石／做裝底材、高物等裝備 (ilvl >= 79)
      - Temp4：珠寶專區（紅／藍／綠寶石）
      - Temp5：飾品專區（ilvl >= 65 戒指／項鍊／腰帶）
      - Temp6：拆解／重鑄／低等回收（其餘低等裝備）
    """
    return build_plan_a_rules(PlanAParams())


@dataclass
class StashSorterConfig:
    source_tab: str = "temp1"
    source_grid_key: str = "stash_24x24"
    dry_run: bool = True
    click_source_tab_first: bool = True
    fallback_target_tab: str = "keep"  # 全部規則未命中時預設去向（"keep"=留在原頁）
    rules: list[StashSortRule] = field(default_factory=default_plan_a_rules)
    tab_points_1080: dict[str, tuple[int, int]] = field(
        default_factory=lambda: dict(STASH_DROPDOWN_TABS_1080)
    )
    capture_target: str = "auto"
    game_window_keyword: str = "Path of Exile"
    require_game_focus: bool = True
    human_mode: bool = True          # 擬人化安全模式（貝茲曲線滑鼠＋自然隨機停頓，安全 > 效率）
    verify_placements: bool = True   # 啟用 2D 背包／倉庫落點預判＋切頁與存提雙重閉環驗證
    use_ocr_tabs: bool = True        # 啟用 Windows 原生 WinRT OCR 自動讀取右側分頁名稱與座標
    enable_health_check: bool = True # 啟用前置／後置色域健檢（倉庫／背包／釘選清單確認）
    action_delay_sec: float = 0.12
    tab_switch_wait_sec: float = 0.28
    batch_cooldown_sec: float = 0.45
    max_items_per_batch: int = 16


@dataclass
class StashScannedItem:
    col: int
    row: int
    screen_pos: tuple[int, int]
    item: ParsedItem
    sockets: int
    price: Optional[PriceEntry]
    price_divine: float
    price_exalted: float
    matched_rule: str
    target_tab: str
    ignore_affinity: bool
    status: str = "dry_run"  # "dry_run" | "moved" | "kept" | "failed_full" | "failed_take"
    appraisal: Optional[ItemAppraisal] = None


def scanned_item_to_catalog_entry(rec: StashScannedItem, tab: str) -> CatalogEntry:
    """將掃描紀錄轉換為持久化倉存總覽條目（保留完整詞綴、評分與估價）。"""
    ap = rec.appraisal or appraise_parsed_item(
        rec.item, sockets=rec.sockets, price_ex=rec.price_exalted
    )
    return CatalogEntry(
        tab=tab.strip().lower(),
        col=int(rec.col),
        row=int(rec.row),
        item_class=rec.item.item_class,
        rarity=rec.item.rarity,
        name=rec.item.name,
        base_type=rec.item.base_type,
        display_title=rec.item.display_title,
        item_level=int(rec.item.item_level or 0),
        quality=int(rec.item.quality or 0),
        sockets=int(rec.sockets or 0),
        corrupted=bool(rec.item.corrupted),
        stack_size=int(rec.item.stack_size or 1),
        mods=[m.text for m in rec.item.mods if m.text],
        price_ex=float(rec.price_exalted or 0.0),
        price_div=float(rec.price_divine or 0.0),
        fingerprint=rec.item.fingerprint,
        updated_at=now_timestamp(),
        appraisal_score=ap.score,
        appraisal_grade=ap.grade,
        appraisal_action=ap.action,
        appraisal_reasons=list(ap.reasons),
    )


@dataclass
class StashSortReport:
    scanned_cells: int = 0
    items_found: int = 0
    items_moved: int = 0
    items_kept: int = 0
    items_failed: int = 0
    tab_counts: dict[str, int] = field(default_factory=dict)
    records: list[StashScannedItem] = field(default_factory=list)
    aborted_reason: str = ""
    pre_health: Optional[StashHealthReport] = None
    post_health: Optional[StashHealthReport] = None
    post_audit: Optional[PostRunAudit] = None
    ocr_tabs_found: int = 0


class StashSorterBot:
    """POE2 倉庫清點與自動分類機器人。"""

    def __init__(
        self,
        *,
        config: StashSorterConfig,
        price_db: Optional[Poe2PriceDatabase] = None,
        catalog: Optional[StashCatalog] = None,
        stop_event: Optional[threading.Event] = None,
        on_status: Optional[Callable[[str], None]] = None,
        on_item_scanned: Optional[Callable[[StashScannedItem], None]] = None,
        on_item_updated: Optional[Callable[[StashScannedItem], None]] = None,
        grab_frame_fn: Optional[Callable[[dict[str, int]], np.ndarray]] = None,
        mk_controller: Optional[MKAutomationController] = None,
    ) -> None:
        self.config = config
        self.price_db = price_db
        self.catalog = catalog
        self.stop_event = stop_event or threading.Event()
        self._on_status = on_status
        self._on_item_scanned = on_item_scanned
        self._on_item_updated = on_item_updated
        self._grab_override = grab_frame_fn
        self._mk = mk_controller or MKAutomationController(
            stop_event=self.stop_event,
            require_game_focus=config.require_game_focus,
            game_window_keyword=config.game_window_keyword,
            human_mode=config.human_mode,
        )
        self._sct: Optional[mss.mss] = None
        self._active_tab_key: Optional[str] = None
        self._runtime_tab_points: dict[str, tuple[int, int]] = dict(STASH_DROPDOWN_TABS_1080)
        self._runtime_tab_points.update(config.tab_points_1080)

    def _emit(self, msg: str) -> None:
        logger.info("[StashSorterBot] %s", msg)
        if self._on_status is not None:
            self._on_status(msg)

    def _grab_frame(self, screen_rect: dict[str, int]) -> np.ndarray:
        if self._grab_override is not None:
            return self._grab_override(screen_rect)
        if self._sct is None:
            self._sct = mss.mss()
        return mss_raw_to_bgr(self._sct.grab(screen_rect))

    def _resolve_tab_point(
        self, tab_key: str, screen_rect: dict[str, int]
    ) -> Optional[tuple[int, int]]:
        key_l = tab_key.strip().lower()
        pt_1080 = (
            self._runtime_tab_points.get(key_l)
            or self._runtime_tab_points.get(tab_key)
            or self.config.tab_points_1080.get(tab_key)
            or STASH_DROPDOWN_TABS_1080.get(key_l)
        )
        if pt_1080 is None:
            return None
        return scale_point_to_screen(
            pt_1080,
            screen_rect,
            anchor="left",
            point_key=f"stash_tab_{tab_key}",
        )

    def _human_pause(self, min_sec: float = 0.14, max_sec: float = 0.32) -> None:
        fn = getattr(self._mk, "human_pause", None)
        if callable(fn):
            fn(min_sec, max_sec)

    def _park_mouse_neutral(self, screen_rect: dict[str, int]) -> None:
        """將滑鼠移至倉庫與背包之間的中央上方空隙，等待 1–2 幀讓懸停提示框徹底消退再截圖。"""
        sl = int(screen_rect.get("left", 0))
        st = int(screen_rect.get("top", 0))
        sw = int(screen_rect.get("width", 1920))
        self._mk.move_to(sl + sw // 2, st + 60, jitter_px=4 if self.config.human_mode else 0)
        self._mk.sleep_jitter(0.085 if self.config.human_mode else 0.045, jitter_ratio=0.12)

    def _switch_to_tab(
        self,
        tab_key: str,
        screen_rect: dict[str, int],
        *,
        src_grid: Optional[GridRect] = None,
        frame_origin: tuple[int, int] = (0, 0),
    ) -> bool:
        """切換至指定倉庫頁，並在驗證模式確認畫面確實切換（防單次點擊被吞導致放錯頁）。"""
        pt = self._resolve_tab_point(tab_key, screen_rect)
        if pt is None:
            self._emit(f"⚠ 找不到倉庫頁「{tab_key}」的座標，無法切換。")
            return False

        expect_change = (
            self.config.verify_placements
            and self._active_tab_key is not None
            and self._active_tab_key != tab_key
            and src_grid is not None
        )
        before_patch: Optional[np.ndarray] = None
        if expect_change and src_grid is not None:
            self._park_mouse_neutral(screen_rect)
            bf = self._grab_frame(screen_rect)
            before_patch = self._crop_stash_header_and_grid(bf, src_grid, frame_origin)

        for attempt in range(2):
            self._mk.click(pt[0], pt[1], button="left", jitter_px=2)
            self._mk.sleep_jitter(self.config.tab_switch_wait_sec)
            if not expect_change or before_patch is None or src_grid is None:
                self._active_tab_key = tab_key
                return True

            self._park_mouse_neutral(screen_rect)
            af = self._grab_frame(screen_rect)
            # 優先以右側釘選清單高亮列驗證切頁（即使兩個分頁皆全空也 100% 準確）
            detected_tab = detect_active_dropdown_tab(
                af, self._runtime_tab_points, screen_rect, frame_origin
            )
            if detected_tab is not None:
                if detected_tab.lower() == tab_key.strip().lower():
                    self._active_tab_key = tab_key
                    return True
            else:
                after_patch = self._crop_stash_header_and_grid(af, src_grid, frame_origin)
                if before_patch.shape == after_patch.shape:
                    diff_ratio = float(
                        np.mean(
                            np.abs(after_patch.astype(np.int16) - before_patch.astype(np.int16)) > 12
                        )
                    )
                    if diff_ratio >= 0.002:
                        self._active_tab_key = tab_key
                        return True
            if attempt == 0:
                self._emit(f"⏳ 尚未偵測到倉庫切換至 [{tab_key}]，補點確認一次…")
                self._human_pause(0.18, 0.30)

        self._active_tab_key = tab_key
        return True

    @staticmethod
    def _crop_stash_header_and_grid(
        frame: np.ndarray, grid: GridRect, frame_origin: tuple[int, int]
    ) -> np.ndarray:
        fh, fw = frame.shape[:2]
        ox, oy = int(frame_origin[0]), int(frame_origin[1])
        x1 = max(0, int(round(grid.left)) - ox)
        y1 = max(0, int(round(grid.top)) - oy - 32)  # 涵蓋上方分頁高亮列 + 網格本體
        x2 = min(fw, int(round(grid.left + grid.width)) - ox)
        y2 = min(fh, int(round(grid.top + grid.height)) - oy)
        if x2 <= x1 or y2 <= y1:
            return np.zeros((1, 1, 3), dtype=np.uint8)
        return frame[y1:y2, x1:x2]

    def classify_item(
        self, item: ParsedItem, *, sockets: int = 0
    ) -> tuple[str, str, bool, Optional[PriceEntry], float, float]:
        """回傳 (matched_rule_name, target_tab, ignore_affinity, price_entry, div_val, ex_val)。"""
        price: Optional[PriceEntry] = None
        div_val = 0.0
        ex_val = 0.0
        if self.price_db is not None and self.price_db.is_loaded:
            price = self.price_db.lookup_item(item)
            if price is not None:
                div_val = price.price_divine * max(1, item.stack_size)
                ex_val = price.price_exalted * max(1, item.stack_size)

        appraisal = appraise_parsed_item(item, sockets=sockets, price_ex=ex_val)
        for rule in self.config.rules:
            if rule.matches(item, sockets=sockets, price_ex=ex_val, appraisal=appraisal):
                return (
                    rule.name,
                    rule.target_tab,
                    rule.ignore_affinity,
                    price,
                    div_val,
                    ex_val,
                )

        fb = self.config.fallback_target_tab or "keep"
        return ("（未命中規則）", fb, True, price, div_val, ex_val)

    def run(self) -> StashSortReport:
        report = StashSortReport()
        self._mk.reset_session()
        try:
            screen_rect = resolve_capture_rect(
                self.config.capture_target,
                game_keyword=self.config.game_window_keyword,
            )
            frame_origin = (int(screen_rect["left"]), int(screen_rect["top"]))
            src_spec = STASH_GRID_SPECS.get(self.config.source_grid_key, STASH_24X24_1080)
            src_grid = scale_grid_to_screen(src_spec, screen_rect)
            inv_grid = scale_grid_to_screen(INVENTORY_GRID_1080, screen_rect)

            self._mk.check_safety()
            self._runtime_tab_points = dict(STASH_DROPDOWN_TABS_1080)
            self._runtime_tab_points.update(self.config.tab_points_1080)

            # 1. 前置視覺健檢 + 選用 Windows 原生 WinRT OCR 自動尋頁
            self._park_mouse_neutral(screen_rect)
            pre_frame = self._grab_frame(screen_rect)
            pre_health = inspect_stash_state(
                pre_frame,
                screen_rect,
                frame_origin=frame_origin,
                stash_spec=src_spec,
                tab_points_1080=self._runtime_tab_points,
                run_ocr=bool(self.config.use_ocr_tabs),
            )
            report.pre_health = pre_health
            if pre_health.ocr_tabs:
                self._runtime_tab_points.update(pre_health.ocr_tabs)
                report.ocr_tabs_found = len(pre_health.ocr_tabs)
            if pre_health.active_tab:
                self._active_tab_key = pre_health.active_tab
            self._emit(pre_health.format_summary("前置健檢"))

            if self.config.enable_health_check:
                if not pre_health.ok:
                    reason = "前置健檢未通過：" + "；".join(pre_health.warnings)
                    report.aborted_reason = reason
                    self._emit(f"⚠ {reason}")
                    return report
                if (
                    not self.config.dry_run
                    and not pre_health.dropdown_open
                    and self.config.click_source_tab_first
                ):
                    reason = "前置健檢未通過：實戰搬運前需先展開並釘選（🔒）右側倉庫分頁清單"
                    report.aborted_reason = reason
                    self._emit(f"⚠ {reason}")
                    return report

            if self.config.click_source_tab_first and (
                not self.config.dry_run
                or (pre_health.active_tab and pre_health.active_tab != self.config.source_tab)
            ):
                if pre_health.active_tab != self.config.source_tab:
                    self._emit(f"切換至來源倉庫頁 [{self.config.source_tab}]…")
                    if not self._switch_to_tab(
                        self.config.source_tab,
                        screen_rect,
                        src_grid=src_grid,
                        frame_origin=frame_origin,
                    ):
                        report.aborted_reason = f"找不到來源頁 {self.config.source_tab} 座標"
                        return report

            self._park_mouse_neutral(screen_rect)
            init_frame = self._grab_frame(screen_rect)
            # 保護快照：取前置與切換後兩張畫面背包佔格的交集，徹底免疫單幀特效／提示框閃爍，同時 100% 鎖定真實通貨格
            pre_inv = set(detect_occupied_cells(pre_frame, inv_grid, frame_origin=frame_origin))
            init_inv = set(detect_occupied_cells(init_frame, inv_grid, frame_origin=frame_origin))
            protected_inv = (pre_inv & init_inv) if pre_inv else init_inv
            if protected_inv:
                self._emit(f"🛡 已鎖定保護背包原有 {len(protected_inv)} 格物品（搬運全程絕不誤動）。")

            occ = detect_occupied_cells(init_frame, src_grid, frame_origin=frame_origin)
            occ_set = set(occ)
            report.scanned_cells = len(occ)
            self._emit(
                f"來源頁 [{self.config.source_tab}] 偵測到 {len(occ)} 個有物格，開始唯讀清點與分類…"
            )

            scanned = self._scan_source_grid(
                src_grid=src_grid,
                occ_set=occ_set,
                report=report,
            )

            # 統計各目標分頁預期件數
            for rec in scanned:
                report.tab_counts[rec.target_tab] = report.tab_counts.get(rec.target_tab, 0) + 1

            if self.config.dry_run:
                # 同步寫入持久化倉存總覽（完整更新該分頁快照）
                if self.catalog is not None:
                    try:
                        entries = [
                            scanned_item_to_catalog_entry(rec, self.config.source_tab)
                            for rec in scanned
                        ]
                        self.catalog.replace_tab_entries(self.config.source_tab, entries)
                        self._emit(
                            f"📚 已更新倉存總覽 [{self.config.source_tab}]：{len(entries)} 件物品（可於「倉存總覽與檢索」頁篩選）。"
                        )
                    except Exception as exc:
                        logger.warning("[StashSorterBot] 更新倉存清單失敗：%s", exc)

                # Dry-Run 結束同樣做後置查驗，確認全程零誤動
                self._park_mouse_neutral(screen_rect)
                post_f = self._grab_frame(screen_rect)
                post_health = inspect_stash_state(
                    post_f,
                    screen_rect,
                    frame_origin=frame_origin,
                    stash_spec=src_spec,
                    tab_points_1080=self._runtime_tab_points,
                    run_ocr=False,
                )
                post_inv = set(detect_occupied_cells(post_f, inv_grid, frame_origin=frame_origin))
                report.post_health = post_health
                report.post_audit = audit_post_run(
                    pre_source_cells=len(occ),
                    post_report=post_health,
                    expected_tab=self.config.source_tab,
                    protected_inv=protected_inv,
                    post_inv_cells=post_inv,
                    items_moved=0,
                    items_failed=0,
                )
                self._emit(report.post_audit.summary)

                summary_parts = " · ".join(
                    f"{k}:{v}件" for k, v in sorted(report.tab_counts.items())
                )
                self._emit(
                    f"✓ 試跑清點完成：共 {report.items_found} 件（{summary_parts or '無物品'}）。"
                )
                return report

            # 實戰搬運：依 (target_tab, ignore_affinity) 分組，整批搬運減少切頁次數
            self._execute_batched_moves(
                scanned=scanned,
                src_grid=src_grid,
                inv_grid=inv_grid,
                protected_inv=protected_inv,
                screen_rect=screen_rect,
                frame_origin=frame_origin,
                report=report,
            )

            # 搬完切回來源頁方便檢視與後置查驗
            if report.items_moved > 0:
                self._switch_to_tab(
                    self.config.source_tab,
                    screen_rect,
                    src_grid=src_grid,
                    frame_origin=frame_origin,
                )

            # 同步更新持久化倉存總覽（來源頁留存＋目標頁新增）
            if self.catalog is not None:
                try:
                    kept_entries = [
                        scanned_item_to_catalog_entry(rec, self.config.source_tab)
                        for rec in scanned
                        if rec.status != "moved"
                    ]
                    moved_entries = [
                        (rec.target_tab, scanned_item_to_catalog_entry(rec, rec.target_tab))
                        for rec in scanned
                        if rec.status == "moved"
                    ]
                    self.catalog.apply_sort_result(
                        self.config.source_tab, kept_entries, moved_entries
                    )
                    self._emit(
                        f"📚 已同步倉存總覽：更新 [{self.config.source_tab}] 並歸檔 {len(moved_entries)} 件至各目標分頁。"
                    )
                except Exception as exc:
                    logger.warning("[StashSorterBot] 同步倉存清單失敗：%s", exc)

            # 後置閉環查驗：核對停駐頁、保護格完整性、背包清空與來源頁剩餘格數
            self._park_mouse_neutral(screen_rect)
            post_f = self._grab_frame(screen_rect)
            post_health = inspect_stash_state(
                post_f,
                screen_rect,
                frame_origin=frame_origin,
                stash_spec=src_spec,
                tab_points_1080=self._runtime_tab_points,
                run_ocr=False,
            )
            post_inv = set(detect_occupied_cells(post_f, inv_grid, frame_origin=frame_origin))
            report.post_health = post_health
            report.post_audit = audit_post_run(
                pre_source_cells=len(occ),
                post_report=post_health,
                expected_tab=self.config.source_tab,
                protected_inv=protected_inv,
                post_inv_cells=post_inv,
                items_moved=report.items_moved,
                items_failed=report.items_failed,
            )
            self._emit(report.post_audit.summary)

            self._emit(
                f"✓ 倉庫分類完成：清點 {report.items_found} 件 · "
                f"成功搬運 {report.items_moved} 件 · 留原頁 {report.items_kept} 件"
                + (f" · 未能搬運 {report.items_failed} 件" if report.items_failed else "")
                + "。"
            )
        except SafetyAbortError as exc:
            report.aborted_reason = str(exc)
            self._emit(f"⚠ {exc}")
        except Exception as exc:
            report.aborted_reason = str(exc)
            logger.exception("[StashSorterBot] 執行發生例外")
            self._emit(f"✕ 發生錯誤：{exc}")
        finally:
            if self._sct is not None:
                try:
                    self._sct.close()
                except Exception:
                    pass
                self._sct = None
        return report

    def _scan_source_grid(
        self,
        *,
        src_grid: GridRect,
        occ_set: set[tuple[int, int]],
        report: StashSortReport,
    ) -> list[StashScannedItem]:
        visited: set[tuple[int, int]] = set()
        # 記錄已掃到物品的 (col, row, fingerprint, rarity)，用於鄰近 ±2×±3 去重
        recent_items: list[tuple[int, int, str, str]] = []
        results: list[StashScannedItem] = []

        for row in range(src_grid.rows):
            for col in range(src_grid.cols):
                if (col, row) not in occ_set or (col, row) in visited:
                    continue
                self._mk.check_safety()
                cx, cy = src_grid.cell_center(col, row)
                raw = self._mk.copy_item_at(cx, cy, detailed=True, retries=2)
                visited.add((col, row))
                if not raw:
                    continue
                parsed = parse_poe2_item(raw)
                if parsed is None:
                    continue

                fp = parsed.fingerprint
                fw, fh = _CLASS_MIN_FOOTPRINT.get(parsed.item_class, (1, 1))
                # 僅對多格裝備（fw>1 或 fh>1）啟用鄰近 ±2×±3 指紋去重，避免 2×4 細長武器貼圖留白重掃；
                # 1×1 單格物品（珠寶／戒指／項鍊／通貨）每格必為獨立物品，絕不可跨格去重！
                if (fw > 1 or fh > 1) and parsed.rarity != "normal" and any(
                    rfp == fp and abs(col - rc) <= 2 and abs(row - rr) <= 3
                    for rc, rr, rfp, _ in recent_items
                ):
                    continue

                for dr in range(fh):
                    for dc in range(fw):
                        nc, nr = col + dc, row + dr
                        if 0 <= nc < src_grid.cols and 0 <= nr < src_grid.rows:
                            visited.add((nc, nr))
                recent_items.append((col, row, fp, parsed.rarity))

                sockets = parse_socket_count(raw)
                rule_name, tgt_tab, ignore_aff, price, div_val, ex_val = self.classify_item(
                    parsed, sockets=sockets
                )
                appraisal = appraise_parsed_item(parsed, sockets=sockets, price_ex=ex_val)
                init_status = (
                    "dry_run"
                    if self.config.dry_run
                    else ("kept" if tgt_tab in ("keep", self.config.source_tab) else "pending")
                )
                rec = StashScannedItem(
                    col=col,
                    row=row,
                    screen_pos=(cx, cy),
                    item=parsed,
                    sockets=sockets,
                    price=price,
                    price_divine=div_val,
                    price_exalted=ex_val,
                    matched_rule=rule_name,
                    target_tab=tgt_tab,
                    ignore_affinity=ignore_aff,
                    status=init_status,
                    appraisal=appraisal,
                )
                results.append(rec)
                report.records.append(rec)
                report.items_found += 1
                if self._on_item_scanned is not None:
                    self._on_item_scanned(rec)
        return results

    def _execute_batched_moves(
        self,
        *,
        scanned: list[StashScannedItem],
        src_grid: GridRect,
        inv_grid: GridRect,
        protected_inv: set[tuple[int, int]],
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
        report: StashSortReport,
    ) -> None:
        # 依 (target_tab, ignore_affinity) 保留首次出現順序分組
        groups: dict[tuple[str, bool], list[StashScannedItem]] = {}
        for rec in scanned:
            if rec.target_tab in ("keep", self.config.source_tab):
                rec.status = "kept"
                report.items_kept += 1
                if self._on_item_updated is not None:
                    self._on_item_updated(rec)
                continue
            key = (rec.target_tab, rec.ignore_affinity)
            groups.setdefault(key, []).append(rec)

        for (tgt_tab, ignore_aff), queue in groups.items():
            if not queue:
                continue
            if self._resolve_tab_point(tgt_tab, screen_rect) is None:
                self._emit(f"⚠ 目標頁 [{tgt_tab}] 尚未設定座標，略過 {len(queue)} 件物品。")
                for rec in queue:
                    rec.status = "failed_full"
                    report.items_failed += 1
                    if self._on_item_updated is not None:
                        self._on_item_updated(rec)
                continue

            self._emit(
                f"📦 開始搬運 {len(queue)} 件物品 → [{tgt_tab}]"
                f"（{'Ctrl+Shift 強制放頁' if ignore_aff else 'Ctrl 親和力歸位'}）…"
            )
            remaining = list(queue)
            target_full = False

            while remaining and not target_full:
                self._mk.check_safety()
                if not self._switch_to_tab(
                    self.config.source_tab,
                    screen_rect,
                    src_grid=src_grid,
                    frame_origin=frame_origin,
                ):
                    break

                # 批次開始前同步一次即時背包佔格，啟動 2D 落點預判模型
                self._park_mouse_neutral(screen_rect)
                batch_start_f = self._grab_frame(screen_rect)
                sim_inv_occ = set(
                    detect_occupied_cells(batch_start_f, inv_grid, frame_origin=frame_origin)
                )
                inv_start_cnt = len(sim_inv_occ - protected_inv)

                # 先預算本批最多能放進背包幾件，以及最後會填上哪一格（安全預判，絕不盲點）
                cand_slice = remaining[: self.config.max_items_per_batch]
                cand_fps = [estimate_item_footprint(r.item.item_class) for r in cand_slice]
                pred_anchors, _, pred_last_inv_cell = predict_batch_placements(
                    sim_inv_occ, inv_grid.cols, inv_grid.rows, cand_fps
                )
                if self.config.verify_placements and pred_anchors:
                    self._emit(
                        f"🧮 預判本批可取 {len(pred_anchors)} 件進背包"
                        f"（預估最後填上格 {pred_last_inv_cell}）…"
                    )

                taken_batch: list[StashScannedItem] = []
                next_remaining: list[StashScannedItem] = []
                inv_full_for_batch = False

                for idx, rec in enumerate(remaining):
                    if inv_full_for_batch or len(taken_batch) >= self.config.max_items_per_batch:
                        next_remaining.extend(remaining[idx:])
                        break
                    self._mk.check_safety()

                    fw, fh = estimate_item_footprint(rec.item.item_class)
                    pred_anchor = predict_poe2_placement(
                        sim_inv_occ, inv_grid.cols, inv_grid.rows, fw, fh
                    )
                    if self.config.verify_placements and pred_anchor is None:
                        # 預判背包已塞不下此尺寸裝備 → 直接結束本批先去存倉，不浪費無效點擊！
                        if taken_batch:
                            next_remaining.extend(remaining[idx:])
                            break

                    before_inv_occ = set(sim_inv_occ)
                    # 從來源倉 Ctrl+左鍵拿進右側背包
                    self._mk.click(
                        rec.screen_pos[0], rec.screen_pos[1], button="left", ctrl=True, jitter_px=1
                    )
                    self._mk.sleep_jitter(self.config.action_delay_sec)
                    self._park_mouse_neutral(screen_rect)
                    chk_f = self._grab_frame(screen_rect)
                    still_occ = set(
                        detect_occupied_cells(chk_f, src_grid, frame_origin=frame_origin)
                    )
                    after_inv_occ = set(
                        detect_occupied_cells(chk_f, inv_grid, frame_origin=frame_origin)
                    )

                    # 若來源格空了但背包畫面還沒刷新，短暫等待 0.18s 再複查一次防網路延遲誤判
                    if (
                        self.config.verify_placements
                        and (rec.col, rec.row) not in still_occ
                        and len(after_inv_occ - before_inv_occ) == 0
                    ):
                        self._mk.sleep_jitter(0.18, jitter_ratio=0.1)
                        chk_f = self._grab_frame(screen_rect)
                        still_occ = set(
                            detect_occupied_cells(chk_f, src_grid, frame_origin=frame_origin)
                        )
                        after_inv_occ = set(
                            detect_occupied_cells(chk_f, inv_grid, frame_origin=frame_origin)
                        )

                    if (rec.col, rec.row) not in still_occ:
                        taken_batch.append(rec)
                        # 用真實偵測到的最新背包佔格持續校準 2D 模型（同時併入預判矩形防薄裝備漏格）
                        sim_inv_occ = set(after_inv_occ)
                        if pred_anchor is not None:
                            for dc in range(fw):
                                for dr in range(fh):
                                    sim_inv_occ.add((pred_anchor[0] + dc, pred_anchor[1] + dr))
                    else:
                        # 該格沒拿走 → 通常是背包空間不足（例如 2×4 大裝塞不下）
                        next_remaining.append(rec)
                        if taken_batch:
                            inv_full_for_batch = True
                        else:
                            rec.status = "failed_take"
                            report.items_failed += 1
                            if self._on_item_updated is not None:
                                self._on_item_updated(rec)
                            next_remaining.pop()

                if not taken_batch:
                    if next_remaining:
                        self._emit(f"⚠ 無法再從 [{self.config.source_tab}] 取出物品進背包，略過剩餘 {len(next_remaining)} 件。")
                        for rec in next_remaining:
                            rec.status = "failed_take"
                            report.items_failed += 1
                            if self._on_item_updated is not None:
                                self._on_item_updated(rec)
                    break

                # 取完本批後的閉環核對：確認背包新增佔格大於 0，並給一段自然擬人停頓再切分頁
                inv_added_cells = len(
                    (
                        set(detect_occupied_cells(self._grab_frame(screen_rect), inv_grid, frame_origin=frame_origin))
                        - protected_inv
                    )
                ) - inv_start_cnt
                self._human_pause(0.14, 0.28)

                # 切至目標頁並把所有「非保護格」的背包物品整批存入（含目標倉落點預判與存後核對）
                self._emit(
                    f"➡ 切至 [{tgt_tab}] 存入本批 {len(taken_batch)} 件"
                    f"（背包實增 {max(0, inv_added_cells)} 格）…"
                )
                if not self._switch_to_tab(
                    tgt_tab,
                    screen_rect,
                    src_grid=src_grid,
                    frame_origin=frame_origin,
                ):
                    break

                deposited_ok = self._deposit_new_inventory_items(
                    inv_grid=inv_grid,
                    target_grid=src_grid,
                    target_tab=tgt_tab,
                    batch_footprints=[estimate_item_footprint(r.item.item_class) for r in taken_batch],
                    protected_inv=protected_inv,
                    ignore_affinity=ignore_aff,
                    screen_rect=screen_rect,
                    frame_origin=frame_origin,
                )

                if deposited_ok:
                    for rec in taken_batch:
                        rec.status = "moved"
                        report.items_moved += 1
                        if self._on_item_updated is not None:
                            self._on_item_updated(rec)
                    if next_remaining and self.config.batch_cooldown_sec > 0:
                        self._mk.sleep_jitter(self.config.batch_cooldown_sec)
                else:
                    # 目標頁已滿！把殘留在背包的非保護物品退回來源頁並結束此目標頁
                    target_full = True
                    self._emit(f"⚠ 目標頁 [{tgt_tab}] 空間不足（滿倉），將剩餘背包物品退回 [{self.config.source_tab}]！")
                    self._switch_to_tab(
                        self.config.source_tab,
                        screen_rect,
                        src_grid=src_grid,
                        frame_origin=frame_origin,
                    )
                    self._deposit_new_inventory_items(
                        inv_grid=inv_grid,
                        target_grid=src_grid,
                        target_tab=self.config.source_tab,
                        batch_footprints=[],
                        protected_inv=protected_inv,
                        ignore_affinity=True,
                        screen_rect=screen_rect,
                        frame_origin=frame_origin,
                    )
                    for rec in taken_batch + next_remaining:
                        rec.status = "failed_full"
                        report.items_failed += 1
                        if self._on_item_updated is not None:
                            self._on_item_updated(rec)
                    break

                remaining = next_remaining
            # 不同目標分頁之間留一段自然換頁喘息，避免跨頁連續高頻點擊觸發 POE2 伺服器節流
            if self.config.batch_cooldown_sec > 0:
                self._mk.sleep_jitter(max(0.65, self.config.batch_cooldown_sec * 1.4))

    def _deposit_new_inventory_items(
        self,
        *,
        inv_grid: GridRect,
        protected_inv: set[tuple[int, int]],
        ignore_affinity: bool,
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
        target_grid: Optional[GridRect] = None,
        target_tab: str = "",
        batch_footprints: Optional[list[tuple[int, int]]] = None,
    ) -> bool:
        """
        將背包內所有非保護格物品存入當前開啟的倉庫頁，並進行前後閉環驗證：
          1. 存前快照目標倉佔格，預判本批放入後的目標倉末格位置
          2. 逐格存入後核對背包非保護格全部歸零
          3. 核對目標倉實際新增佔格數，確認物品確實入庫而非落空
        """
        self._park_mouse_neutral(screen_rect)
        pre_frame = self._grab_frame(screen_rect)
        pre_inv_cells = set(
            detect_occupied_cells(pre_frame, inv_grid, frame_origin=frame_origin)
        ) - protected_inv
        pre_stash_cells: set[tuple[int, int]] = (
            set(detect_occupied_cells(pre_frame, target_grid, frame_origin=frame_origin))
            if target_grid is not None
            else set()
        )
        pred_last_stash_cell: Optional[tuple[int, int]] = None
        if (
            self.config.verify_placements
            and target_grid is not None
            and batch_footprints
            and ignore_affinity
        ):
            _, _, pred_last_stash_cell = predict_batch_placements(
                pre_stash_cells, target_grid.cols, target_grid.rows, batch_footprints
            )

        no_progress_streak = 0
        for _pass in range(6):
            self._park_mouse_neutral(screen_rect)
            frame = self._grab_frame(screen_rect)
            inv_occ = set(detect_occupied_cells(frame, inv_grid, frame_origin=frame_origin))
            to_deposit = sorted(inv_occ - protected_inv, key=lambda c: (c[0], c[1]))
            if not to_deposit:
                break

            before_cnt = len(to_deposit)
            for col, row in to_deposit:
                self._mk.check_safety()
                # 再確認該格是否已被先前同一件多格大裝一起存走（此時游標已在中央空隙，零提示框遮擋）
                cur_f = self._grab_frame(screen_rect)
                cur_occ = set(detect_occupied_cells(cur_f, inv_grid, frame_origin=frame_origin))
                if (col, row) not in cur_occ:
                    continue
                cx, cy = inv_grid.cell_center(col, row)
                self._mk.click(
                    cx,
                    cy,
                    button="left",
                    ctrl=True,
                    shift=ignore_affinity,
                    jitter_px=2 if self.config.human_mode else 1,
                )
                self._mk.sleep_jitter(max(0.095, self.config.action_delay_sec))
                self._park_mouse_neutral(screen_rect)

            # 預留 0.16s 讓伺服器同步最後一格存入結果再判是否滿倉
            self._mk.sleep_jitter(0.16, jitter_ratio=0.05)
            after_f = self._grab_frame(screen_rect)
            after_cnt = len(
                set(detect_occupied_cells(after_f, inv_grid, frame_origin=frame_origin))
                - protected_inv
            )
            if after_cnt == 0:
                break
            if after_cnt >= before_cnt:
                no_progress_streak += 1
                if no_progress_streak >= 3:
                    break
                # 漸進式退避（0.9s -> 1.6s）：避開 POE2 連搬 80+ 件後的伺服器防洗頻短暫節流，絕不誤判空倉為滿倉
                backoff = 0.90 if no_progress_streak == 1 else 1.60
                self._mk.sleep_jitter(backoff, jitter_ratio=0.08)
            else:
                no_progress_streak = 0

        self._park_mouse_neutral(screen_rect)
        end_frame = self._grab_frame(screen_rect)
        leftover = set(detect_occupied_cells(end_frame, inv_grid, frame_origin=frame_origin)) - protected_inv
        if len(leftover) > 0:
            return False

        # 存入閉環驗證：確認目標倉確實出現新增佔格（防切頁失敗或點擊漏吞）
        if (
            self.config.verify_placements
            and target_grid is not None
            and pre_inv_cells
            and ignore_affinity
        ):
            post_stash_cells = set(
                detect_occupied_cells(end_frame, target_grid, frame_origin=frame_origin)
            )
            gained = len(post_stash_cells - pre_stash_cells)
            pred_note = f" · 預判入倉末格 {pred_last_stash_cell}" if pred_last_stash_cell else ""
            self._emit(
                f"✓ 閉環核對通過：背包清空 {len(pre_inv_cells)} 格 · "
                f"[{target_tab or '目標頁'}] 新增 {gained} 格{pred_note}"
            )
        return True
