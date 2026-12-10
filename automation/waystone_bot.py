"""
automation/waystone_bot.py
POE2 換界石（Waystone）整頁掃描、危險詞篩選、自動 Ctrl+左鍵搬運分類與批次加工引擎。

支援來源網格（皆已由實機截圖精確校準）：
  - 右側背包 (12×5)
  - 一般倉庫 (12×12) / 四倍倉 (24×24) / 資料夾內普通倉 (12×12) / 換界石專用倉 (12×8)

三種模式：
  - scan_only   : 安全掃描預覽（Dry-Run），列出每顆換界石階級、怪群、掉落率、危險詞與分類統計
  - extract     : 將指定分類（例如全部「危險詞」或全部「高量刷圖」）自動 Ctrl+左鍵搬運出去
  - batch_craft : 在開啟通貨倉時，自動對右側背包內白／藍換界石批次上點金／富豪／選配崇高與瓦爾
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Optional

import mss
import numpy as np

from core.display_utils import resolve_capture_rect
from core.grid_layout import (
    CURRENCY_TAB_SLOTS_1080,
    INVENTORY_GRID_1080,
    STASH_12X12_1080,
    STASH_24X24_1080,
    STASH_FOLDER_12X12_1080,
    WAYSTONE_TAB_12X8_1080,
    GridSpec,
    detect_occupied_cells,
    scale_grid_to_screen,
    scale_point_to_screen,
)
from core.item_parser import ParsedItem, parse_poe2_item
from core.mk_automation import MKAutomationController, SafetyAbortError

logger = logging.getLogger(__name__)

WAYSTONE_GRID_SPECS: dict[str, tuple[str, GridSpec]] = {
    "inventory_12x5": ("右側背包（12×5）", INVENTORY_GRID_1080),
    "stash_folder_12x12": ("資料夾內倉庫（12×12，如 WayStones 子頁）", STASH_FOLDER_12X12_1080),
    "stash_12x12": ("左側一般倉（12×12）", STASH_12X12_1080),
    "stash_24x24": ("左側四倍倉（24×24）", STASH_24X24_1080),
    "waystone_tab_12x8": ("換界石專用倉（12×8）", WAYSTONE_TAB_12X8_1080),
}

WAYSTONE_MODE_LABELS: dict[str, str] = {
    "scan_only": "安全掃描分類預覽（Dry-Run，不點擊搬運或消耗通貨）",
    "extract": "自動 Ctrl+左鍵搬運指定分類（將目標分類移至另一側）",
    "batch_craft": "背包批次加工（開啟左側通貨倉，自動上點金／富豪／選配崇高與瓦爾）",
}

WAYSTONE_CATEGORY_LABELS: dict[str, str] = {
    "farm_juice": "💎 高量優質刷圖",
    "ready_vaal": "🟣 安全待瓦爾",
    "safe_normal": "✓ 一般安全圖",
    "needs_craft": "⚪ 白／藍待加工",
    "danger": "☣ 危險詞／回收",
    "low_tier": "⬇ 低階略過",
}

DEFAULT_DANGER_MODS: tuple[str, ...] = (
    "點燃地面",
    "更少冷卻時間恢復率",
    "玩家獲得的藥劑充能",
    "無法回復",
    "元素要害",
    "時間鎖鏈",
)


@dataclass
class WaystoneBotConfig:
    """換界石掃描、分類與批次加工參數。"""

    source_grid: str = "inventory_12x5"
    mode: str = "scan_only"                 # scan_only | extract | batch_craft
    extract_categories: tuple[str, ...] = ("danger",)
    min_tier: int = 15
    min_pack_size_pct: float = 20.0
    min_rarity_pct: float = 0.0
    min_drop_pct: float = 80.0
    danger_mods: tuple[str, ...] = DEFAULT_DANGER_MODS
    # batch_craft 選項
    craft_exalt_to_6: bool = False          # 安全黃圖未滿 6 詞時自動補崇高
    craft_vaal_safe: bool = False           # 安全達標未腐化黃圖自動點瓦爾寶珠
    max_orbs: int = 30
    capture_target: str = "auto"
    game_window_keyword: str = "Path of Exile"
    require_game_focus: bool = True
    failsafe_move_px: float = 40.0
    scan_delay_sec: float = 0.03
    action_delay_sec: float = 0.11


@dataclass(frozen=True)
class WaystoneRecord:
    """單顆換界石掃描與處理紀錄。"""

    col: int
    row: int
    item: ParsedItem
    category: str       # farm_juice | ready_vaal | safe_normal | needs_craft | danger | low_tier
    reason: str
    action_taken: str = "scanned"  # scanned | extracted | crafted


@dataclass
class WaystoneRunReport:
    """整頁換界石處理摘要。"""

    scanned_count: int = 0
    extracted_count: int = 0
    orbs_used: int = 0
    category_counts: dict[str, int] = field(default_factory=dict)
    aborted_reason: str = ""
    records: list[WaystoneRecord] = field(default_factory=list)


def _grab_rect_bgr(rect: dict[str, int]) -> np.ndarray:
    with mss.mss() as sct:
        raw = sct.grab(rect)
        return np.ascontiguousarray(np.array(raw)[:, :, :3])


def is_waystone_item(item: ParsedItem) -> bool:
    cls_l = item.item_class.lower()
    if "換界石" in item.item_class or "waystone" in cls_l:
        return True
    return item.waystone_tier is not None


def classify_waystone(
    item: ParsedItem, config: WaystoneBotConfig
) -> tuple[str, str]:
    """
    對單顆換界石進行分類：(category, reason)。
    """
    tier = item.waystone_tier or 0
    if tier < int(config.min_tier):
        return ("low_tier", f"T{tier} 低於門檻 T{config.min_tier}")

    # 1. 檢查危險詞黑名單
    for bad in config.danger_mods:
        tok = bad.strip().lower()
        if not tok:
            continue
        for m in item.mods:
            if tok in m.text.lower():
                return ("danger", f"命中危險詞：{bad.strip()}")

    # 2. 未腐化白／藍圖歸類為待加工
    if not item.corrupted and item.rarity in ("normal", "magic"):
        return ("needs_craft", f"T{tier} {item.rarity_raw or item.rarity}待點通貨")

    # 3. 高收益刷圖判斷（同時滿足怪群、稀有度與掉落率門檻）
    meets_juice = (
        item.pack_size_pct >= float(config.min_pack_size_pct)
        and item.item_rarity_pct >= float(config.min_rarity_pct)
        and item.waystone_drop_pct >= float(config.min_drop_pct)
    )
    if meets_juice:
        return (
            "farm_juice",
            f"T{tier} 怪群+{item.pack_size_pct:.0f}% 稀有+{item.item_rarity_pct:.0f}% 掉落+{item.waystone_drop_pct:.0f}%",
        )

    if not item.corrupted:
        return ("ready_vaal", f"T{tier} 安全未腐化（可瓦爾衝高量／T16）")

    return ("safe_normal", f"T{tier} 安全圖（怪群+{item.pack_size_pct:.0f}%）")


class WaystoneBot:
    """POE2 換界石整頁掃描、搬運分類與批次加工控制器。"""

    def __init__(
        self,
        *,
        config: WaystoneBotConfig,
        stop_event: Optional[threading.Event] = None,
        on_status: Optional[Callable[[str], None]] = None,
        on_record: Optional[Callable[[WaystoneRecord], None]] = None,
        grab_frame_fn: Optional[Callable[[dict[str, int]], np.ndarray]] = None,
        mk_controller: Optional[MKAutomationController] = None,
    ) -> None:
        self.config = config
        self.stop_event = stop_event or threading.Event()
        self._on_status = on_status
        self._on_record = on_record
        self._grab_frame = grab_frame_fn or _grab_rect_bgr
        self._mk = mk_controller or MKAutomationController(
            stop_event=self.stop_event,
            require_game_focus=config.require_game_focus,
            game_window_keyword=config.game_window_keyword,
            failsafe_move_px=config.failsafe_move_px,
        )

    def _emit(self, msg: str) -> None:
        if self._on_status is not None:
            self._on_status(msg)

    def run(self) -> WaystoneRunReport:
        report = WaystoneRunReport()
        counts: Counter[str] = Counter()
        self._mk.reset_session()

        # batch_craft 必須掃描右側背包（左側固定是通貨倉）
        grid_key = (
            "inventory_12x5"
            if self.config.mode == "batch_craft"
            else self.config.source_grid
        )
        _, spec = WAYSTONE_GRID_SPECS.get(grid_key, ("右側背包（12×5）", INVENTORY_GRID_1080))

        screen_rect = resolve_capture_rect(
            self.config.capture_target,
            game_keyword=self.config.game_window_keyword,
        )
        grid = scale_grid_to_screen(spec, screen_rect)
        frame_origin = (int(screen_rect["left"]), int(screen_rect["top"]))

        try:
            self._mk.check_safety()
            self._emit("正在掃描換界石網格有物格…")
            frame = self._grab_frame(screen_rect)
            occupied = detect_occupied_cells(frame, grid, frame_origin=frame_origin)
            if not occupied:
                self._emit("未偵測到任何物品格。")
                return report

            self._emit(f"偵測到 {len(occupied)} 個有物格，逐格讀取換界石資料…")
            for col, row in occupied:
                self._mk.check_safety()
                cx, cy = grid.cell_center(col, row)
                raw = self._mk.copy_item_at(cx, cy, detailed=True, retries=2)
                self._mk.sleep_jitter(self.config.scan_delay_sec)
                if not raw:
                    continue
                item = parse_poe2_item(raw)
                if item is None or not is_waystone_item(item):
                    continue

                report.scanned_count += 1
                cat, reason = classify_waystone(item, self.config)
                action_taken = "scanned"

                if self.config.mode == "extract" and cat in self.config.extract_categories:
                    self._emit(f"Ctrl+左鍵搬運 ({col},{row})：{WAYSTONE_CATEGORY_LABELS.get(cat, cat)}")
                    self._mk.click(cx, cy, button="left", ctrl=True)
                    self._mk.sleep_jitter(self.config.action_delay_sec)
                    report.extracted_count += 1
                    action_taken = "extracted"
                elif self.config.mode == "batch_craft":
                    item, cat, reason, crafted = self._craft_single_waystone(
                        item,
                        cat,
                        reason,
                        pos=(cx, cy),
                        screen_rect=screen_rect,
                        report=report,
                    )
                    if crafted:
                        action_taken = "crafted"

                counts[cat] += 1
                rec = WaystoneRecord(
                    col=col,
                    row=row,
                    item=item,
                    category=cat,
                    reason=reason,
                    action_taken=action_taken,
                )
                report.records.append(rec)
                if self._on_record is not None:
                    self._on_record(rec)

            report.category_counts = dict(counts)
            self._emit(
                f"✓ 完成：掃描 {report.scanned_count} 顆換界石 · "
                f"搬運 {report.extracted_count} · 消耗通貨 {report.orbs_used} 顆。"
            )
        except SafetyAbortError as exc:
            report.aborted_reason = str(exc)
            report.category_counts = dict(counts)
            self._emit(f"⚠ {exc}")
        except Exception as exc:
            report.aborted_reason = str(exc)
            report.category_counts = dict(counts)
            logger.exception("[WaystoneBot] 執行發生例外")
            self._emit(f"✕ 發生錯誤：{exc}")

        return report

    def _apply_orb(
        self,
        orb_key: str,
        pos: tuple[int, int],
        screen_rect: dict[str, int],
        report: WaystoneRunReport,
    ) -> Optional[ParsedItem]:
        if report.orbs_used >= max(1, int(self.config.max_orbs)):
            return None
        orb_pt = scale_point_to_screen(
            CURRENCY_TAB_SLOTS_1080[orb_key], screen_rect, anchor="left"
        )
        self._mk.click(orb_pt[0], orb_pt[1], button="right")
        self._mk.sleep_jitter(self.config.action_delay_sec)
        self._mk.click(pos[0], pos[1], button="left")
        self._mk.sleep_jitter(self.config.action_delay_sec)
        report.orbs_used += 1
        raw = self._mk.copy_item_at(pos[0], pos[1], detailed=True, retries=2)
        return parse_poe2_item(raw) if raw else None

    def _craft_single_waystone(
        self,
        item: ParsedItem,
        cat: str,
        reason: str,
        *,
        pos: tuple[int, int],
        screen_rect: dict[str, int],
        report: WaystoneRunReport,
    ) -> tuple[ParsedItem, str, str, bool]:
        """對單顆背包內未腐化換界石依設定批次點金／富豪／補崇高／選配瓦爾。"""
        if item.corrupted or cat in ("low_tier", "danger"):
            return (item, cat, reason, False)

        crafted = False
        cur = item
        if cur.rarity == "normal":
            nxt = self._apply_orb("alchemy", pos, screen_rect, report)
            if nxt is not None:
                cur = nxt
                crafted = True
        elif cur.rarity == "magic":
            nxt = self._apply_orb("regal_1", pos, screen_rect, report)
            if nxt is not None:
                cur = nxt
                crafted = True

        cat, reason = classify_waystone(cur, self.config)
        if cat == "danger" or cur.corrupted:
            return (cur, cat, reason, crafted)

        # 選配：安全稀有換界石補崇高至 6 詞
        if self.config.craft_exalt_to_6 and cur.rarity == "rare":
            for _ in range(4):
                if report.orbs_used >= int(self.config.max_orbs):
                    break
                open_cnt = (
                    (cur.open_prefixes + cur.open_suffixes)
                    if cur.has_detailed_tiers
                    else max(0, 6 - len(cur.mods))
                )
                if open_cnt <= 0:
                    break
                nxt = self._apply_orb("exalted_1", pos, screen_rect, report)
                if nxt is None or nxt.fingerprint == cur.fingerprint:
                    break
                cur = nxt
                crafted = True
                cat, reason = classify_waystone(cur, self.config)
                if cat == "danger":
                    return (cur, cat, reason, crafted)

        # 選配：安全未腐化達標換界石點瓦爾寶珠衝 T16
        if (
            self.config.craft_vaal_safe
            and not cur.corrupted
            and cat in ("farm_juice", "ready_vaal", "safe_normal")
            and report.orbs_used < int(self.config.max_orbs)
        ):
            nxt = self._apply_orb("vaal", pos, screen_rect, report)
            if nxt is not None:
                cur = nxt
                crafted = True
                cat, reason = classify_waystone(cur, self.config)

        return (cur, cat, reason, crafted)
