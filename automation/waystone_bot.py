"""
automation/waystone_bot.py
POE2 換界石（Waystone）全自動製作流水線、評分分類與搬運引擎。

五種模式：
  - pipeline_simple   : 🚀 全自動簡易流水線（地圖倉取非腐化 T15 → 通貨倉 Shift 連點滿 6 詞 → 瓦爾 → 評分 → Ctrl+Shift+左鍵分類放入 WayStones 子頁 1～6）
  - pipeline_advanced : ✨ 全自動高級定向流水線（取 20 顆 → 滿 6 詞 → 祭祀倉取開混沌預兆 → 混沌×1 → 瓦爾 → 評分 → 分類放入 WayStones 子頁 1～6 → 歸還剩餘預兆）
  - scan_only         : 安全掃描評分預覽（Dry-Run，不消耗通貨、不搬運）
  - extract           : 將指定分類自動 Ctrl+左鍵搬運出去
  - batch_craft       : 僅針對背包現有換界石進行單頁批次點金／富豪／崇高／瓦爾
"""

from __future__ import annotations

import logging
import math
import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

from core.display_utils import resolve_capture_rect
from core.screen_capture import grab_rect_bgr_fast
from core.grid_layout import (
    CURRENCY_TAB_SLOTS_1080,
    INVENTORY_GRID_1080,
    RITUAL_STASH_OMEN_SLOTS_1080,
    STASH_12X12_1080,
    STASH_24X24_1080,
    STASH_DROPDOWN_TABS_1080,
    STASH_FOLDER_12X12_1080,
    WAYSTONE_FOLDER_SUBTABS_1080,
    WAYSTONE_MAP_SUBTABS_1080,
    WAYSTONE_TAB_12X8_1080,
    WAYSTONE_TIER_SLOTS_1080,
    GridSpec,
    detect_occupied_cells,
    scale_grid_to_screen,
    scale_point_to_screen,
)
from core.item_parser import ModCondition, ParsedItem, parse_poe2_item
from core.mk_automation import MKAutomationController, SafetyAbortError
from core.waystone_scoring import (
    DEFAULT_SCORING_DANGER_MODS,
    WAYSTONE_CHAOS_OMENS,
    WaystoneScoringProfile,
    match_waystone_omen_key,
    score_and_route_waystone,
)

logger = logging.getLogger(__name__)

WAYSTONE_GRID_SPECS: dict[str, tuple[str, GridSpec]] = {
    "inventory_12x5": ("右側背包（12×5）", INVENTORY_GRID_1080),
    "stash_folder_12x12": ("資料夾內倉庫（12×12，如 WayStones 子頁）", STASH_FOLDER_12X12_1080),
    "stash_12x12": ("左側一般倉（12×12）", STASH_12X12_1080),
    "stash_24x24": ("左側四倍倉（24×24）", STASH_24X24_1080),
    "waystone_tab_12x8": ("換界石專用倉（12×8）", WAYSTONE_TAB_12X8_1080),
}

WAYSTONE_MODE_LABELS: dict[str, str] = {
    "pipeline_simple": "🚀 流水線 · 簡易製作（取 T15 → 滿 6 詞 → 瓦爾 → 評分分頁放資料夾）",
    "pipeline_advanced": "✨ 流水線 · 高級定向（取 T15 → 滿 6 詞 → 開混沌預兆 → 混沌×1 → 瓦爾 → 分頁）",
    "scan_only": "🔍 安全掃描評分預覽（Dry-Run，只讀分數與預計分頁，不點擊搬運或耗通貨）",
    "extract": "📦 自動 Ctrl+左鍵搬運指定分類（將目標分類移至另一側）",
    "batch_craft": "⚒ 僅加工背包現有換界石（不切換倉庫頁）",
}

WAYSTONE_CATEGORY_LABELS: dict[str, str] = {
    "farm_juice": "💎 高量優質刷圖",
    "ready_vaal": "🟣 安全待瓦爾",
    "safe_normal": "✓ 一般安全圖",
    "needs_craft": "⚪ 白／藍待加工",
    "danger": "☣ 危險詞／回收",
    "low_tier": "⬇ 低階略過",
}

DEFAULT_DANGER_MODS: tuple[str, ...] = DEFAULT_SCORING_DANGER_MODS

_OMEN_KEY_TO_ZH: dict[str, str] = {k: zh for k, zh, _ in WAYSTONE_CHAOS_OMENS}


@dataclass
class WaystoneBotConfig:
    """換界石掃描、分類與全自動 5 階段製作流水線參數。"""

    source_grid: str = "inventory_12x5"
    mode: str = "scan_only"                 # pipeline_simple | pipeline_advanced | scan_only | extract | batch_craft
    extract_categories: tuple[str, ...] = ("danger",)
    min_tier: int = 15
    min_pack_size_pct: float = 20.0
    min_rarity_pct: float = 0.0
    min_drop_pct: float = 80.0
    danger_mods: tuple[str, ...] = DEFAULT_DANGER_MODS
    # 舊版 batch_craft 選項
    craft_exalt_to_6: bool = False
    craft_vaal_safe: bool = False
    max_orbs: int = 30
    # 全自動 5 階段流水線參數
    batch_count: int = 30                   # 簡易預設 30、高級預設 20
    source_tier: int = 15                   # 從地圖倉哪一階取圖（預設 T15）
    selected_omens: tuple[str, ...] = ()    # 高級模式要開啟的混沌預兆 key 清單
    pipeline_vaal: bool = True              # 製作最後是否全批上瓦爾寶珠
    pipeline_auto_sort: bool = True         # 第 5 階段是否自動 Ctrl+Shift+左鍵放入 WayStones 子頁 1～6
    exalted_orb_key: str = "exalted_1"      # exalted_1 | exalted_2 | exalted_3
    chaos_orb_key: str = "chaos_1"          # chaos_1 | chaos_2 | chaos_3
    stash_tabs_1080: dict[str, tuple[int, int]] = field(
        default_factory=lambda: dict(STASH_DROPDOWN_TABS_1080)
    )
    scoring_profile: WaystoneScoringProfile = field(default_factory=WaystoneScoringProfile)
    # 畫面與安全閥
    capture_target: str = "auto"
    game_window_keyword: str = "Path of Exile"
    require_game_focus: bool = True
    failsafe_move_px: float = 40.0
    scan_delay_sec: float = 0.03
    action_delay_sec: float = 0.10
    tab_switch_delay_sec: float = 0.26


@dataclass(frozen=True)
class WaystoneRecord:
    """單顆換界石掃描、評分與處理紀錄。"""

    col: int
    row: int
    item: ParsedItem
    category: str       # farm_juice | ready_vaal | safe_normal | needs_craft | danger | low_tier
    reason: str
    action_taken: str = "scanned"  # scanned | extracted | crafted | sorted
    score: float = 0.0
    target_subtab: Optional[int] = None
    bucket_label: str = ""


@dataclass
class WaystoneRunReport:
    """換界石作業摘要。"""

    scanned_count: int = 0
    pulled_count: int = 0
    extracted_count: int = 0
    sorted_count: int = 0
    orbs_used: int = 0
    omens_used: int = 0
    category_counts: dict[str, int] = field(default_factory=dict)
    subtab_counts: dict[int, int] = field(default_factory=dict)
    aborted_reason: str = ""
    records: list[WaystoneRecord] = field(default_factory=list)


def _grab_rect_bgr(rect: dict[str, int]) -> np.ndarray:
    return grab_rect_bgr_fast(rect)


def is_waystone_item(item: ParsedItem) -> bool:
    cls_l = item.item_class.lower()
    if "換界石" in item.item_class or "waystone" in cls_l:
        return True
    return item.waystone_tier is not None


def classify_waystone(
    item: ParsedItem, config: WaystoneBotConfig
) -> tuple[str, str]:
    """
    對單顆換界石進行基礎分類：(category, reason)。
    """
    tier = item.waystone_tier or 0
    if tier < int(config.min_tier):
        return ("low_tier", f"T{tier} 低於門檻 T{config.min_tier}")

    # 1. 檢查危險詞黑名單（支援手動子字串與 GGG 官方 '#' 詞綴模板）
    for bad in config.danger_mods:
        tok = bad.strip()
        if not tok:
            continue
        cond = ModCondition(pattern=tok)
        for m in item.mods:
            if cond.matches(m):
                return ("danger", f"命中危險詞：{tok}")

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


def _needed_exalts(item: ParsedItem) -> int:
    if item.corrupted or item.rarity != "rare":
        return 0
    if item.has_detailed_tiers:
        return max(0, item.open_prefixes + item.open_suffixes)
    return max(0, 6 - len(item.mods))


class WaystoneBot:
    """POE2 換界石整頁掃描、搬運分類與全自動 5 階段製作流水線控制器。"""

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
        if self.config.mode in ("pipeline_simple", "pipeline_advanced"):
            return self._run_pipeline()
        return self._run_single_grid()

    # ── 單頁掃描／搬運／原地加工模式 ──────────────────────────────────────

    def _run_single_grid(self) -> WaystoneRunReport:
        report = WaystoneRunReport()
        counts: Counter[str] = Counter()
        subtab_counts: Counter[int] = Counter()
        self._mk.reset_session()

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

            self._emit(f"偵測到 {len(occupied)} 個有物格，逐格讀取換界石資料與計算評分…")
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

                sres = score_and_route_waystone(item, self.config.scoring_profile)
                if sres.is_danger:
                    cat = "danger"
                    reason = f"命中危險詞：{sres.matched_danger_mod}"
                elif self.config.mode == "scan_only":
                    tab_txt = f"→ 資料夾 #{sres.target_subtab}（{sres.bucket_label}）" if sres.target_subtab else sres.bucket_label
                    reason = f"評分 {sres.total_score:.1f} {tab_txt}"
                if sres.target_subtab is not None:
                    subtab_counts[sres.target_subtab] += 1

                counts[cat] += 1
                rec = WaystoneRecord(
                    col=col,
                    row=row,
                    item=item,
                    category=cat,
                    reason=reason,
                    action_taken=action_taken,
                    score=sres.total_score,
                    target_subtab=sres.target_subtab,
                    bucket_label=sres.bucket_label,
                )
                report.records.append(rec)
                if self._on_record is not None:
                    self._on_record(rec)

            report.category_counts = dict(counts)
            report.subtab_counts = dict(subtab_counts)
            self._emit(
                f"✓ 完成：掃描 {report.scanned_count} 顆換界石 · "
                f"搬運 {report.extracted_count} · 消耗通貨 {report.orbs_used} 顆。"
            )
        except SafetyAbortError as exc:
            report.aborted_reason = str(exc)
            report.category_counts = dict(counts)
            report.subtab_counts = dict(subtab_counts)
            self._emit(f"⚠ {exc}")
        except Exception as exc:
            report.aborted_reason = str(exc)
            report.category_counts = dict(counts)
            report.subtab_counts = dict(subtab_counts)
            logger.exception("[WaystoneBot] 執行發生例外")
            self._emit(f"✕ 發生錯誤：{exc}")

        return report

    # ── 5 階段全自動製作與分類流水線（簡易 / 高級定向）──────────────────────

    def _click_stash_tab(self, tab_key: str, screen_rect: dict[str, int]) -> None:
        pt_1080 = self.config.stash_tabs_1080.get(tab_key) or STASH_DROPDOWN_TABS_1080[tab_key]
        pt = scale_point_to_screen(pt_1080, screen_rect, anchor="left")
        self._mk.click(pt[0], pt[1], button="left")
        self._mk.sleep_jitter(self.config.tab_switch_delay_sec)

    def _run_pipeline(self) -> WaystoneRunReport:
        report = WaystoneRunReport()
        counts: Counter[str] = Counter()
        subtab_counts: Counter[int] = Counter()
        self._mk.reset_session()

        is_advanced = self.config.mode == "pipeline_advanced"
        target_batch = max(1, min(50, int(self.config.batch_count)))
        screen_rect = resolve_capture_rect(
            self.config.capture_target,
            game_keyword=self.config.game_window_keyword,
        )
        frame_origin = (int(screen_rect["left"]), int(screen_rect["top"]))
        inv_grid = scale_grid_to_screen(INVENTORY_GRID_1080, screen_rect)
        ws_tab_grid = scale_grid_to_screen(WAYSTONE_TAB_12X8_1080, screen_rect)

        omen_cells_to_return: list[tuple[int, int]] = []

        try:
            self._mk.check_safety()
            # 紀錄執行前背包原本就有的物品格（絕不誤觸玩家既有物品）
            init_frame = self._grab_frame(screen_rect)
            initial_inv = set(detect_occupied_cells(init_frame, inv_grid, frame_origin=frame_origin))
            free_slots = (INVENTORY_GRID_1080.cols * INVENTORY_GRID_1080.rows) - len(initial_inv)
            omen_reserve = (
                len(self.config.selected_omens) * max(1, math.ceil(target_batch / 10))
                if is_advanced
                else 0
            )
            if free_slots < target_batch + omen_reserve:
                needed = target_batch + omen_reserve
                report.aborted_reason = (
                    f"背包空格不足（目前剩 {free_slots} 格，本批換界石+預兆需 {needed} 格），已安全中止。"
                )
                self._emit(f"⚠ {report.aborted_reason}")
                return report

            # ══ Stage 1：從地圖倉 > T15 取非腐化換界石至背包 ═════════════════
            tier = max(1, min(16, int(self.config.source_tier)))
            self._emit(f"[1/5] 切換至地圖倉 T{tier}，抓取 {target_batch} 顆未腐化換界石…")
            self._click_stash_tab("waystone_map", screen_rect)
            tier_pt = scale_point_to_screen(WAYSTONE_TIER_SLOTS_1080[tier], screen_rect, anchor="left")
            self._mk.click(tier_pt[0], tier_pt[1], button="left")
            self._mk.sleep_jitter(self.config.tab_switch_delay_sec)

            pulled = 0
            for sub_idx, sub_pt_1080 in enumerate(WAYSTONE_MAP_SUBTABS_1080, start=1):
                if pulled >= target_batch:
                    break
                sub_pt = scale_point_to_screen(sub_pt_1080, screen_rect, anchor="left")
                self._mk.click(sub_pt[0], sub_pt[1], button="left")
                self._mk.sleep_jitter(0.18)

                frame = self._grab_frame(screen_rect)
                occ = detect_occupied_cells(frame, ws_tab_grid, frame_origin=frame_origin)
                if not occ:
                    continue
                for col, row in occ:
                    if pulled >= target_batch:
                        break
                    self._mk.check_safety()
                    cx, cy = ws_tab_grid.cell_center(col, row)
                    raw = self._mk.copy_item_at(cx, cy, detailed=False, retries=2)
                    self._mk.sleep_jitter(self.config.scan_delay_sec)
                    if not raw:
                        continue
                    it = parse_poe2_item(raw)
                    if it is None or not is_waystone_item(it) or it.corrupted:
                        continue
                    self._mk.click(cx, cy, button="left", ctrl=True)
                    self._mk.sleep_jitter(self.config.action_delay_sec)
                    pulled += 1
                    report.pulled_count = pulled
                if pulled < target_batch:
                    self._emit(f"[1/5] 子頁 {sub_idx} 完成，目前已取 {pulled}/{target_batch} 顆…")

            if pulled == 0:
                report.aborted_reason = f"地圖倉 T{tier} 未找到任何未腐化換界石。"
                self._emit(f"⚠ {report.aborted_reason}")
                return report

            # 掃描背包中剛剛拿進來的換界石格位
            after_pull_frame = self._grab_frame(screen_rect)
            new_cells = [
                c
                for c in detect_occupied_cells(after_pull_frame, inv_grid, frame_origin=frame_origin)
                if c not in initial_inv
            ]
            batch_items: dict[tuple[int, int], ParsedItem] = {}
            for cell in new_cells:
                self._mk.check_safety()
                cx, cy = inv_grid.cell_center(*cell)
                raw = self._mk.copy_item_at(cx, cy, detailed=True, retries=2)
                self._mk.sleep_jitter(self.config.scan_delay_sec)
                if not raw:
                    continue
                it = parse_poe2_item(raw)
                if it is not None and is_waystone_item(it) and not it.corrupted:
                    batch_items[cell] = it

            batch_cells = list(batch_items.keys())
            if not batch_cells:
                report.aborted_reason = "背包未偵測到新取出的換界石，已安全中止。"
                self._emit(f"⚠ {report.aborted_reason}")
                return report

            # ══ Stage 2：通貨倉 Shift 連點 → 全批升稀有並點滿 6 詞 ══════════
            self._emit(f"[2/5] 切換至通貨倉，對 {len(batch_cells)} 顆換界石 Shift 連點補滿 6 詞…")
            self._click_stash_tab("currency", screen_rect)

            normal_targets = [
                inv_grid.cell_center(*c) for c, it in batch_items.items() if it.rarity == "normal"
            ]
            if normal_targets:
                alch_pt = scale_point_to_screen(
                    CURRENCY_TAB_SLOTS_1080["alchemy"], screen_rect, anchor="left"
                )
                self._emit(f"[2/5] 點金石 Shift 連點 {len(normal_targets)} 顆白圖…")
                report.orbs_used += self._mk.shift_click_sequence(
                    alch_pt, normal_targets, delay_sec=self.config.action_delay_sec
                )

            magic_targets = [
                inv_grid.cell_center(*c) for c, it in batch_items.items() if it.rarity == "magic"
            ]
            if magic_targets:
                regal_pt = scale_point_to_screen(
                    CURRENCY_TAB_SLOTS_1080["regal_1"], screen_rect, anchor="left"
                )
                self._emit(f"[2/5] 富豪石 Shift 連點 {len(magic_targets)} 顆藍圖…")
                report.orbs_used += self._mk.shift_click_sequence(
                    regal_pt, magic_targets, delay_sec=self.config.action_delay_sec
                )

            # 增量重掃崇高補滿 6 詞：第 1 輪已滿 6 詞的換界石直接標記完成，後續只重讀未滿格
            ex_key = self.config.exalted_orb_key if self.config.exalted_orb_key in CURRENCY_TAB_SLOTS_1080 else "exalted_1"
            exalt_pt = scale_point_to_screen(CURRENCY_TAB_SLOTS_1080[ex_key], screen_rect, anchor="left")
            prev_fps: dict[tuple[int, int], str] = {}
            pending_exalt_cells = list(batch_cells)
            for round_idx in range(1, 5):
                if not pending_exalt_cells:
                    break
                exalt_targets: list[tuple[int, int]] = []
                cur_fps: dict[tuple[int, int], str] = {}
                next_pending: list[tuple[int, int]] = []
                for cell in pending_exalt_cells:
                    self._mk.check_safety()
                    cx, cy = inv_grid.cell_center(*cell)
                    raw = self._mk.copy_item_at(cx, cy, detailed=True, retries=2)
                    self._mk.sleep_jitter(self.config.scan_delay_sec)
                    if not raw:
                        continue
                    it = parse_poe2_item(raw)
                    if it is None:
                        continue
                    batch_items[cell] = it
                    need = _needed_exalts(it)
                    if need > 0:
                        cur_fps[cell] = it.fingerprint
                        next_pending.append(cell)
                        exalt_targets.extend([(cx, cy)] * need)

                if not exalt_targets:
                    break
                if prev_fps and cur_fps == prev_fps:
                    self._emit("⚠ 偵測到崇高石可能不足（詞綴未變化），停止補崇高並繼續下一階段。")
                    break
                prev_fps = cur_fps
                pending_exalt_cells = next_pending
                self._emit(
                    f"[2/5] 崇高石第 {round_idx} 輪 Shift 連點（{len(next_pending)} 顆待補，共 {len(exalt_targets)} 下）…"
                )
                report.orbs_used += self._mk.shift_click_sequence(
                    exalt_pt, exalt_targets, delay_sec=self.config.action_delay_sec
                )

            # ══ Stage 3：高級定向（取開預兆 → 混沌×1）與全批瓦爾 ═════════════
            if is_advanced and self.config.selected_omens:
                omen_cells_to_return = self._run_advanced_omens_and_chaos(
                    batch_cells=batch_cells,
                    inv_grid=inv_grid,
                    screen_rect=screen_rect,
                    frame_origin=frame_origin,
                    report=report,
                )

            if self.config.pipeline_vaal:
                vaal_targets = [inv_grid.cell_center(*c) for c in batch_cells]
                vaal_pt = scale_point_to_screen(
                    CURRENCY_TAB_SLOTS_1080["vaal"], screen_rect, anchor="left"
                )
                self._emit(f"[3/5] 瓦爾寶珠 Shift 連點 {len(vaal_targets)} 顆換界石…")
                report.orbs_used += self._mk.shift_click_sequence(
                    vaal_pt, vaal_targets, delay_sec=self.config.action_delay_sec
                )

            # ══ Stage 4：逐顆掃描最終屬性、計算評分與決定目標分頁 ════════════
            self._emit(f"[4/5] 逐顆掃描 {len(batch_cells)} 顆成品屬性並計算評分…")
            routed_groups: dict[int, list[tuple[int, int]]] = {}
            for cell in batch_cells:
                self._mk.check_safety()
                cx, cy = inv_grid.cell_center(*cell)
                raw = self._mk.copy_item_at(cx, cy, detailed=True, retries=2)
                self._mk.sleep_jitter(self.config.scan_delay_sec)
                if not raw:
                    continue
                it = parse_poe2_item(raw)
                if it is None or not is_waystone_item(it):
                    continue
                report.scanned_count += 1
                sres = score_and_route_waystone(it, self.config.scoring_profile)
                cat = "danger" if sres.is_danger else ("farm_juice" if sres.total_score >= 100 else "safe_normal")
                counts[cat] += 1

                if sres.target_subtab is not None:
                    routed_groups.setdefault(sres.target_subtab, []).append(cell)
                    subtab_counts[sres.target_subtab] += 1

                tab_note = (
                    f"→ WayStones #{sres.target_subtab}（{sres.bucket_label}）"
                    if sres.target_subtab is not None
                    else sres.bucket_label
                )
                if sres.is_danger:
                    reason_txt = f"危險詞[{sres.matched_danger_mod}] {tab_note}"
                else:
                    reason_txt = f"評分 {sres.total_score:.1f} {tab_note}"

                rec = WaystoneRecord(
                    col=cell[0],
                    row=cell[1],
                    item=it,
                    category=cat,
                    reason=reason_txt,
                    action_taken="sorted" if (self.config.pipeline_auto_sort and sres.target_subtab) else "crafted",
                    score=sres.total_score,
                    target_subtab=sres.target_subtab,
                    bucket_label=sres.bucket_label,
                )
                report.records.append(rec)
                if self._on_record is not None:
                    self._on_record(rec)

            # ══ Stage 5：切換至 WayStones 資料夾並以 Ctrl+Shift+左鍵分類歸位 ═
            if self.config.pipeline_auto_sort and routed_groups:
                self._emit("[5/5] 切換至 WayStones 資料夾，以 Ctrl+Shift+左鍵依分數分頁歸位…")
                self._click_stash_tab("waystone_folder", screen_rect)
                for subtab in sorted(routed_groups.keys()):
                    cells_for_tab = routed_groups[subtab]
                    sub_pt = scale_point_to_screen(
                        WAYSTONE_FOLDER_SUBTABS_1080[subtab - 1], screen_rect, anchor="left"
                    )
                    self._mk.click(sub_pt[0], sub_pt[1], button="left")
                    self._mk.sleep_jitter(0.20)
                    self._emit(f"[5/5] 歸入子頁 #{subtab}（共 {len(cells_for_tab)} 顆，Ctrl+Shift+左鍵）…")
                    for cell in cells_for_tab:
                        self._mk.check_safety()
                        cx, cy = inv_grid.cell_center(*cell)
                        self._mk.click(cx, cy, button="left", ctrl=True, shift=True)
                        self._mk.sleep_jitter(self.config.action_delay_sec)
                        report.sorted_count += 1

            # 歸還高級模式剩餘未耗盡的預兆回祭祀倉
            if omen_cells_to_return:
                end_frame = self._grab_frame(screen_rect)
                still_occ = set(detect_occupied_cells(end_frame, inv_grid, frame_origin=frame_origin))
                leftovers = [c for c in omen_cells_to_return if c in still_occ]
                if leftovers:
                    self._emit(f"歸還 {len(leftovers)} 格剩餘預兆回祭祀倉…")
                    self._click_stash_tab("ritual", screen_rect)
                    for cell in leftovers:
                        self._mk.check_safety()
                        cx, cy = inv_grid.cell_center(*cell)
                        self._mk.click(cx, cy, button="left", ctrl=True)
                        self._mk.sleep_jitter(self.config.action_delay_sec)

            report.category_counts = dict(counts)
            report.subtab_counts = dict(subtab_counts)
            self._emit(
                f"✓ 流水線完成！取出 {report.pulled_count} 顆 · 歸類 {report.sorted_count} 顆 · "
                f"消耗通貨 {report.orbs_used} · 消耗預兆 {report.omens_used}"
            )
        except SafetyAbortError as exc:
            report.aborted_reason = str(exc)
            report.category_counts = dict(counts)
            report.subtab_counts = dict(subtab_counts)
            self._emit(f"⚠ {exc}")
        except Exception as exc:
            report.aborted_reason = str(exc)
            report.category_counts = dict(counts)
            report.subtab_counts = dict(subtab_counts)
            logger.exception("[WaystoneBot] 流水線執行發生例外")
            self._emit(f"✕ 流水線錯誤：{exc}")

        return report

    def _run_advanced_omens_and_chaos(
        self,
        *,
        batch_cells: list[tuple[int, int]],
        inv_grid,
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
        report: WaystoneRunReport,
    ) -> list[tuple[int, int]]:
        """高級模式 Stage 3：切祭祀倉拿預兆 → 回通貨倉分段啟動預兆並 Shift 連點混沌×1。"""
        selected = tuple(self.config.selected_omens)
        stacks_needed = max(1, math.ceil(len(batch_cells) / 10))
        pre_frame = self._grab_frame(screen_rect)
        pre_occ = set(detect_occupied_cells(pre_frame, inv_grid, frame_origin=frame_origin))

        self._emit(f"[3/5] 切換至祭祀倉，尋找並領取預兆（每種 {stacks_needed} 疊）…")
        self._click_stash_tab("ritual", screen_rect)

        found_slots: dict[str, tuple[int, int]] = {}
        for slot_1080 in RITUAL_STASH_OMEN_SLOTS_1080:
            if len(found_slots) == len(selected):
                break
            self._mk.check_safety()
            pt = scale_point_to_screen(slot_1080, screen_rect, anchor="left")
            raw = self._mk.copy_item_at(pt[0], pt[1], detailed=False, retries=1)
            self._mk.sleep_jitter(self.config.scan_delay_sec)
            if not raw:
                continue
            it = parse_poe2_item(raw)
            if it is None:
                continue
            key = match_waystone_omen_key(it)
            if key and key in selected and key not in found_slots:
                found_slots[key] = pt

        missing = [k for k in selected if k not in found_slots]
        if missing:
            names = "、".join(_OMEN_KEY_TO_ZH.get(k, k) for k in missing)
            raise SafetyAbortError(f"祭祀倉找不到指定預兆：{names}（請確認存量或點位），已安全中止。")

        for key in selected:
            ox, oy = found_slots[key]
            for _ in range(stacks_needed):
                self._mk.check_safety()
                self._mk.click(ox, oy, button="left", ctrl=True)
                self._mk.sleep_jitter(self.config.action_delay_sec)

        post_frame = self._grab_frame(screen_rect)
        new_omen_cells = [
            c
            for c in detect_occupied_cells(post_frame, inv_grid, frame_origin=frame_origin)
            if c not in pre_occ
        ]
        # 盤點背包中每種預兆的每一疊與數量（通常一疊 10 個，可能尾數不滿 10）
        omen_stacks: dict[str, list[list]] = {k: [] for k in selected}
        for cell in new_omen_cells:
            self._mk.check_safety()
            cx, cy = inv_grid.cell_center(*cell)
            raw = self._mk.copy_item_at(cx, cy, detailed=False, retries=2)
            self._mk.sleep_jitter(self.config.scan_delay_sec)
            if not raw:
                continue
            it = parse_poe2_item(raw)
            if it is None:
                continue
            key = match_waystone_omen_key(it)
            if key in omen_stacks:
                omen_stacks[key].append([cell, max(1, int(it.stack_size))])

        for key in selected:
            avail = sum(s[1] for s in omen_stacks[key])
            if avail < len(batch_cells):
                zh = _OMEN_KEY_TO_ZH.get(key, key)
                raise SafetyAbortError(
                    f"背包內「{zh}」僅 {avail} 個，不足本批 {len(batch_cells)} 顆換界石，已安全中止。"
                )

        # 切回通貨倉，分批右鍵啟動預兆並 Shift 連點混沌石（剩餘堆疊會自動保持啟動！）
        self._emit("[3/5] 切回通貨倉，開啟背包預兆並對每顆換界石施放 1 顆混沌石…")
        self._click_stash_tab("currency", screen_rect)
        chaos_key = self.config.chaos_orb_key if self.config.chaos_orb_key in CURRENCY_TAB_SLOTS_1080 else "chaos_1"
        chaos_pt = scale_point_to_screen(CURRENCY_TAB_SLOTS_1080[chaos_key], screen_rect, anchor="left")

        active_idx: dict[str, int] = {k: 0 for k in selected}
        activated_cell: dict[str, Optional[tuple[int, int]]] = {k: None for k in selected}
        cursor = 0
        total = len(batch_cells)

        while cursor < total:
            # 確保每種預兆的當前堆疊都已右鍵啟動
            chunk_cap = total - cursor
            for key in selected:
                while active_idx[key] < len(omen_stacks[key]) and omen_stacks[key][active_idx[key]][1] <= 0:
                    active_idx[key] += 1
                cur_cell, cur_rem = omen_stacks[key][active_idx[key]]
                if activated_cell[key] != cur_cell:
                    ox, oy = inv_grid.cell_center(*cur_cell)
                    self._mk.click(ox, oy, button="right")
                    self._mk.sleep_jitter(self.config.action_delay_sec)
                    activated_cell[key] = cur_cell
                chunk_cap = min(chunk_cap, int(cur_rem))

            chunk_targets = [
                inv_grid.cell_center(*c) for c in batch_cells[cursor : cursor + chunk_cap]
            ]
            self._emit(
                f"[3/5] 混沌石 Shift 連點第 {cursor + 1}～{cursor + chunk_cap} 顆（預兆已開啟）…"
            )
            used = self._mk.shift_click_sequence(
                chaos_pt, chunk_targets, delay_sec=self.config.action_delay_sec
            )
            report.orbs_used += used
            report.omens_used += used * len(selected)

            for key in selected:
                omen_stacks[key][active_idx[key]][1] -= used
                if omen_stacks[key][active_idx[key]][1] <= 0:
                    activated_cell[key] = None
            cursor += chunk_cap

        return new_omen_cells

    # ── 舊版 batch_craft 輔助 ─────────────────────────────────────────────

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

        if self.config.craft_exalt_to_6 and cur.rarity == "rare":
            for _ in range(4):
                if report.orbs_used >= int(self.config.max_orbs):
                    break
                if _needed_exalts(cur) <= 0:
                    break
                nxt = self._apply_orb("exalted_1", pos, screen_rect, report)
                if nxt is None or nxt.fingerprint == cur.fingerprint:
                    break
                cur = nxt
                crafted = True
                cat, reason = classify_waystone(cur, self.config)
                if cat == "danger":
                    return (cur, cat, reason, crafted)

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
