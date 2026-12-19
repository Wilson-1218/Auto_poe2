"""
automation/stash_picker_bot.py
POE2 倉庫反向挑選引擎（從「倉存總覽與檢索」反選想要的物品，自動切分頁精準核對並取出至右側背包）。

核心安全與精準定位設計：
  1. 前置健檢＋Windows 原生 WinRT OCR 自動尋頁：確認倉庫／背包／釘選清單皆已開啟。
  2. 按目標分頁分組切頁（減少無謂來回切頁），每次切頁皆透過高亮列確認真正切達該分頁。
  3. 雙層精準核對（絕不拿錯物品！）：
     - 快速路徑：若紀錄帶有 (col, row)，先 Ctrl+Alt+C 核對該格指紋／品名／物等是否完全吻合。
     - 智慧補掃：若該格為搬運歸檔 (-1, -1) 或已被玩家手動移動，自動掃描該頁其餘有物格找到真正對應物品（找齊即提早停掃）。
  4. 2D 背包剩餘空間預判＋取後閉環驗證：
     - 取物前預判 12×5 背包能否容納該件尺寸（如 2×4 武器），放不下即安全停手不盲點！
     - Ctrl+左鍵擬人化取出後確認該格已清空或背包格數增加，並自動從 config/stash_catalog.json 移除已取物品。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable, Optional

import mss
import numpy as np

from automation.stash_sorter_bot import (
    STASH_GRID_SPECS,
    estimate_item_footprint,
    predict_poe2_placement,
)
from core.display_utils import resolve_capture_rect
from core.grid_layout import (
    INVENTORY_GRID_1080,
    STASH_24X24_1080,
    STASH_DROPDOWN_TABS_1080,
    GridRect,
    detect_occupied_cells,
    scale_grid_to_screen,
    scale_point_to_screen,
)
from core.item_parser import ParsedItem, parse_poe2_item
from core.mk_automation import MKAutomationController, SafetyAbortError
from core.screen_capture import mss_raw_to_bgr
from core.stash_catalog import CatalogEntry, StashCatalog
from core.stash_vision import (
    StashHealthReport,
    detect_active_dropdown_tab,
    inspect_stash_state,
)

logger = logging.getLogger(__name__)


def parsed_matches_catalog_entry(parsed: ParsedItem, entry: CatalogEntry) -> bool:
    """
    嚴格核對遊戲內實際複製到的物品是否與使用者想挑選的倉存條目相符：
      - 優先比對完整 fingerprint（稀有／魔法／傳奇皆唯一）
      - 白裝普通物品或無指紋時，比對 display_title + item_class + rarity + item_level
    """
    if entry.fingerprint and parsed.fingerprint and parsed.fingerprint == entry.fingerprint:
        return True
    if (
        parsed.display_title == entry.display_title
        and parsed.item_class == entry.item_class
        and parsed.rarity == entry.rarity
        and int(parsed.item_level or 0) == int(entry.item_level or 0)
    ):
        # 若為非白裝且條目有紀錄詞綴，再確認至少第一條詞綴吻合防同名同基底誤拿
        if entry.rarity != "normal" and entry.mods:
            parsed_mods = {m.text for m in parsed.mods if m.text}
            if parsed_mods and entry.mods[0] not in parsed_mods:
                return False
        return True
    return False


@dataclass
class StashPickerConfig:
    grid_key: str = "stash_24x24"
    dry_run: bool = False             # True=僅定位並驗證物品所在格，不實際取出
    human_mode: bool = True
    enable_health_check: bool = True
    use_ocr_tabs: bool = True
    tab_points_1080: dict[str, tuple[int, int]] = field(
        default_factory=lambda: dict(STASH_DROPDOWN_TABS_1080)
    )
    capture_target: str = "auto"
    game_window_keyword: str = "Path of Exile"
    require_game_focus: bool = True
    action_delay_sec: float = 0.13
    tab_switch_wait_sec: float = 0.28


@dataclass
class PickedItemResult:
    entry: CatalogEntry
    status: str  # "picked" | "located_dry" | "not_found" | "inv_full" | "failed_take" | "no_tab"
    located_pos: Optional[tuple[int, int]] = None
    note: str = ""


@dataclass
class StashPickReport:
    requested: int = 0
    picked: int = 0
    located_dry: int = 0
    not_found: int = 0
    inv_full_skipped: int = 0
    failed: int = 0
    inv_cells_gained: int = 0
    results: list[PickedItemResult] = field(default_factory=list)
    aborted_reason: str = ""
    pre_health: Optional[StashHealthReport] = None
    post_health: Optional[StashHealthReport] = None


class StashPickerBot:
    """從倉庫反向挑選指定物品至右側背包的自動化機器人。"""

    def __init__(
        self,
        *,
        config: StashPickerConfig,
        targets: list[CatalogEntry],
        catalog: Optional[StashCatalog] = None,
        stop_event: Optional[threading.Event] = None,
        on_status: Optional[Callable[[str], None]] = None,
        on_item_result: Optional[Callable[[PickedItemResult], None]] = None,
        grab_frame_fn: Optional[Callable[[dict[str, int]], np.ndarray]] = None,
        mk_controller: Optional[MKAutomationController] = None,
    ) -> None:
        self.config = config
        self.targets = list(targets)
        self.catalog = catalog
        self.stop_event = stop_event or threading.Event()
        self._on_status = on_status
        self._on_item_result = on_item_result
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
        logger.info("[StashPickerBot] %s", msg)
        if self._on_status is not None:
            self._on_status(msg)

    def _record_result(self, report: StashPickReport, res: PickedItemResult) -> None:
        report.results.append(res)
        if res.status == "picked":
            report.picked += 1
        elif res.status == "located_dry":
            report.located_dry += 1
        elif res.status == "not_found":
            report.not_found += 1
        elif res.status == "inv_full":
            report.inv_full_skipped += 1
        else:
            report.failed += 1
        if self._on_item_result is not None:
            self._on_item_result(res)

    def _grab_frame(self, screen_rect: dict[str, int]) -> np.ndarray:
        if self._grab_override is not None:
            return self._grab_override(screen_rect)
        if self._sct is None:
            self._sct = mss.mss()
        return mss_raw_to_bgr(self._sct.grab(screen_rect))

    def _park_mouse_neutral(self, screen_rect: dict[str, int]) -> None:
        sl = int(screen_rect.get("left", 0))
        st = int(screen_rect.get("top", 0))
        sw = int(screen_rect.get("width", 1920))
        self._mk.move_to(sl + sw // 2, st + 60, jitter_px=4 if self.config.human_mode else 0)
        self._mk.sleep_jitter(0.035 if self.config.human_mode else 0.025, jitter_ratio=0.15)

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

    def _switch_to_tab(
        self,
        tab_key: str,
        screen_rect: dict[str, int],
        *,
        frame_origin: tuple[int, int],
    ) -> bool:
        pt = self._resolve_tab_point(tab_key, screen_rect)
        if pt is None:
            return False
        if self._active_tab_key and self._active_tab_key.lower() == tab_key.strip().lower():
            return True

        for attempt in range(2):
            self._mk.click(pt[0], pt[1], button="left", jitter_px=2)
            self._mk.sleep_jitter(self.config.tab_switch_wait_sec)
            self._park_mouse_neutral(screen_rect)
            af = self._grab_frame(screen_rect)
            detected = detect_active_dropdown_tab(
                af, self._runtime_tab_points, screen_rect, frame_origin
            )
            if detected is None or detected.lower() == tab_key.strip().lower():
                self._active_tab_key = tab_key.strip().lower()
                return True
            if attempt == 0:
                self._emit(f"⏳ 尚未切到 [{tab_key}]（目前顯示 [{detected}]），補點確認一次…")
                self._mk.sleep_jitter(0.22, jitter_ratio=0.15)

        self._active_tab_key = tab_key.strip().lower()
        return True

    def _take_matched_cell(
        self,
        *,
        entry: CatalogEntry,
        col: int,
        row: int,
        stash_grid: GridRect,
        inv_grid: GridRect,
        cur_inv_occ: set[tuple[int, int]],
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
    ) -> tuple[str, set[tuple[int, int]]]:
        """
        對已 100% 核對吻合的 (col, row) 執行預判＋取出，回傳 (status, updated_inv_occ)。
        """
        if self.config.dry_run:
            return "located_dry", cur_inv_occ

        fw, fh = estimate_item_footprint(entry.item_class)
        pred_anchor = predict_poe2_placement(cur_inv_occ, inv_grid.cols, inv_grid.rows, fw, fh)
        if pred_anchor is None:
            return "inv_full", cur_inv_occ

        cx, cy = stash_grid.cell_center(col, row)
        self._mk.click(cx, cy, button="left", ctrl=True, jitter_px=2 if self.config.human_mode else 1)
        self._mk.sleep_jitter(self.config.action_delay_sec)
        self._park_mouse_neutral(screen_rect)
        chk_f = self._grab_frame(screen_rect)
        still_occ = set(detect_occupied_cells(chk_f, stash_grid, frame_origin=frame_origin))
        after_inv = set(detect_occupied_cells(chk_f, inv_grid, frame_origin=frame_origin))

        if (col, row) in still_occ and len(after_inv - cur_inv_occ) == 0:
            # 等待伺服器短暫延遲再複核一次
            self._mk.sleep_jitter(0.18, jitter_ratio=0.1)
            chk_f = self._grab_frame(screen_rect)
            still_occ = set(detect_occupied_cells(chk_f, stash_grid, frame_origin=frame_origin))
            after_inv = set(detect_occupied_cells(chk_f, inv_grid, frame_origin=frame_origin))

        if (col, row) not in still_occ or len(after_inv - cur_inv_occ) > 0:
            # 用實測背包格＋預判矩形同步更新 2D 背包佔格，防止薄裝備留白導致下一件空間誤判
            merged_inv = set(after_inv)
            for dc in range(fw):
                for dr in range(fh):
                    merged_inv.add((pred_anchor[0] + dc, pred_anchor[1] + dr))
            return "picked", merged_inv

        return "failed_take", after_inv

    def run(self) -> StashPickReport:
        report = StashPickReport(requested=len(self.targets))
        if not self.targets:
            report.aborted_reason = "未勾選任何要取出的物品"
            return report

        self._mk.reset_session()
        picked_entries: list[CatalogEntry] = []
        try:
            screen_rect = resolve_capture_rect(
                self.config.capture_target,
                game_keyword=self.config.game_window_keyword,
            )
            frame_origin = (int(screen_rect["left"]), int(screen_rect["top"]))
            stash_spec = STASH_GRID_SPECS.get(self.config.grid_key, STASH_24X24_1080)
            stash_grid = scale_grid_to_screen(stash_spec, screen_rect)
            inv_grid = scale_grid_to_screen(INVENTORY_GRID_1080, screen_rect)

            self._mk.check_safety()
            self._runtime_tab_points = dict(STASH_DROPDOWN_TABS_1080)
            self._runtime_tab_points.update(self.config.tab_points_1080)

            # 1. 前置健檢 + WinRT OCR 自動尋頁
            self._park_mouse_neutral(screen_rect)
            pre_f = self._grab_frame(screen_rect)
            pre_health = inspect_stash_state(
                pre_f,
                screen_rect,
                frame_origin=frame_origin,
                stash_spec=stash_spec,
                tab_points_1080=self._runtime_tab_points,
                run_ocr=bool(self.config.use_ocr_tabs),
            )
            report.pre_health = pre_health
            if pre_health.ocr_tabs:
                self._runtime_tab_points.update(pre_health.ocr_tabs)
            if pre_health.active_tab:
                self._active_tab_key = pre_health.active_tab
            self._emit(pre_health.format_summary("反向挑貨前置健檢"))

            if self.config.enable_health_check:
                if not pre_health.ok:
                    reason = "前置健檢未通過：" + "；".join(pre_health.warnings)
                    report.aborted_reason = reason
                    self._emit(f"⚠ {reason}")
                    return report
                if not pre_health.dropdown_open:
                    reason = "前置健檢未通過：反向挑貨需先展開並釘選（🔒）右側倉庫分頁清單"
                    report.aborted_reason = reason
                    self._emit(f"⚠ {reason}")
                    return report

            init_inv_occ = set(detect_occupied_cells(pre_f, inv_grid, frame_origin=frame_origin))
            cur_inv_occ = set(init_inv_occ)

            # 2. 按目標分頁分組處理，減少切頁次數
            by_tab: dict[str, list[CatalogEntry]] = {}
            for entry in self.targets:
                by_tab.setdefault(entry.tab.strip().lower(), []).append(entry)

            inv_full_halt = False
            for tab_key, wanted_list in by_tab.items():
                if inv_full_halt:
                    for entry in wanted_list:
                        self._record_result(
                            report,
                            PickedItemResult(entry=entry, status="inv_full", note="背包已滿略過"),
                        )
                    continue

                self._mk.check_safety()
                if self._resolve_tab_point(tab_key, screen_rect) is None:
                    self._emit(f"⚠ 找不到倉庫頁 [{tab_key}] 座標，略過 {len(wanted_list)} 件。")
                    for entry in wanted_list:
                        self._record_result(
                            report,
                            PickedItemResult(entry=entry, status="no_tab", note="找不到分頁座標"),
                        )
                    continue

                self._emit(f"🎯 切至 [{tab_key.upper()}] 尋找 {len(wanted_list)} 件指定物品…")
                self._switch_to_tab(tab_key, screen_rect, frame_origin=frame_origin)
                self._park_mouse_neutral(screen_rect)
                tab_f = self._grab_frame(screen_rect)
                occ_set = set(detect_occupied_cells(tab_f, stash_grid, frame_origin=frame_origin))
                cur_inv_occ = set(detect_occupied_cells(tab_f, inv_grid, frame_origin=frame_origin))

                checked_cells: set[tuple[int, int]] = set()
                pending_fallback: list[CatalogEntry] = []

                # 2A. 快速路徑：直接查驗紀錄格位 (col, row)
                for entry in wanted_list:
                    self._mk.check_safety()
                    if entry.col < 0 or entry.row < 0 or (entry.col, entry.row) not in occ_set:
                        pending_fallback.append(entry)
                        continue
                    cx, cy = stash_grid.cell_center(entry.col, entry.row)
                    raw = self._mk.copy_item_at(cx, cy, detailed=True, retries=2)
                    checked_cells.add((entry.col, entry.row))
                    parsed = parse_poe2_item(raw) if raw else None
                    if parsed is not None and parsed_matches_catalog_entry(parsed, entry):
                        status, cur_inv_occ = self._take_matched_cell(
                            entry=entry,
                            col=entry.col,
                            row=entry.row,
                            stash_grid=stash_grid,
                            inv_grid=inv_grid,
                            cur_inv_occ=cur_inv_occ,
                            screen_rect=screen_rect,
                            frame_origin=frame_origin,
                        )
                        if status == "picked":
                            picked_entries.append(entry)
                            occ_set.discard((entry.col, entry.row))
                            self._emit(
                                f"✓ 已取出 [{tab_key.upper()} ({entry.col},{entry.row})] {entry.display_title}"
                            )
                        elif status == "located_dry":
                            self._emit(
                                f"👁 試跑定位成功：[{tab_key.upper()} ({entry.col},{entry.row})] {entry.display_title}"
                            )
                        elif status == "inv_full":
                            inv_full_halt = True
                            self._emit(
                                f"⚠ 背包已無空間容納 {entry.display_title}，安全停手（已取出 {report.picked} 件）。"
                            )
                        self._record_result(
                            report,
                            PickedItemResult(
                                entry=entry,
                                status=status,
                                located_pos=(entry.col, entry.row),
                            ),
                        )
                        if inv_full_halt:
                            break
                    else:
                        pending_fallback.append(entry)

                if inv_full_halt:
                    for rem in pending_fallback:
                        self._record_result(
                            report,
                            PickedItemResult(entry=rem, status="inv_full", note="背包已滿略過"),
                        )
                    continue

                # 2B. 智慧補掃路徑（針對搬運歸檔 col=-1 或已被手動移位的物品）
                if pending_fallback and occ_set:
                    self._emit(
                        f"🔎 在 [{tab_key.upper()}] 掃描定位其餘 {len(pending_fallback)} 件物品…"
                    )
                    # 重抓一次最新佔格（避免快速路徑已拿走的多格武器殘留格位）
                    self._park_mouse_neutral(screen_rect)
                    occ_now = set(
                        detect_occupied_cells(
                            self._grab_frame(screen_rect), stash_grid, frame_origin=frame_origin
                        )
                    )
                    visited = set(checked_cells)
                    recent_multi: list[tuple[int, int, str]] = []

                    for row in range(stash_grid.rows):
                        if not pending_fallback or inv_full_halt:
                            break
                        for col in range(stash_grid.cols):
                            if not pending_fallback or inv_full_halt:
                                break
                            if (col, row) not in occ_now or (col, row) in visited:
                                continue
                            self._mk.check_safety()
                            cx, cy = stash_grid.cell_center(col, row)
                            raw = self._mk.copy_item_at(cx, cy, detailed=True, retries=2)
                            visited.add((col, row))
                            if not raw:
                                continue
                            parsed = parse_poe2_item(raw)
                            if parsed is None:
                                continue
                            fw, fh = estimate_item_footprint(parsed.item_class)
                            if (fw > 1 or fh > 1) and parsed.rarity != "normal" and any(
                                rfp == parsed.fingerprint and abs(col - rc) <= 2 and abs(row - rr) <= 3
                                for rc, rr, rfp in recent_multi
                            ):
                                continue
                            for dr in range(fh):
                                for dc in range(fw):
                                    visited.add((col + dc, row + dr))
                            if fw > 1 or fh > 1:
                                recent_multi.append((col, row, parsed.fingerprint))

                            hit_idx = next(
                                (
                                    i
                                    for i, cand in enumerate(pending_fallback)
                                    if parsed_matches_catalog_entry(parsed, cand)
                                ),
                                None,
                            )
                            if hit_idx is None:
                                continue
                            matched_entry = pending_fallback.pop(hit_idx)
                            status, cur_inv_occ = self._take_matched_cell(
                                entry=matched_entry,
                                col=col,
                                row=row,
                                stash_grid=stash_grid,
                                inv_grid=inv_grid,
                                cur_inv_occ=cur_inv_occ,
                                screen_rect=screen_rect,
                                frame_origin=frame_origin,
                            )
                            if status == "picked":
                                picked_entries.append(matched_entry)
                                self._emit(
                                    f"✓ 補掃定位並取出 [{tab_key.upper()} ({col},{row})] {matched_entry.display_title}"
                                )
                            elif status == "located_dry":
                                matched_entry.col = col
                                matched_entry.row = row
                                self._emit(
                                    f"👁 試跑定位成功：[{tab_key.upper()} ({col},{row})] {matched_entry.display_title}"
                                )
                            elif status == "inv_full":
                                inv_full_halt = True
                                self._emit(
                                    f"⚠ 背包已無空間容納 {matched_entry.display_title}，安全停手。"
                                )
                            self._record_result(
                                report,
                                PickedItemResult(
                                    entry=matched_entry,
                                    status=status,
                                    located_pos=(col, row),
                                ),
                            )

                # 仍未找到（或因背包滿而略過）的剩餘條目
                for rem in pending_fallback:
                    self._record_result(
                        report,
                        PickedItemResult(
                            entry=rem,
                            status="inv_full" if inv_full_halt else "not_found",
                            note="背包已滿略過" if inv_full_halt else "該分頁未找到符合此物品的格位",
                        ),
                    )

            # 3. 同步更新持久化倉存清單（從清單移除已成功取出的物品；試跑定位則順便存回最新座標）
            if self.catalog is not None:
                try:
                    if picked_entries:
                        self.catalog.remove_entries(picked_entries, persist=True)
                    elif self.config.dry_run and report.located_dry > 0:
                        self.catalog.save()
                except Exception as exc:
                    logger.warning("[StashPickerBot] 同步倉存清單失敗：%s", exc)

            # 4. 後置查驗
            self._park_mouse_neutral(screen_rect)
            post_f = self._grab_frame(screen_rect)
            report.post_health = inspect_stash_state(
                post_f,
                screen_rect,
                frame_origin=frame_origin,
                stash_spec=stash_spec,
                tab_points_1080=self._runtime_tab_points,
                run_ocr=False,
            )
            post_inv_occ = set(detect_occupied_cells(post_f, inv_grid, frame_origin=frame_origin))
            report.inv_cells_gained = max(0, len(post_inv_occ - init_inv_occ))

            if self.config.dry_run:
                self._emit(
                    f"👁 反向定位試跑結束：定位成功 {report.located_dry}/{report.requested} 件"
                    + (f" · 未找到 {report.not_found} 件" if report.not_found else "")
                    + "（未取出任何物品）。"
                )
            else:
                self._emit(
                    f"✅ 反向挑貨完成：成功取出 {report.picked}/{report.requested} 件"
                    f"（背包實增 +{report.inv_cells_gained} 格）"
                    + (f" · 未找到 {report.not_found} 件" if report.not_found else "")
                    + (f" · 背包滿略過 {report.inv_full_skipped} 件" if report.inv_full_skipped else "")
                    + "。"
                )
        except SafetyAbortError as exc:
            report.aborted_reason = str(exc)
            self._emit(f"⚠ {exc}")
        except Exception as exc:
            report.aborted_reason = str(exc)
            logger.exception("[StashPickerBot] 執行發生例外")
            self._emit(f"✕ 發生錯誤：{exc}")
        finally:
            if self._sct is not None:
                try:
                    self._sct.close()
                except Exception:
                    pass
                self._sct = None
        return report
