"""
automation/follow_controller.py
Auto-Follow v2 自動跟隨控制器（零改檔・雙訊號混合架構）

核心流程：
  1. 透過 SharedFollowVision（或本機 HybridFollowVision）取得雙訊號觀測：
     主畫面 P1/P2 頭頂標籤（高精度）+ 原版小地圖 × 與藍白牆線（繞牆／備援）。
  2. 視線無牆（is_direct_path_clear）時以主畫面高精度向量直走（following_direct）；
     偵測隔牆時執行高速距離場 A* + LOS 拉直繞行（following_astar）。
  3. 持續推桿卻原地卡住時，觸發卡牆自動側移脫困（recovering_stuck）。
  4. 遠距閃現（Smart Blink）沿實際可行進前瞻方向瞄準，避免對牆空閃。
  5. 搖桿平滑與記憶皆採時間常數（dt-aware），不同刷新率下手感一致。
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

import cv2
import numpy as np

from ai.pathfinder import find_path_on_minimap, is_direct_path_clear
from core.constants import BUTTON_NAME_TO_CONST
from core.gamepad_manager import GamepadManager
from vision.follow_types import (
    DEFAULT_MINIMAP_REGION,
    MINIMAP_TO_SCREEN_SCALE,
    FollowObservation,
    Point,
)
from vision.hybrid_tracker import HybridFollowVision
from vision.shared_follow_vision import SharedFollowVision, capture_screen_once
from vision.vital_globe_detector import is_game_hud_visible

logger = logging.getLogger(__name__)


# ── UI 狀態顯示對照 ───────────────────────────────────────────────────

STATUS_TEXT: dict[str, str] = {
    "following_direct": "跟隨中（直走）",
    "following_astar":  "跟隨中（繞牆）",
    "recovering_stuck": "卡牆脫困中",
    "at_target":        "已到達目標",
    "paused_menu":      "介面開啟（已暫停）",
    "paused_macro":     "巨集禮讓中（暫停）",
    "paused_focus":     "非遊戲視窗（暫停）",
    "coasting":         "維持方向（短暫失明）",
    "no_target":        "找不到目標",
    "no_self":          "找不到自身",
    "lost_timeout":     "偵測逾時已停止",
    "stopped":          "已停止",
    "error":            "錯誤",
}

STATUS_COLOR: dict[str, tuple[str, str]] = {
    "following_direct": ("#1A5A20", "#55FF55"),
    "following_astar":  ("#125A48", "#38E8B8"),
    "recovering_stuck": ("#5A4A10", "#F0C840"),
    "at_target":        ("#1A5A9A", "#3A9AE0"),
    "paused_menu":      ("#3B3A54", "#A78BFA"),
    "paused_macro":     ("#3B3A54", "#F3D18E"),
    "paused_focus":     ("#3B3A54", "#94A3B8"),
    "coasting":         ("#1A4A35", "#44DD88"),
    "no_target":        ("#8A5A00", "#D4920A"),
    "no_self":          ("#8A5A00", "#D4920A"),
    "lost_timeout":     ("#6A4A10", "#E8A020"),
    "stopped":          ("#4A2020", "#502828"),
    "error":            ("#8A1010", "#D44040"),
}

FOLLOW_ROLE_LABELS: dict[str, str] = {
    "p2_follows_p1": "P2 跟隨 P1（青藍追橘黃）",
    "p1_follows_p2": "P1 跟隨 P2（橘黃追青藍）",
}

FOLLOW_STANCE_LABELS: dict[str, str] = {
    "tight": "緊貼光環（預設）",
    "safe_behind": "後方安全站位（防重疊吃招）",
}


@dataclass
class FollowState:
    """on_update 回呼與偵錯／回報使用的單幀狀態物件。"""

    self_pos: Optional[Point] = None               # 小地圖座標（若有）
    target_pos: Optional[Point] = None             # 小地圖座標（若有）
    self_screen_pos: Optional[Point] = None        # 1080p 主畫面腳底座標（若有）
    target_screen_pos: Optional[Point] = None      # 1080p 主畫面腳底座標（若有）
    source: str = "lost"                           # hybrid | screen_only | minimap_only | lost
    path: List[Point] = field(default_factory=list)
    distance: float = 0.0                          # 統一為 1080p 主畫面等效距離（px）
    status: str = "stopped"
    fps: float = 0.0
    path_margin: int = 0
    frame_bgr: Optional[np.ndarray] = None
    blink_enabled: bool = False
    blink_cooldown_remaining: float = 0.0
    stick_x: Optional[float] = None
    stick_y: Optional[float] = None
    analyze_ms: float = 0.0
    find_path_ms: float = 0.0
    self_jump_rejected: bool = False
    stuck_recovering: bool = False


class FollowController:
    """Auto-Follow v2 雙訊號混合跟隨控制器。"""

    def __init__(self, manager: GamepadManager) -> None:
        self._manager = manager
        self._stop_evt = threading.Event()
        self._role_lock = threading.RLock()
        self._thread: threading.Thread | None = None

        # ── 角色與輸出設定 ───────────────────────────────────────────
        self.follow_role: str = "p2_follows_p1"    # "p2_follows_p1" | "p1_follows_p2"
        self.controller: int = 1                   # 0-based 虛擬手把槽位
        self.minimap_region: dict[str, int] = dict(DEFAULT_MINIMAP_REGION)
        self.minimap_palette: str = "vanilla"

        # ── 距離與移動手感（統一以 1080p 螢幕像素為基準）──────────────
        self.stop_distance_px: float = 130.0       # 約等於 15 px 小地圖距離
        self.resume_hysteresis_px: float = 65.0    # 到點後需拉開至此距離才重新移動
        self.follow_stance: str = "tight"          # "tight" | "safe_behind"
        self.stance_offset_px: float = 180.0       # 後方安全站位偏移距離（1080p px）
        self.update_fps: float = 12.0
        self.stick_magnitude: float = 1.0
        self.stick_smoothing_sec: float = 0.08     # 時間常數（秒）；0=關閉平滑
        self.invert_y: bool = False

        # ── 尋路參數（小地圖尺度）────────────────────────────────────
        self.grid_scale: int = 3
        self.wall_margin_px: int = 8
        self.lookahead_px: int = 18

        # ── 失明保護與逾時 ───────────────────────────────────────────
        self.lost_timeout_sec: float = 0.0         # 預設 0（永不自停，失明歸零搖桿待命並於重見後自動恢復）
        self.coast_stick_sec: float = 0.8
        self.auto_pause_on_menu: bool = False      # 開啟全螢幕介面（倉庫／天賦／輿圖）自動暫停

        # ── 卡牆偵測與脫困 ───────────────────────────────────────────
        self.stuck_recovery_enabled: bool = True
        self.stuck_timeout_sec: float = 1.2
        self.stuck_min_move_px: float = 28.0       # 1080p 螢幕像素位移門檻
        self.stuck_sidestep_sec: float = 0.45
        self.stuck_sidestep_angle_deg: float = 75.0

        # ── 路徑感知遠距閃現 ─────────────────────────────────────────
        self.blink_enabled: bool = False
        self.blink_button: str = "B"
        self.blink_min_distance_px: float = 450.0  # 1080p 螢幕等效距離
        self.blink_distance_hysteresis_px: float = 80.0
        self.blink_cooldown_sec: float = 2.0
        self.blink_press_ms: int = 80
        self.blink_face_sec: float = 0.16

        # ── 預覽／共用視覺／回報 ─────────────────────────────────────
        self.include_preview_frame: bool = False
        self.shared_vision: SharedFollowVision | None = None
        self.reporter: object | None = None

        # ── 內部執行狀態（每輪 _loop 開頭重置）────────────────────────
        self._astar_walk_cache: dict = {}
        self._last_stick_xy: Optional[Tuple[float, float]] = None
        self._smoothed_stick_xy: Optional[Tuple[float, float]] = None
        self._last_process_at: Optional[float] = None
        self._coast_started_at: Optional[float] = None
        self._last_leader_pt: Optional[Tuple[float, float]] = None
        self._leader_dir: Optional[Tuple[float, float]] = None
        self._menu_absent_streak: int = 0
        self._holding_at_target: bool = False
        self._external_paused: bool = False
        self._external_pause_reason: str = "paused_macro"

        self._last_blink_at: Optional[float] = None
        self._blink_release_at: Optional[float] = None
        self._blink_aim_started_at: Optional[float] = None
        self._blink_distance_armed: bool = True

        self._stuck_anchor_pos: Optional[Point] = None
        self._stuck_anchor_dist: float = 0.0
        self._stuck_anchor_at: Optional[float] = None
        self._stuck_recover_until: Optional[float] = None
        self._stuck_recover_dir: Optional[Tuple[float, float]] = None
        self._stuck_side_sign: float = 1.0

        # ── 回呼 ─────────────────────────────────────────────────────
        self.on_update: Callable[[FollowState], None] | None = None
        self.on_finished: Callable[[], None] | None = None
        self.on_error: Callable[[str], None] | None = None

    @property
    def map_width(self) -> int:
        return int(self.minimap_region.get("width", DEFAULT_MINIMAP_REGION["width"]))

    @property
    def map_height(self) -> int:
        return int(self.minimap_region.get("height", DEFAULT_MINIMAP_REGION["height"]))

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, controller: int | None = None) -> None:
        if self.is_running:
            return
        with self._role_lock:
            if controller is not None:
                self.controller = controller
        self._stop_evt.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="FollowController"
        )
        self._thread.start()

    def switch_role(self, *, follow_role: str, controller: int) -> None:
        """
        執行期無縫切換跟隨角色與輸出手把（供 F9 切換主控 P1 ↔ P2 時呼叫）。
        立即歸零舊手把搖桿與閃現按鍵，並重置平滑／卡牆狀態，無須重啟執行緒。
        """
        with self._role_lock:
            old_ctrl = self.controller
            if old_ctrl == controller and self.follow_role == follow_role:
                return
            self._release_blink_immediate()
            try:
                self._manager.joystick_move(old_ctrl, 0.0, 0.0, stick="left")
            except Exception:
                pass
            self.follow_role = follow_role
            self.controller = int(controller)
            self._last_stick_xy = None
            self._smoothed_stick_xy = None
            self._coast_started_at = None
            self._holding_at_target = False
            self._reset_stuck_state()

    @property
    def is_externally_paused(self) -> bool:
        with self._role_lock:
            return self._external_paused

    def set_external_pause(self, paused: bool, *, reason: str = "paused_macro") -> None:
        """
        執行緒安全的零延遲外部暫停／恢復（供巨集禮讓與前景視窗保護使用）。
        不停止執行緒、不重建 SharedFollowVision，徹底杜絕快速連發巨集時的停止競態條件。
        """
        with self._role_lock:
            new_p = bool(paused)
            if new_p:
                self._external_pause_reason = reason if reason in STATUS_TEXT else "paused_macro"
            if new_p and not self._external_paused:
                self._external_paused = True
                self._release_blink_immediate()
                self._reset_stick()
                self._last_stick_xy = None
                self._smoothed_stick_xy = None
                self._coast_started_at = None
                self._holding_at_target = False
                self._reset_stuck_state()
            elif not new_p and self._external_paused:
                self._external_paused = False
                self._last_process_at = None
                self._holding_at_target = False
                self._reset_stuck_state()
        sv = self.shared_vision
        if sv is not None and hasattr(sv, "set_paused"):
            sv.set_paused(bool(paused) and reason == "paused_focus")

    def stop(self, *, join: bool = False, join_timeout: float = 1.0) -> None:
        self._stop_evt.set()
        with self._role_lock:
            self._external_paused = False
        self._release_blink_immediate()
        self._reset_runtime_state()
        self._reset_stick()
        if join and self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=join_timeout)

    def close(self) -> None:
        self.stop()

    def _reset_runtime_state(self) -> None:
        self._last_stick_xy = None
        self._smoothed_stick_xy = None
        self._last_process_at = None
        self._coast_started_at = None
        self._last_leader_pt = None
        self._leader_dir = None
        self._menu_absent_streak = 0
        self._holding_at_target = False
        self._last_blink_at = None
        self._blink_release_at = None
        self._blink_aim_started_at = None
        self._blink_distance_armed = True
        self._reset_stuck_state()

    def _reset_stuck_state(self) -> None:
        self._stuck_anchor_pos = None
        self._stuck_anchor_dist = 0.0
        self._stuck_anchor_at = None
        self._stuck_recover_until = None
        self._stuck_recover_dir = None

    # ── 主迴圈 ───────────────────────────────────────────────────────

    def _loop(self) -> None:
        interval = 1.0 / max(self.update_fps, 1.0)
        fps_alpha = 0.3
        smoothed_fps = self.update_fps

        shared = self.shared_vision
        local_vision: HybridFollowVision | None = None
        if shared is not None:
            shared.set_minimap_region(self.minimap_region)
            shared.set_minimap_palette(self.minimap_palette)
            if hasattr(shared, "set_target_fps"):
                shared.set_target_fps(self.update_fps)
            if hasattr(shared, "set_paused"):
                shared.set_paused(False)
            shared.attach()
        else:
            local_vision = HybridFollowVision(
                minimap_region=self.minimap_region,
                path_wall_downsample=max(1, int(self.grid_scale)),
                minimap_palette=self.minimap_palette,
            )

        self._reset_runtime_state()
        lost_since: Optional[float] = None
        idle_at_target_since: Optional[float] = None
        prof_env = os.environ.get("AUTO_POE2_PROFILE_FOLLOW", "").strip().lower()
        profile_follow = prof_env in ("1", "true", "yes")
        report_active = self.reporter is not None and getattr(
            self.reporter, "active", False
        )
        prof_acc = {"analyze": 0.0, "find_path": 0.0, "frames": 0, "fp_calls": 0}
        prof_last_print = time.perf_counter()

        try:
            while not self._stop_evt.is_set():
                t0 = time.perf_counter()
                with self._role_lock:
                    ext_paused = self._external_paused
                    ext_reason = self._external_pause_reason
                if ext_paused:
                    lost_since = None
                    paused_st = FollowState(
                        source="pause",
                        status=ext_reason,
                        fps=0.0,
                        blink_enabled=self.blink_enabled,
                    )
                    if self.on_update:
                        self.on_update(paused_st)
                    self._stop_evt.wait(min(interval, 0.05))
                    continue

                try:
                    ta0 = time.perf_counter()
                    if shared is not None:
                        frame, obs = shared.get_latest()
                    else:
                        assert local_vision is not None
                        frame = capture_screen_once()
                        obs = local_vision.analyze(
                            frame, path_wall_downsample=max(1, int(self.grid_scale))
                        )
                    analyze_ms = (time.perf_counter() - ta0) * 1000.0
                    if profile_follow:
                        prof_acc["analyze"] += analyze_ms / 1000.0
                        prof_acc["frames"] += 1

                    if self.auto_pause_on_menu and frame is not None:
                        if not is_game_hud_visible(frame):
                            self._menu_absent_streak += 1
                            if self._menu_absent_streak >= 3:
                                self._reset_stick()
                                self._last_stick_xy = None
                                self._smoothed_stick_xy = None
                                self._reset_stuck_state()
                                lost_since = None
                                paused_st = FollowState(
                                    source="menu",
                                    status="paused_menu",
                                    fps=round(smoothed_fps, 1),
                                    blink_enabled=self.blink_enabled,
                                )
                                if self.on_update:
                                    self.on_update(paused_st)
                                sleep_t = interval - (time.perf_counter() - t0)
                                if sleep_t > 0:
                                    self._stop_evt.wait(sleep_t)
                                continue
                        else:
                            self._menu_absent_streak = 0

                    fstate = self._process(
                        obs, now=time.perf_counter(), profile_find_path=profile_follow, prof_acc=prof_acc
                    )
                    fstate.analyze_ms = round(analyze_ms, 2)
                    self._attach_stick_to_state(fstate)

                    now = time.perf_counter()
                    lim = float(self.lost_timeout_sec)
                    if lim > 0 and fstate.status in ("no_self", "no_target"):
                        if lost_since is None:
                            lost_since = now
                        elif now - lost_since >= lim:
                            elapsed = now - t0
                            smoothed_fps = (
                                fps_alpha / max(elapsed, 1e-3)
                                + (1.0 - fps_alpha) * smoothed_fps
                            )
                            lost_state = FollowState(
                                self_pos=fstate.self_pos,
                                target_pos=fstate.target_pos,
                                self_screen_pos=fstate.self_screen_pos,
                                target_screen_pos=fstate.target_screen_pos,
                                source=fstate.source,
                                distance=fstate.distance,
                                status="lost_timeout",
                                fps=round(smoothed_fps, 1),
                                analyze_ms=fstate.analyze_ms,
                                find_path_ms=fstate.find_path_ms,
                            )
                            self._attach_stick_to_state(lost_state)
                            if self.include_preview_frame or report_active:
                                lost_state.frame_bgr = self._draw_overlay(
                                    frame, obs, lost_state
                                )
                            if report_active:
                                self._emit_report(frame, obs, lost_state)
                            if self.on_update:
                                self.on_update(lost_state)
                            self._stop_evt.set()
                            continue
                    elif fstate.status in (
                        "following_direct",
                        "following_astar",
                        "recovering_stuck",
                        "at_target",
                    ):
                        lost_since = None

                    elapsed = time.perf_counter() - t0
                    smoothed_fps = (
                        fps_alpha / max(elapsed, 1e-3)
                        + (1.0 - fps_alpha) * smoothed_fps
                    )
                    fstate.fps = round(smoothed_fps, 1)

                    if self.include_preview_frame or report_active:
                        fstate.frame_bgr = self._draw_overlay(frame, obs, fstate)
                    else:
                        fstate.frame_bgr = None

                    if report_active:
                        self._emit_report(frame, obs, fstate)
                    if self.on_update:
                        self.on_update(fstate)

                    # 副手穩定停步到位超過 1.5 秒時自動微降頻省電，一拉開距離立刻全速恢復
                    if fstate.status == "at_target":
                        if idle_at_target_since is None:
                            idle_at_target_since = time.perf_counter()
                    else:
                        idle_at_target_since = None

                    if profile_follow and prof_acc["frames"] > 0:
                        nowp = time.perf_counter()
                        if nowp - prof_last_print >= 5.0:
                            n = max(1, prof_acc["frames"])
                            nfp = prof_acc["fp_calls"]
                            fp_str = (
                                f"avg_find_path_ms={prof_acc['find_path']/max(1,nfp)*1000:.2f} (n={nfp})"
                                if nfp
                                else "find_path=0 calls"
                            )
                            logger.info(
                                "[AUTO_POE2_PROFILE_FOLLOW] frames=%d avg_analyze_ms=%.2f %s",
                                prof_acc["frames"],
                                prof_acc["analyze"] / n * 1000.0,
                                fp_str,
                            )
                            prof_acc = {
                                "analyze": 0.0,
                                "find_path": 0.0,
                                "frames": 0,
                                "fp_calls": 0,
                            }
                            prof_last_print = nowp

                except Exception as exc:
                    if self.on_error:
                        self.on_error(str(exc))

                cur_interval = 1.0 / max(self.update_fps, 1.0)
                if (
                    idle_at_target_since is not None
                    and (time.perf_counter() - idle_at_target_since) >= 1.5
                ):
                    cur_interval = min(0.20, cur_interval * 1.8)
                sleep_t = cur_interval - (time.perf_counter() - t0)
                if sleep_t > 0:
                    self._stop_evt.wait(sleep_t)
        finally:
            if shared is not None:
                if hasattr(shared, "set_paused"):
                    shared.set_paused(False)
                shared.detach()

        if self.reporter is not None and getattr(self.reporter, "active", False):
            try:
                self.reporter.finish_session("stopped")
            except Exception:
                pass

        self._release_blink_immediate()
        self._reset_runtime_state()
        self._reset_stick()
        if self.on_finished:
            self.on_finished()

    def _emit_report(
        self, frame: np.ndarray, obs: FollowObservation, state: FollowState
    ) -> None:
        try:
            self.reporter.on_frame(
                self,
                frame,
                obs.wall_mask,
                state,
                analyze_ms=state.analyze_ms,
                find_path_ms=state.find_path_ms,
            )
        except Exception:
            pass

    # ── 核心決策 ─────────────────────────────────────────────────────

    def _process(
        self,
        obs: FollowObservation,
        *,
        now: Optional[float] = None,
        profile_find_path: bool = False,
        prof_acc: dict | None = None,
    ) -> FollowState:
        with self._role_lock:
            return self._process_locked(
                obs,
                now=now,
                profile_find_path=profile_find_path,
                prof_acc=prof_acc,
            )

    def _process_locked(
        self,
        obs: FollowObservation,
        *,
        now: Optional[float] = None,
        profile_find_path: bool = False,
        prof_acc: dict | None = None,
    ) -> FollowState:
        ts = time.perf_counter() if now is None else float(now)
        dt = (
            max(1e-3, min(0.5, ts - self._last_process_at))
            if self._last_process_at is not None
            else (1.0 / max(self.update_fps, 1.0))
        )
        self._last_process_at = ts

        self_scr, tgt_scr, self_mm, tgt_mm, self_jump_rej = obs.get_role_positions(
            self.follow_role
        )

        fs = FollowState(
            self_pos=self_mm.pos if self_mm else None,
            target_pos=tgt_mm.pos if tgt_mm else None,
            self_screen_pos=self_scr.pos if self_scr else None,
            target_screen_pos=tgt_scr.pos if tgt_scr else None,
            source=obs.source,
            self_jump_rejected=self_jump_rej,
            blink_enabled=self.blink_enabled,
            blink_cooldown_remaining=self._blink_cooldown_remaining(ts),
        )

        scr_ready = (
            self_scr is not None
            and tgt_scr is not None
            and self_scr.method != "memory"
            and tgt_scr.method != "memory"
        )
        mm_ready = (
            self_mm is not None
            and tgt_mm is not None
            and self_mm.method != "memory"
            and tgt_mm.method != "memory"
        )

        # 若雙源皆無有效即時雙人點，進入失明 coast / 歸桿
        if not scr_ready and not mm_ready:
            has_any_self = (self_scr is not None and self_scr.method != "memory") or (
                self_mm is not None and self_mm.method != "memory"
            )
            kind = "no_target" if has_any_self else "no_self"
            self._reset_stuck_state()
            return self._handle_blind(fs, kind, ts)

        # 統一 1080p 螢幕等效距離 + 更新領隊行進方向（供後方安全站位用）
        if scr_ready:
            assert self_scr is not None and tgt_scr is not None
            leader_dist = math.hypot(
                tgt_scr.pos[0] - self_scr.pos[0], tgt_scr.pos[1] - self_scr.pos[1]
            )
            track_self_pt = self_scr.pos
            self._update_leader_heading((float(tgt_scr.pos[0]), float(tgt_scr.pos[1])))
        else:
            assert self_mm is not None and tgt_mm is not None
            leader_dist = (
                math.hypot(
                    tgt_mm.pos[0] - self_mm.pos[0], tgt_mm.pos[1] - self_mm.pos[1]
                )
                * MINIMAP_TO_SCREEN_SCALE
            )
            track_self_pt = (
                int(round(self_mm.pos[0] * MINIMAP_TO_SCREEN_SCALE)),
                int(round(self_mm.pos[1] * MINIMAP_TO_SCREEN_SCALE)),
            )
            self._update_leader_heading(
                (
                    float(tgt_mm.pos[0] * MINIMAP_TO_SCREEN_SCALE),
                    float(tgt_mm.pos[1] * MINIMAP_TO_SCREEN_SCALE),
                )
            )

        # 後方安全站位錨點（僅於無牆直走時套用，避免把錨點推入牆內）
        stance_anchor_scr: Optional[Point] = None
        if (
            self.follow_stance == "safe_behind"
            and scr_ready
            and self._leader_dir is not None
            and float(self.stance_offset_px) > 10.0
        ):
            assert tgt_scr is not None
            lx, ly = self._leader_dir
            off = float(self.stance_offset_px)
            # 退至領隊身後並微偏側邊 25%，避免與領隊共線吃同一發扇形／直線技能
            ax = int(round(tgt_scr.pos[0] - lx * off - ly * off * 0.25))
            ay = int(round(tgt_scr.pos[1] - ly * off + lx * off * 0.25))
            stance_anchor_scr = (ax, ay)

        dist = leader_dist
        if stance_anchor_scr is not None and self_scr is not None:
            anchor_dist = math.hypot(
                stance_anchor_scr[0] - self_scr.pos[0],
                stance_anchor_scr[1] - self_scr.pos[1],
            )
            dist = anchor_dist
        fs.distance = round(leader_dist, 1)

        # ── 到達與遲滯 ──
        resume_dist = float(self.stop_distance_px) + float(self.resume_hysteresis_px)
        if self._holding_at_target:
            if dist > resume_dist:
                self._holding_at_target = False
            else:
                return self._stop_at_target(fs, ts)

        if dist <= float(self.stop_distance_px):
            self._holding_at_target = True
            return self._stop_at_target(fs, ts)

        # ── 決定導航向量（直走 vs A* 繞牆）──
        nav_mode = "following_direct"
        dir_vec: Optional[Tuple[float, float]] = None

        use_minimap_walls = (
            mm_ready
            and obs.wall_mask is not None
            and obs.wall_mask.size > 1
        )

        if use_minimap_walls:
            assert self_mm is not None and tgt_mm is not None
            assert obs.wall_mask is not None
            wp_step = int(obs.wall_path_pixel_step or 1)
            clear = is_direct_path_clear(
                obs.wall_mask,
                self_mm.pos,
                tgt_mm.pos,
                grid_scale=self.grid_scale,
                wall_path_pixel_step=wp_step,
                clearance_px=max(2.0, float(self.wall_margin_px) * 0.4),
            )
            if clear:
                fs.path = [self_mm.pos, tgt_mm.pos]
                fs.path_margin = max(1, int(round(self.wall_margin_px / max(1, self.grid_scale))))
                nav_mode = "following_direct"
                if scr_ready:
                    assert self_scr is not None and tgt_scr is not None
                    aim_pt = stance_anchor_scr or tgt_scr.pos
                    dir_vec = self._unit_dir(self_scr.pos, aim_pt)
                else:
                    dir_vec = self._unit_dir(self_mm.pos, tgt_mm.pos)
            else:
                time_fp = profile_find_path or (
                    self.reporter is not None and getattr(self.reporter, "active", False)
                )
                tfp0 = time.perf_counter() if time_fp else 0.0
                path, used_margin = find_path_on_minimap(
                    obs.wall_mask,
                    self_mm.pos,
                    tgt_mm.pos,
                    grid_scale=self.grid_scale,
                    wall_margin_px=self.wall_margin_px,
                    wall_path_pixel_step=wp_step,
                    walkable_cache=self._astar_walk_cache,
                    smooth=True,
                )
                if time_fp:
                    fs.find_path_ms = round((time.perf_counter() - tfp0) * 1000.0, 2)
                if profile_find_path and prof_acc is not None:
                    prof_acc["find_path"] += fs.find_path_ms / 1000.0
                    prof_acc["fp_calls"] += 1
                fs.path = path
                fs.path_margin = used_margin
                next_wp = self._next_waypoint(path, self_mm.pos) or tgt_mm.pos
                dir_vec = self._unit_dir(self_mm.pos, next_wp)
                nav_mode = "following_astar"
        else:
            assert self_scr is not None and tgt_scr is not None
            aim_pt = stance_anchor_scr or tgt_scr.pos
            dir_vec = self._unit_dir(self_scr.pos, aim_pt)
            nav_mode = "following_direct"

        if dir_vec is None:
            self._reset_stick()
            self._last_stick_xy = None
            fs.status = "at_target"
            return fs

        # ── 卡牆偵測與側移脫困 ──
        stuck_vec = self._update_stuck_recovery(track_self_pt, dist, dir_vec, ts)
        if stuck_vec is not None:
            fs.stuck_recovering = True
            nav_mode = "recovering_stuck"
            dir_vec = stuck_vec

        # ── 路徑感知遠距閃現（脫困期間不觸發）──
        self._poll_blink_release(ts)
        blink_controls = False
        if not fs.stuck_recovering:
            blink_controls = self._handle_blink(ts, dist, dir_vec)
        fs.blink_cooldown_remaining = self._blink_cooldown_remaining(ts)

        if blink_controls:
            sticks = self._last_stick_xy
        else:
            sticks = self._apply_direction(dir_vec, dt)

        self._last_stick_xy = sticks
        self._coast_started_at = None
        fs.status = nav_mode
        return fs

    def _stop_at_target(self, fs: FollowState, now: float) -> FollowState:
        fs.status = "at_target"
        self._last_stick_xy = None
        self._smoothed_stick_xy = None
        self._coast_started_at = None
        self._blink_aim_started_at = None
        self._reset_stuck_state()
        self._reset_stick()
        fs.blink_cooldown_remaining = self._blink_cooldown_remaining(now)
        return fs

    def _handle_blind(self, fs: FollowState, kind: str, now: float) -> FollowState:
        fs.status = kind
        coast = float(self.coast_stick_sec)
        if coast <= 0.0 or self._last_stick_xy is None:
            self._coast_started_at = None
            self._reset_stick()
            return fs

        if self._coast_started_at is None:
            self._coast_started_at = now

        if now - self._coast_started_at <= coast:
            sx, sy = self._last_stick_xy
            try:
                self._manager.joystick_move(self.controller, sx, sy, stick="left")
            except Exception:
                pass
            fs.status = "coasting"
            return fs

        self._reset_stick()
        self._last_stick_xy = None
        self._smoothed_stick_xy = None
        self._coast_started_at = None
        fs.status = kind
        return fs

    # ── 卡牆偵測與脫困 ───────────────────────────────────────────────

    def _update_stuck_recovery(
        self,
        self_pt: Point,
        dist: float,
        base_dir: Tuple[float, float],
        now: float,
    ) -> Optional[Tuple[float, float]]:
        if not self.stuck_recovery_enabled:
            self._reset_stuck_state()
            return None

        # 正在執行側移脫困
        if self._stuck_recover_until is not None:
            if now < self._stuck_recover_until and self._stuck_recover_dir is not None:
                return self._stuck_recover_dir
            self._stuck_recover_until = None
            self._stuck_recover_dir = None
            self._stuck_anchor_pos = self_pt
            self._stuck_anchor_dist = dist
            self._stuck_anchor_at = now
            return None

        if self._stuck_anchor_pos is None or self._stuck_anchor_at is None:
            self._stuck_anchor_pos = self_pt
            self._stuck_anchor_dist = dist
            self._stuck_anchor_at = now
            return None

        moved = math.hypot(
            self_pt[0] - self._stuck_anchor_pos[0],
            self_pt[1] - self._stuck_anchor_pos[1],
        )
        dist_progress = self._stuck_anchor_dist - dist
        if moved >= float(self.stuck_min_move_px) or dist_progress >= float(self.stuck_min_move_px) * 0.7:
            self._stuck_anchor_pos = self_pt
            self._stuck_anchor_dist = dist
            self._stuck_anchor_at = now
            return None

        if (now - self._stuck_anchor_at) >= float(self.stuck_timeout_sec):
            # 觸發側移脫困：交替左右旋轉 ±75°
            rad = math.radians(self.stuck_sidestep_angle_deg) * self._stuck_side_sign
            self._stuck_side_sign = -self._stuck_side_sign
            cos_a, sin_a = math.cos(rad), math.sin(rad)
            rx = base_dir[0] * cos_a - base_dir[1] * sin_a
            ry = base_dir[0] * sin_a + base_dir[1] * cos_a
            self._stuck_recover_dir = (rx, ry)
            self._stuck_recover_until = now + max(0.15, float(self.stuck_sidestep_sec))
            return self._stuck_recover_dir

        return None

    # ── 搖桿與方向向量 ───────────────────────────────────────────────

    @staticmethod
    def _unit_dir(p0: Point, p1: Point) -> Optional[Tuple[float, float]]:
        dx = float(p1[0] - p0[0])
        dy = float(p1[1] - p0[1])
        d = math.hypot(dx, dy)
        if d < 1e-3:
            return None
        return (dx / d, dy / d)

    def _next_waypoint(self, path: List[Point], self_pos: Point) -> Optional[Point]:
        if len(path) < 2:
            return None
        sx, sy = self_pos
        for pt in path[1:]:
            if math.hypot(pt[0] - sx, pt[1] - sy) >= float(self.lookahead_px):
                return pt
        return path[-1]

    def _update_leader_heading(self, pt: Tuple[float, float]) -> None:
        """以平滑位移估計領隊行進方向（供後方安全站位模式計算身後錨點）。"""
        if self._last_leader_pt is None:
            self._last_leader_pt = pt
            return
        dx = pt[0] - self._last_leader_pt[0]
        dy = pt[1] - self._last_leader_pt[1]
        step = math.hypot(dx, dy)
        if step < 18.0:
            return
        self._last_leader_pt = pt
        ux, uy = dx / step, dy / step
        if self._leader_dir is None:
            self._leader_dir = (ux, uy)
        else:
            nx = self._leader_dir[0] * 0.65 + ux * 0.35
            ny = self._leader_dir[1] * 0.65 + uy * 0.35
            nd = math.hypot(nx, ny)
            if nd > 1e-3:
                self._leader_dir = (nx / nd, ny / nd)

    def _dir_to_stick(self, dir_vec: Tuple[float, float]) -> Tuple[float, float]:
        ux, uy = dir_vec
        stick_x = ux * self.stick_magnitude
        stick_y_raw = -uy
        if self.invert_y:
            stick_y_raw = -stick_y_raw
        stick_y = stick_y_raw * self.stick_magnitude
        return (max(-1.0, min(1.0, stick_x)), max(-1.0, min(1.0, stick_y)))

    def _apply_stick_smoothing(
        self, raw: Tuple[float, float], dt: float
    ) -> Tuple[float, float]:
        tau = max(0.0, float(self.stick_smoothing_sec))
        if tau <= 1e-4 or self._smoothed_stick_xy is None:
            self._smoothed_stick_xy = raw
            return raw

        alpha = 1.0 - math.exp(-max(1e-3, dt) / tau)
        px, py = self._smoothed_stick_xy
        sx = px + alpha * (raw[0] - px)
        sy = py + alpha * (raw[1] - py)

        # 重新歸一化至目標幅度，避免急轉彎時搖桿暫時縮短掉速
        mag = math.hypot(sx, sy)
        target_mag = max(0.05, min(1.0, float(self.stick_magnitude)))
        if mag > 1e-3:
            sx = (sx / mag) * target_mag
            sy = (sy / mag) * target_mag
        smoothed = (max(-1.0, min(1.0, sx)), max(-1.0, min(1.0, sy)))
        self._smoothed_stick_xy = smoothed
        return smoothed

    def _apply_direction(
        self, dir_vec: Tuple[float, float], dt: float
    ) -> Tuple[float, float]:
        raw = self._dir_to_stick(dir_vec)
        sx, sy = self._apply_stick_smoothing(raw, dt)
        self._manager.joystick_move(self.controller, sx, sy, stick="left")
        return (sx, sy)

    def _face_direction(self, dir_vec: Tuple[float, float]) -> Optional[Tuple[float, float]]:
        sx, sy = self._dir_to_stick(dir_vec)
        try:
            self._manager.joystick_move(self.controller, sx, sy, stick="left")
        except Exception:
            return None
        return (sx, sy)

    def _reset_stick(self) -> None:
        try:
            self._manager.joystick_move(self.controller, 0.0, 0.0, stick="left")
        except Exception:
            pass

    def _attach_stick_to_state(self, fs: FollowState) -> None:
        if self._last_stick_xy is not None:
            fs.stick_x, fs.stick_y = self._last_stick_xy
        else:
            fs.stick_x = 0.0
            fs.stick_y = 0.0

    # ── 路徑感知遠距閃現 ─────────────────────────────────────────────

    def _blink_button_const(self) -> int:
        name = self.blink_button if self.blink_button in BUTTON_NAME_TO_CONST else "B"
        return BUTTON_NAME_TO_CONST[name]

    def _blink_cooldown_remaining(self, now: float) -> float:
        if not self.blink_enabled or self._last_blink_at is None:
            return 0.0
        cd = float(self.blink_cooldown_sec)
        if cd <= 0.0:
            return 0.0
        return max(0.0, round(cd - (now - self._last_blink_at), 2))

    def _update_blink_distance_arm(self, dist: float) -> None:
        min_d = float(self.blink_min_distance_px)
        hyst = max(0.0, float(self.blink_distance_hysteresis_px))
        if dist <= min_d:
            self._blink_distance_armed = False
        elif dist >= min_d + hyst:
            self._blink_distance_armed = True

    def _should_start_blink(self, dist: float, now: float) -> bool:
        if not self.blink_enabled:
            return False
        if self._blink_release_at is not None or self._blink_aim_started_at is not None:
            return False
        near_target = float(self.stop_distance_px) + float(self.resume_hysteresis_px)
        if dist <= near_target:
            return False
        self._update_blink_distance_arm(dist)
        if not self._blink_distance_armed:
            return False
        cd = float(self.blink_cooldown_sec)
        if cd > 0.0 and self._last_blink_at is not None and (now - self._last_blink_at) < cd:
            return False
        return True

    def _handle_blink(
        self,
        now: float,
        dist: float,
        aim_dir: Tuple[float, float],
    ) -> bool:
        """沿實際行進前瞻向量轉向並觸發閃現。"""
        self._poll_blink_release(now)

        if self._blink_aim_started_at is not None:
            sticks = self._face_direction(aim_dir)
            if sticks is not None:
                self._last_stick_xy = sticks
            if now - self._blink_aim_started_at >= max(0.0, float(self.blink_face_sec)):
                self._fire_blink(now)
                self._blink_aim_started_at = None
            return True

        if not self._should_start_blink(dist, now):
            return False

        self._blink_aim_started_at = now
        sticks = self._face_direction(aim_dir)
        if sticks is not None:
            self._last_stick_xy = sticks
        return True

    def _fire_blink(self, now: float) -> None:
        btn = self._blink_button_const()
        try:
            self._manager.press_button(self.controller, btn)
        except Exception:
            return
        self._blink_release_at = now + max(0.0, float(self.blink_press_ms) / 1000.0)
        self._last_blink_at = now

    def _poll_blink_release(self, now: float) -> None:
        if self._blink_release_at is not None and now >= self._blink_release_at:
            btn = self._blink_button_const()
            try:
                self._manager.release_button(self.controller, btn)
            except Exception:
                pass
            self._blink_release_at = None

    def _release_blink_immediate(self) -> None:
        self._blink_aim_started_at = None
        if self._blink_release_at is None:
            return
        btn = self._blink_button_const()
        try:
            self._manager.release_button(self.controller, btn)
        except Exception:
            pass
        self._blink_release_at = None

    # ── 預覽／偵錯疊圖 ───────────────────────────────────────────────

    def _draw_overlay(
        self,
        full_frame_bgr: np.ndarray,
        obs: FollowObservation,
        state: FollowState,
    ) -> np.ndarray:
        """
        繪製小地圖偵錯疊圖：原版牆線半透明高亮、A* 路徑、自身/目標點、搖桿方向箭頭與訊號源標籤。
        """
        reg = obs.minimap_region or self.minimap_region
        fh, fw = full_frame_bgr.shape[:2]
        x1 = max(0, min(int(reg.get("left", 1548)), fw - 1))
        y1 = max(0, min(int(reg.get("top", 5)), fh - 1))
        x2 = max(x1 + 1, min(x1 + int(reg.get("width", 362)), fw))
        y2 = max(y1 + 1, min(y1 + int(reg.get("height", 275)), fh))
        canvas = full_frame_bgr[y1:y2, x1:x2].copy()
        ch, cw = canvas.shape[:2]

        # 半透明疊加原版牆壁遮罩（便於核對牆線品質）
        if obs.wall_mask is not None and obs.wall_mask.size > 1:
            wm = cv2.resize(
                obs.wall_mask, (cw, ch), interpolation=cv2.INTER_NEAREST
            )
            wall_bool = wm > 0
            if np.any(wall_bool):
                tint = canvas.copy()
                tint[wall_bool] = (0, 210, 255)
                cv2.addWeighted(tint, 0.45, canvas, 0.55, 0.0, canvas)

        # 路徑線
        if len(state.path) > 1:
            pts = np.array(state.path, dtype=np.int32).reshape(-1, 1, 2)
            if state.status == "following_direct":
                cv2.polylines(canvas, [pts], False, (80, 255, 120), 2, cv2.LINE_AA)
            elif state.status == "recovering_stuck":
                cv2.polylines(canvas, [pts], False, (40, 210, 255), 2, cv2.LINE_AA)
            else:
                color = (30, 150, 255) if state.path_margin > 0 else (0, 80, 255)
                cv2.polylines(canvas, [pts], False, color, 2, cv2.LINE_AA)

        # 目標（紅底白框）與自身（綠底白框）
        if state.target_pos is not None:
            cv2.circle(canvas, state.target_pos, 7, (0, 35, 225), -1)
            cv2.circle(canvas, state.target_pos, 7, (255, 255, 255), 1)
        if state.self_pos is not None:
            cv2.circle(canvas, state.self_pos, 7, (0, 215, 65), -1)
            cv2.circle(canvas, state.self_pos, 7, (255, 255, 255), 1)

            # 繪製當前左搖桿推桿方向箭頭
            if state.stick_x is not None and state.stick_y is not None:
                sx, sy = float(state.stick_x), float(state.stick_y)
                if math.hypot(sx, sy) > 0.05:
                    dy = sy if self.invert_y else -sy
                    end_pt = (
                        int(state.self_pos[0] + sx * 24),
                        int(state.self_pos[1] + dy * 24),
                    )
                    cv2.arrowedLine(
                        canvas, state.self_pos, end_pt, (255, 255, 80), 2, tipLength=0.35
                    )

        badge = f"{state.source.upper()} | {state.status}"
        cv2.putText(
            canvas,
            badge,
            (6, ch - 8),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            (235, 240, 245),
            1,
            cv2.LINE_AA,
        )
        return canvas
