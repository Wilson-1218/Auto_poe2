"""
automation/ritual_bot.py
POE2 祭祀（恩賜之物）自動掃描、市價比對、優先延後（Defer）、直買與刷新（Reroll）引擎。

工作流程（對應使用者策略）：
  1. 擷取恩賜之物 12×10 網格 → 透過 detect_occupied_cells 跳過空白格（< 2ms）。
  2. 逐一對佔用格送出 Ctrl+Alt+C 解析物品（預兆／傳奇／通貨），以 fingerprint 與格子佔位自動去重。
  3. 查詢線上即時市價（Poe2PriceDatabase，自動繁中→英文）並疊加可選自訂規則檔：
       - 價值 >= min_value_exalted（或命中白名單規則）→ 標記為想要商品，依市價由高到低排序。
  4. 行動決策：
       - 安全試跑模式（dry_run=True）：只掃描、查價與回報建議動作，完全不點擊購買／延後／重骰。
       - 實戰自動模式（dry_run=False）：
           * 非最後一頁（還有重骰且 defer_first=True）：優先點擊「延後（Defer）」保留貢禮供後續刷新；
             若商品便宜於 buy_now_max_exalted 且使用者有勾選才直接買。
           * 最後一頁（重骰用盡或按鈕灰掉）：依最高價值優先直買；直買後仍留在格內的（貢禮不足）再自動切 Defer 延後！
           * 點擊刷新頁（Reroll）→ 偵測網格畫面變化 → 循環直到最後一頁。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable, Optional

import mss
import numpy as np

from core.display_utils import resolve_capture_rect
from core.grid_layout import (
    RITUAL_BOTTOM_BTN_1080,
    RITUAL_DEFER_BTN_1080,
    RITUAL_GRID_1080,
    RITUAL_REROLL_BTN_1080,
    RITUAL_TRIBUTE_BAR_1080,
    GridRect,
    detect_occupied_cells,
    scale_grid_to_screen,
    scale_point_to_screen,
)
from core.item_parser import ItemRule, ParsedItem, evaluate_item_rules, parse_poe2_item
from core.mk_automation import MKAutomationController, SafetyAbortError
from core.poe2_price_db import Poe2PriceDatabase, PriceEntry

logger = logging.getLogger(__name__)

# 常見物品種類在 12×10 網格中的估計佔位（僅用於加速略過同一件多格大裝備）
_CLASS_FOOTPRINT_HINT: dict[str, tuple[int, int]] = {
    "預兆": (1, 1),
    "Omen": (1, 1),
    "通貨": (1, 1),
    "Currency": (1, 1),
    "戒指": (1, 1),
    "Rings": (1, 1),
    "項鍊": (1, 1),
    "Amulets": (1, 1),
    "珠寶": (1, 1),
    "Jewels": (1, 1),
    "頭部": (2, 2),
    "Helmets": (2, 2),
    "手套": (2, 2),
    "Gloves": (2, 2),
    "鞋子": (2, 2),
    "Boots": (2, 2),
    "腰帶": (2, 1),
    "Belts": (2, 1),
    "藥劑": (1, 2),
    "Flasks": (1, 2),
    "胸甲": (2, 3),
    "Body Armours": (2, 3),
}


@dataclass
class RitualBotConfig:
    """祭祀自動選貨參數設定。"""

    min_value_exalted: float = 30.0          # 低於此 Exalted 價值略過
    defer_first: bool = True                 # 有刷新次數時優先 Defer，最後一頁再依最高價直買
    max_rerolls: int = 0                     # 0 = 不設上限（自動刷到重骰鈕變灰為止）；>0 = 自訂上限
    dry_run: bool = True                     # 安全試跑：僅掃描估價與標記建議，不點擊買／延後／刷新
    tribute_to_king_at_end: bool = True      # 全部結束後自動點擊下方「向王上貢」把剩餘貢禮花完
    include_uniques: bool = True             # 是否納入傳奇裝備
    include_omens_currency: bool = True      # 是否納入預兆與通貨
    whitelist_names: tuple[str, ...] = ()    # 必選白名單（繁中或英文關鍵字，高於門檻判斷）
    blacklist_names: tuple[str, ...] = ()    # 必略過黑名單（最高優先排除）
    capture_target: str = "auto"
    game_window_keyword: str = "Path of Exile"
    require_game_focus: bool = True
    failsafe_move_px: float = 40.0
    scan_delay_sec: float = 0.035
    action_delay_sec: float = 0.14
    reroll_wait_sec: float = 0.55


@dataclass(frozen=True)
class RitualEvaluatedItem:
    """單一件祭祀商品的掃描、估價與決策結果。"""

    page: int
    col: int
    row: int
    screen_pos: tuple[int, int]
    item: ParsedItem
    name_en: str
    price: Optional[PriceEntry]
    unit_exalted: float
    total_exalted: float
    total_divine: float
    decision: str         # "defer" | "buy" | "skip"
    reason: str
    executed: str = ""    # "dry_run" | "deferred" | "bought" | "deferred_fallback" | "skipped"


@dataclass
class RitualRunReport:
    """整趟祭祀自動選貨回報摘要。"""

    pages_scanned: int = 0
    items_scanned: int = 0
    items_wanted: int = 0
    bought_count: int = 0
    deferred_count: int = 0
    tributed_to_king: bool = False
    aborted_reason: str = ""
    records: list[RitualEvaluatedItem] = field(default_factory=list)


def _grab_rect_bgr(rect: dict[str, int]) -> np.ndarray:
    with mss.mss() as sct:
        raw = sct.grab(rect)
        return np.ascontiguousarray(np.array(raw)[:, :, :3])


def is_reroll_button_available(
    frame_bgr: np.ndarray,
    btn_pos_in_frame: tuple[int, int],
    *,
    radius: int = 18,
) -> bool:
    """
    判斷祭祀上方「重骰」按鈕是否仍可按（亮金／暖橘高飽和度 = 可刷新；暗灰低飽和度 = 次數用完或貢禮不足）。
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    h, w = frame_bgr.shape[:2]
    cx, cy = btn_pos_in_frame
    x1, y1 = max(0, cx - radius), max(0, cy - radius)
    x2, y2 = min(w, cx + radius), min(h, cy + radius)
    if x2 <= x1 or y2 <= y1:
        return False
    patch = frame_bgr[y1:y2, x1:x2]
    # 亮暖金／橘色像素：R 明顯高於 B 且有一定亮度
    b = patch[:, :, 0].astype(np.int16)
    g = patch[:, :, 1].astype(np.int16)
    r = patch[:, :, 2].astype(np.int16)
    warm_gold = (r >= 95) & (g >= 65) & ((r - b) >= 35)
    return float(np.mean(warm_gold)) >= 0.08


def is_defer_mode_active(
    frame_bgr: np.ndarray,
    btn_pos_in_frame: tuple[int, int],
    *,
    radius: int = 24,
) -> bool:
    """
    判斷祭祀右上「延後（沙漏）」按鈕是否處於開啟狀態（開啟時按鈕外框與圖示呈深紅光；關閉時為暖金色）。
    實測 ritual.png = 0.000、ritual4.png = 0.307。
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    h, w = frame_bgr.shape[:2]
    cx, cy = btn_pos_in_frame
    x1, y1 = max(0, cx - radius), max(0, cy - radius)
    x2, y2 = min(w, cx + radius), min(h, cy + radius)
    if x2 <= x1 or y2 <= y1:
        return False
    patch = frame_bgr[y1:y2, x1:x2]
    b = patch[:, :, 0].astype(np.int16)
    g = patch[:, :, 1].astype(np.int16)
    r = patch[:, :, 2].astype(np.int16)
    crimson = (r >= 100) & ((r - g) >= 50) & ((r - b) >= 45)
    return float(np.mean(crimson)) >= 0.08


def count_gold_selection_pixels(crop_bgr: np.ndarray) -> int:
    """統計延後模式點選物品後出現的亮金色四角選取框像素數。"""
    if crop_bgr is None or crop_bgr.size == 0:
        return 0
    b = crop_bgr[:, :, 0].astype(np.int16)
    g = crop_bgr[:, :, 1].astype(np.int16)
    r = crop_bgr[:, :, 2].astype(np.int16)
    gold = (r >= 165) & (g >= 135) & ((r - b) >= 65)
    return int(np.count_nonzero(gold))


def evaluate_ritual_item(
    item: ParsedItem,
    *,
    price_db: Poe2PriceDatabase,
    config: RitualBotConfig,
    is_final_page: bool,
    custom_rules: Optional[list[ItemRule]] = None,
) -> tuple[str, str, Optional[PriceEntry], float, float]:
    """
    針對單一解析完成的祭祀物品做出決策：(decision, reason, price_entry, total_ex, total_div)。
    decision 為 "defer" | "buy" | "skip"。
    """
    # 1. 類別開關檢查（祭祀主要出預兆／通貨與傳奇）
    is_unique = item.rarity == "unique"
    is_omen_or_cur = item.rarity == "currency" or ("預兆" in item.item_class) or ("omen" in item.item_class.lower())
    if is_unique and not config.include_uniques:
        return ("skip", "已關閉傳奇選取", None, 0.0, 0.0)
    if is_omen_or_cur and not config.include_omens_currency:
        return ("skip", "已關閉預兆／通貨選取", None, 0.0, 0.0)

    # 2. 先查線上即時市價
    price = price_db.lookup_item(item)
    qty = max(1, int(item.stack_size))
    total_ex = (price.price_exalted * qty) if price is not None else 0.0
    total_div = (price.price_divine * qty) if price is not None else 0.0

    # 2.5 使用者介面內建黑名單／白名單（最高優先權，支援繁中與英文子字串）
    en_name = price.name_en if price is not None else price_db.translate_to_english(item.name)
    hay = f"{item.name} {item.base_type} {en_name}".lower()
    for blk in config.blacklist_names:
        tok = blk.strip().lower()
        if tok and tok in hay:
            return ("skip", f"黑名單略過：{blk.strip()}", price, total_ex, total_div)
    for wht in config.whitelist_names:
        tok = wht.strip().lower()
        if tok and tok in hay:
            dec = "buy" if (is_final_page or not config.defer_first) else "defer"
            return (dec, f"白名單必選：{wht.strip()}", price, total_ex, total_div)

    # 3. 檢查自訂規則覆寫（白名單強制選取／跳過）
    if custom_rules:
        rule_hit = evaluate_item_rules(item, custom_rules)
        if rule_hit is not None:
            if rule_hit.action == "skip":
                return ("skip", f"規則略過：{rule_hit.label}", price, total_ex, total_div)
            if rule_hit.action == "defer":
                return ("defer", f"規則延後：{rule_hit.label}", price, total_ex, total_div)
            if rule_hit.action == "buy":
                return ("buy", f"規則直買：{rule_hit.label}", price, total_ex, total_div)
            # buy_or_defer：依是否最後一頁與 defer_first 決定
            dec = "buy" if (is_final_page or not config.defer_first) else "defer"
            return (dec, f"規則命中：{rule_hit.label}", price, total_ex, total_div)

    # 4. 依線上估價與門檻決策
    if price is None:
        return ("skip", "資料庫無估價", None, 0.0, 0.0)

    if total_ex < float(config.min_value_exalted):
        return (
            "skip",
            f"低於門檻 ({total_ex:.1f} < {config.min_value_exalted:.0f} Ex)",
            price,
            total_ex,
            total_div,
        )

    if is_final_page or not config.defer_first:
        return (
            "buy",
            f"達標直買 ({total_div:.2f} Div / {total_ex:.0f} Ex)",
            price,
            total_ex,
            total_div,
        )
    return (
        "defer",
        f"優先延後 ({total_div:.2f} Div / {total_ex:.0f} Ex)",
        price,
        total_ex,
        total_div,
    )


class RitualBot:
    """
    POE2 恩賜之物全自動掃描與選貨控制器（支援安全 Dry-Run 與實戰自動 Defer→Buy→Reroll 循環）。
    """

    def __init__(
        self,
        *,
        price_db: Poe2PriceDatabase,
        config: RitualBotConfig,
        custom_rules: Optional[list[ItemRule]] = None,
        stop_event: Optional[threading.Event] = None,
        on_status: Optional[Callable[[str], None]] = None,
        on_item_evaluated: Optional[Callable[[RitualEvaluatedItem], None]] = None,
        grab_frame_fn: Optional[Callable[[dict[str, int]], np.ndarray]] = None,
        mk_controller: Optional[MKAutomationController] = None,
    ) -> None:
        self.price_db = price_db
        self.config = config
        self.custom_rules = custom_rules or []
        self.stop_event = stop_event or threading.Event()
        self._on_status = on_status
        self._on_item = on_item_evaluated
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

    def run(self) -> RitualRunReport:
        """執行祭祀掃描與（若非 Dry-Run）自動延後／直買／刷新循環。"""
        report = RitualRunReport()
        self._mk.reset_session()

        screen_rect = resolve_capture_rect(
            self.config.capture_target,
            game_keyword=self.config.game_window_keyword,
        )
        grid = scale_grid_to_screen(RITUAL_GRID_1080, screen_rect)
        reroll_pt = scale_point_to_screen(RITUAL_REROLL_BTN_1080, screen_rect, anchor="left")
        defer_pt = scale_point_to_screen(RITUAL_DEFER_BTN_1080, screen_rect, anchor="left")
        bottom_pt = scale_point_to_screen(RITUAL_BOTTOM_BTN_1080, screen_rect, anchor="left")
        frame_origin = (int(screen_rect["left"]), int(screen_rect["top"]))
        reroll_in_frame = (reroll_pt[0] - frame_origin[0], reroll_pt[1] - frame_origin[1])
        defer_in_frame = (defer_pt[0] - frame_origin[0], defer_pt[1] - frame_origin[1])

        try:
            # max_rerolls <= 0 表示不設上限（以 100 頁為防呆上限，實際依重骰鈕亮金／頁面變化停止）
            if self.config.dry_run:
                max_pages = 1
            elif int(self.config.max_rerolls) <= 0:
                max_pages = 100
            else:
                max_pages = 1 + int(self.config.max_rerolls)
            for page_idx in range(1, max_pages + 1):
                self._mk.check_safety()
                self._emit(f"正在擷取第 {page_idx} 頁恩賜之物畫面…")
                frame = self._grab_frame(screen_rect)

                can_reroll = (
                    (not self.config.dry_run)
                    and (page_idx < max_pages)
                    and is_reroll_button_available(frame, reroll_in_frame)
                )
                is_final_page = not can_reroll

                page_items = self._scan_current_page(
                    frame,
                    grid,
                    frame_origin=frame_origin,
                    page_idx=page_idx,
                    is_final_page=is_final_page,
                )
                report.pages_scanned += 1
                report.items_scanned += len(page_items)

                # 依總價由高到低排序，優先保住最貴的商品
                wanted = sorted(
                    [x for x in page_items if x.decision in ("buy", "defer")],
                    key=lambda x: x.total_exalted,
                    reverse=True,
                )
                report.items_wanted += len(wanted)

                if self.config.dry_run:
                    for rec in page_items:
                        marked = RitualEvaluatedItem(
                            **{**rec.__dict__, "executed": "dry_run"}
                        )
                        report.records.append(marked)
                        if self._on_item is not None:
                            self._on_item(marked)
                    self._emit(
                        f"安全試跑完成：共掃描 {len(page_items)} 件，命中 {len(wanted)} 件高價品（未執行點擊）。"
                    )
                    break

                # 實戰執行：先通知 skipped 紀錄，再處理 wanted
                for rec in page_items:
                    if rec.decision == "skip":
                        marked = RitualEvaluatedItem(
                            **{**rec.__dict__, "executed": "skipped"}
                        )
                        report.records.append(marked)
                        if self._on_item is not None:
                            self._on_item(marked)

                if wanted:
                    self._execute_page_actions(
                        wanted,
                        grid=grid,
                        defer_pt=defer_pt,
                        bottom_pt=bottom_pt,
                        defer_in_frame=defer_in_frame,
                        screen_rect=screen_rect,
                        frame_origin=frame_origin,
                        report=report,
                    )

                if is_final_page:
                    break

                # 點擊刷新（Reroll）並驗證畫面是否確實刷新
                self._emit(f"第 {page_idx} 頁完成，正在刷新下一頁（Reroll）…")
                before_grid = self._crop_grid(frame, grid, frame_origin)
                self._mk.click(reroll_pt[0], reroll_pt[1], button="left")
                self._mk.sleep_jitter(self.config.reroll_wait_sec)
                after_frame = self._grab_frame(screen_rect)
                after_grid = self._crop_grid(after_frame, grid, frame_origin)
                if before_grid.shape == after_grid.shape:
                    changed_ratio = float(
                        np.mean(
                            np.abs(
                                after_grid.astype(np.int16) - before_grid.astype(np.int16)
                            )
                            > 15
                        )
                    )
                    if changed_ratio < 0.004:
                        self._emit("偵測到頁面未刷新（可能無剩餘刷新次數或貢禮不足），自動結束循環。")
                        break

            # 全部頁面完成後：自動點擊下方「向王上貢」把剩餘貢禮花完
            if not self.config.dry_run and self.config.tribute_to_king_at_end:
                self._ensure_defer_mode(
                    False,
                    defer_pt=defer_pt,
                    defer_in_frame=defer_in_frame,
                    screen_rect=screen_rect,
                )
                self._emit("正在點擊下方「向王上貢」花完剩餘貢禮…")
                self._mk.click(bottom_pt[0], bottom_pt[1], button="left")
                self._mk.sleep_jitter(self.config.action_delay_sec)
                report.tributed_to_king = True

            if not self.config.dry_run:
                trib_txt = " · 已向王上貢" if report.tributed_to_king else ""
                self._emit(
                    f"祭祀處理完成（共 {report.pages_scanned} 頁 · "
                    f"直買 {report.bought_count} · 延後 {report.deferred_count}{trib_txt}）。"
                )
        except SafetyAbortError as exc:
            report.aborted_reason = str(exc)
            self._emit(f"⚠ {exc}")
        except Exception as exc:
            report.aborted_reason = str(exc)
            logger.exception("[RitualBot] 執行發生例外")
            self._emit(f"✕ 發生錯誤：{exc}")

        return report

    def _scan_current_page(
        self,
        frame: np.ndarray,
        grid: GridRect,
        *,
        frame_origin: tuple[int, int],
        page_idx: int,
        is_final_page: bool,
    ) -> list[RitualEvaluatedItem]:
        occupied = detect_occupied_cells(frame, grid, frame_origin=frame_origin)
        if not occupied:
            self._emit(f"第 {page_idx} 頁未偵測到任何物品格。")
            return []

        self._emit(f"第 {page_idx} 頁偵測到 {len(occupied)} 個有物格，開始快速查價…")
        visited_cells: set[tuple[int, int]] = set()
        seen_fingerprints: set[str] = set()
        results: list[RitualEvaluatedItem] = []

        # 由左至右、由上至下掃描，確保每件多格物品第一個碰到的必是左上格
        ordered = sorted(occupied, key=lambda cr: (cr[0], cr[1]))
        for col, row in ordered:
            if (col, row) in visited_cells:
                continue
            visited_cells.add((col, row))
            cx, cy = grid.cell_center(col, row)
            raw = self._mk.copy_item_at(cx, cy, detailed=True, retries=2)
            self._mk.sleep_jitter(self.config.scan_delay_sec)
            if not raw:
                continue
            item = parse_poe2_item(raw)
            if item is None:
                continue
            if item.fingerprint in seen_fingerprints:
                continue
            seen_fingerprints.add(item.fingerprint)

            # 若已知多格尺寸（如 2×2 頭盔／靴子），預先標記覆蓋格加速掃描
            fp_hint = _CLASS_FOOTPRINT_HINT.get(item.item_class)
            if fp_hint is not None:
                fw_c, fh_r = fp_hint
                for dc in range(fw_c):
                    for dr in range(fh_r):
                        visited_cells.add((col + dc, row + dr))

            decision, reason, price, total_ex, total_div = evaluate_ritual_item(
                item,
                price_db=self.price_db,
                config=self.config,
                is_final_page=is_final_page,
                custom_rules=self.custom_rules,
            )
            name_en = price.name_en if price is not None else self.price_db.translate_to_english(item.name)
            unit_ex = price.price_exalted if price is not None else 0.0
            results.append(
                RitualEvaluatedItem(
                    page=page_idx,
                    col=col,
                    row=row,
                    screen_pos=(cx, cy),
                    item=item,
                    name_en=name_en,
                    price=price,
                    unit_exalted=unit_ex,
                    total_exalted=total_ex,
                    total_divine=total_div,
                    decision=decision,
                    reason=reason,
                )
            )
        return results

    def _ensure_defer_mode(
        self,
        want_active: bool,
        *,
        defer_pt: tuple[int, int],
        defer_in_frame: tuple[int, int],
        screen_rect: dict[str, int],
    ) -> None:
        """透過右上按鈕紅光狀態，確保目前處於（或離開）延後模式。"""
        chk = self._grab_frame(screen_rect)
        active = is_defer_mode_active(chk, defer_in_frame)
        if active != want_active:
            self._mk.click(defer_pt[0], defer_pt[1], button="left")
            self._mk.sleep_jitter(self.config.action_delay_sec)

    def _execute_page_actions(
        self,
        wanted: list[RitualEvaluatedItem],
        *,
        grid: GridRect,
        defer_pt: tuple[int, int],
        bottom_pt: tuple[int, int],
        defer_in_frame: tuple[int, int],
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
        report: RitualRunReport,
    ) -> None:
        to_buy = [x for x in wanted if x.decision == "buy"]
        to_defer = [x for x in wanted if x.decision == "defer"]

        # 1. 直買（Ctrl+左鍵直接進背包，須先確認不在延後模式）
        failed_buy: list[RitualEvaluatedItem] = []
        if to_buy:
            self._ensure_defer_mode(
                False,
                defer_pt=defer_pt,
                defer_in_frame=defer_in_frame,
                screen_rect=screen_rect,
            )
        for rec in to_buy:
            self._emit(f"Ctrl+左鍵直買：{rec.item.display_title}（≈ {rec.total_divine:.2f} Div）")
            self._mk.click(rec.screen_pos[0], rec.screen_pos[1], button="left", ctrl=True)
            self._mk.sleep_jitter(self.config.action_delay_sec)

            # 檢查該格是否已被買走；若仍存在（貢禮不足）則改排入延後備援！
            chk_frame = self._grab_frame(screen_rect)
            still_occ = detect_occupied_cells(chk_frame, grid, frame_origin=frame_origin)
            if (rec.col, rec.row) not in still_occ:
                report.bought_count += 1
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "bought"})
                report.records.append(done)
                if self._on_item is not None:
                    self._on_item(done)
            else:
                failed_buy.append(rec)

        # 2. 延後（Defer）：點右上進入延後模式 → 逐一點選商品（偵測是否無法再延）→ 點下方「暫緩道具」確認
        defer_queue = to_defer + failed_buy
        if not defer_queue:
            return

        self._emit(f"進入延後模式，點選 {len(defer_queue)} 件高價品並確認「暫緩道具」…")
        self._ensure_defer_mode(
            True,
            defer_pt=defer_pt,
            defer_in_frame=defer_in_frame,
            screen_rect=screen_rect,
        )
        selected_for_defer: list[RitualEvaluatedItem] = []
        cannot_defer_items: list[RitualEvaluatedItem] = []
        try:
            for rec in defer_queue:
                self._emit(f"選取延後：{rec.item.display_title}（≈ {rec.total_divine:.2f} Div）")
                # 先移到該格再抓點擊前影格，確保懸停提示框位置完全一致，不受提示框遮擋干擾
                self._mk.move_to(rec.screen_pos[0], rec.screen_pos[1], jitter_px=2)
                self._mk.sleep_jitter(0.035)
                before_f = self._grab_frame(screen_rect)

                self._mk.click(rec.screen_pos[0], rec.screen_pos[1], button="left", jitter_px=0)
                self._mk.sleep_jitter(max(0.11, self.config.action_delay_sec))
                after_f = self._grab_frame(screen_rect)

                if self._did_defer_selection_succeed(
                    before_f, after_f, grid=grid, screen_rect=screen_rect, frame_origin=frame_origin
                ):
                    selected_for_defer.append(rec)
                else:
                    # 無法再延後（常見：同一物品已延後太多次達上限，已打折到極低價）→ 改排入立即直買！
                    self._emit(
                        f"⚠ {rec.item.display_title} 無法再延後（可能已達延後上限），稍後立刻 Ctrl+左鍵直買！"
                    )
                    cannot_defer_items.append(rec)

            # 僅在確實有勾選到可延後商品時，點擊下方「暫緩道具」一次送出
            if selected_for_defer:
                self._emit(f"點擊下方「暫緩道具」確認延後 {len(selected_for_defer)} 件…")
                self._mk.click(bottom_pt[0], bottom_pt[1], button="left")
                self._mk.sleep_jitter(max(0.2, self.config.action_delay_sec))
                for rec in selected_for_defer:
                    report.deferred_count += 1
                    exec_tag = "deferred_fallback" if rec in failed_buy else "deferred"
                    done = RitualEvaluatedItem(**{**rec.__dict__, "executed": exec_tag})
                    report.records.append(done)
                    if self._on_item is not None:
                        self._on_item(done)
        finally:
            # 確保退出延後模式再進行後續直買或刷新
            try:
                if not self.stop_event.is_set():
                    self._ensure_defer_mode(
                        False,
                        defer_pt=defer_pt,
                        defer_in_frame=defer_in_frame,
                        screen_rect=screen_rect,
                    )
            except SafetyAbortError:
                pass

        # 3. 針對「非最後一頁但無法再延後」的高價品（排除剛剛已經買失敗的），立刻 Ctrl+左鍵直買避免刷新洗掉！
        urgent_buy = [rec for rec in cannot_defer_items if rec not in failed_buy]
        for rec in urgent_buy:
            self._emit(f"立即 Ctrl+左鍵直買（無法再延）：{rec.item.display_title}")
            self._mk.click(rec.screen_pos[0], rec.screen_pos[1], button="left", ctrl=True)
            self._mk.sleep_jitter(self.config.action_delay_sec)
            chk_frame = self._grab_frame(screen_rect)
            still_occ = detect_occupied_cells(chk_frame, grid, frame_origin=frame_origin)
            if (rec.col, rec.row) not in still_occ:
                report.bought_count += 1
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "bought_cant_defer"})
            else:
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "failed_defer"})
            report.records.append(done)
            if self._on_item is not None:
                self._on_item(done)

        # 對於原本直買失敗且延後也失敗（貢禮完全見底）的項目，記錄狀態回報
        for rec in cannot_defer_items:
            if rec in failed_buy:
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "failed_defer"})
                report.records.append(done)
                if self._on_item is not None:
                    self._on_item(done)

    @classmethod
    def _did_defer_selection_succeed(
        cls,
        before_frame: np.ndarray,
        after_frame: np.ndarray,
        *,
        grid: GridRect,
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
    ) -> bool:
        """
        判斷在延後模式點擊該格後是否成功選中（出現亮金四角選取框，或上方貢禮列出現 (-XX) 變動）。
        """
        if before_frame.shape != after_frame.shape:
            return True
        g_before = cls._crop_grid(before_frame, grid, frame_origin)
        g_after = cls._crop_grid(after_frame, grid, frame_origin)
        gold_delta = count_gold_selection_pixels(g_after) - count_gold_selection_pixels(g_before)
        if gold_delta >= 12:
            return True

        # 同步檢查上方貢禮數字列是否出現 (-XX) 變動
        sy = float(screen_rect.get("height", 1080)) / 1080.0
        tx1 = max(0, int(round(RITUAL_TRIBUTE_BAR_1080["left"] * sy)))
        ty1 = max(0, int(round(RITUAL_TRIBUTE_BAR_1080["top"] * sy)))
        tx2 = min(before_frame.shape[1], tx1 + int(round(RITUAL_TRIBUTE_BAR_1080["width"] * sy)))
        ty2 = min(before_frame.shape[0], ty1 + int(round(RITUAL_TRIBUTE_BAR_1080["height"] * sy)))
        if tx2 > tx1 and ty2 > ty1:
            tb_diff = float(
                np.mean(
                    np.abs(
                        after_frame[ty1:ty2, tx1:tx2].astype(np.int16)
                        - before_frame[ty1:ty2, tx1:tx2].astype(np.int16)
                    )
                    > 20
                )
            )
            if tb_diff >= 0.004:
                return True
        return False

    @staticmethod
    def _crop_grid(
        frame: np.ndarray, grid: GridRect, frame_origin: tuple[int, int]
    ) -> np.ndarray:
        fh, fw = frame.shape[:2]
        ox, oy = frame_origin
        x1 = max(0, int(round(grid.left)) - ox)
        y1 = max(0, int(round(grid.top)) - oy)
        x2 = min(fw, int(round(grid.left + grid.width)) - ox)
        y2 = min(fh, int(round(grid.top + grid.height)) - oy)
        return frame[y1:y2, x1:x2]
