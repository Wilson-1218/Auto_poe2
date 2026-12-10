"""
automation/follow_controller.py
自動跟隨控制器

流程：
  1. MinimapAnalyzer.get_state() 取得自身 / 目標位置 + 牆壁 mask
  2. pathfinding A*  根據 wall_mask 計算繞牆路徑
  3. GamepadManager.joystick_move() 控制左搖桿走向下一個路徑點
  4. 距離 <= stop_distance 時停止並歸桿

座標系說明：
  小地圖 Y 軸向下（螢幕座標）。
  搖桿   Y 軸：+1 = 上，-1 = 下。
  預設：stick_y = -(dy / dist)，即小地圖向下 → 搖桿負 Y。
  若遊戲方向相反，可啟用 invert_y = True。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

import cv2
import numpy as np

from core.constants import BUTTON_NAME_TO_CONST
from core.gamepad_manager import GamepadManager
from vision.minimap_analyzer import MinimapAnalyzer, MinimapState
from vision.shared_minimap_analysis import SharedMinimapAnalysis
from vision.shared_minimap_grab import SharedMinimapGrabber

logger = logging.getLogger(__name__)


# ── 資料結構 ──────────────────────────────────────────────────────────

STATUS_TEXT: dict[str, str] = {
    "following":    "跟隨中",
    "at_target":    "已到達目標",
    "coasting":     "維持方向（短暫失明）",
    "no_target":    "找不到目標",
    "no_self":      "找不到自身",
    "lost_timeout": "偵測逾時已停止",
    "stopped":      "已停止",
    "error":        "錯誤",
}

STATUS_COLOR: dict[str, tuple[str, str]] = {
    "following":    ("#1A5A20", "#55FF55"),
    "at_target":    ("#1A5A9A", "#3A9AE0"),
    "coasting":     ("#1A4A35", "#44DD88"),
    "no_target":    ("#8A5A00", "#D4920A"),
    "no_self":      ("#8A5A00", "#D4920A"),
    "lost_timeout": ("#6A4A10", "#E8A020"),
    "stopped":      ("#4A2020", "#502828"),
    "error":        ("#8A1010", "#D44040"),
}


@dataclass
class FollowState:
    """
    on_update 回呼的資料承載物件，封裝每一次掃描結果。

    status 可能值：
        "following"    → 正在移動
        "at_target"    → 已到達目標（距離 <= stop_distance）
        "no_target"    → 找不到目標標記
        "no_self"      → 找不到自身標記
        "lost_timeout" → 連續無法偵測自身或目標超過 lost_timeout_sec，已自動停止
        "coasting"     → 短暫缺標記時維持上一幀左搖桿方向（見 coast_stick_sec）
        "stopped"      → 尚未啟動 / 已停止
        "error"        → 執行期錯誤
    """
    self_pos:     Optional[Tuple[int, int]]  = None
    target_pos:   Optional[Tuple[int, int]]  = None
    path:         List[Tuple[int, int]]      = field(default_factory=list)
    distance:     float                      = 0.0
    status:       str                        = "stopped"
    fps:          float                      = 0.0
    path_margin:  int                        = 0     # 本次 A* 實際使用的 margin（0=已降級）
    frame_bgr:    Optional[np.ndarray]       = None
    blink_enabled: bool                      = False
    blink_cooldown_remaining: float          = 0.0   # 秒；0 = 可觸發
    stick_x:      Optional[float]            = None
    stick_y:      Optional[float]            = None
    analyze_ms:   float                      = 0.0
    find_path_ms: float                      = 0.0
    self_jump_rejected: bool                  = False


# ── 控制器 ───────────────────────────────────────────────────────────

class FollowController:
    """
    自動跟隨控制器。

    用法::

        fc = FollowController(manager)
        fc.on_update  = lambda s: ...   # FollowState 回呼（背景執行緒呼叫）
        fc.start()
        ...
        fc.stop()
        fc.close()   # 應用程式退出時釋放 MinimapAnalyzer 資源
    """

    # 預設截圖區域（對應 MinimapAnalyzer 的預設值）
    _DEFAULT_CAPTURE_REGION: dict = {
        "top": 10, "left": 1562, "width": 344, "height": 251
    }

    def __init__(self, manager: GamepadManager) -> None:
        self._manager   = manager
        self._stop_evt  = threading.Event()
        self._thread: threading.Thread | None = None

        # ── 可調參數（可在 start() 前修改）────────────────────────────
        self.stop_distance:   float = 15.0
        self.resume_hysteresis_px: float = 8.0
        self.update_fps:      float = 8.0
        self.stick_magnitude: float = 1.0
        self.stick_smoothing_alpha: float = 0.25
        self.grid_scale:      int   = 3
        self.lookahead_px:    int   = 20
        self.wall_margin_px:  int   = 8      # A* 前對牆壁 mask 膨脹的像素數（遠離牆身）
        self.invert_y:        bool  = False
        self.controller:      int   = 1      # 預設控制器 2（0-indexed）
        # <= 0 表示關閉：連續 no_self / no_target 達此秒數則自動結束跟隨
        self.lost_timeout_sec: float = 30.0
        # <= 0 關閉：單幀缺自身/目標時，在秒數內維持上一有效跟隨的左搖桿向量
        self.coast_stick_sec: float = 1.0
        # 小地圖目標色 HSV 若偵測到兩塊以上明顯分離區域，改跟隨離自身較遠者
        self.target_pick_farthest_when_pair: bool = True
        # 自身色 HSV 多塊時，選重心最接近擷取區域中心者
        self.self_pick_closest_to_center_when_pair: bool = True
        # 主執行緒依「跟隨分頁可見或偵錯開啟」設為 True，才每幀產生 frame_bgr
        self.include_preview_frame: bool = False
        # 遠距閃現（可選）：距離 > blink_min_distance_px 時按 blink_button
        self.blink_enabled: bool = False
        self.blink_button: str = "B"
        self.blink_min_distance_px: float = 55.0
        self.blink_distance_hysteresis_px: float = 10.0
        self.blink_cooldown_sec: float = 2.0
        # 跟隨層：自身單幀跳變過濾（補強 MinimapAnalyzer 追蹤器）
        self.self_max_jump_px: float = 70.0
        self.self_jump_dist_delta_px: float = 35.0
        self.self_tracker_max_jump_px: float = 50.0
        self.self_tracker_jump_confirm: int = 6
        self.blink_press_ms: int = 80
        # 閃現前先朝目標推左搖桿的時間（讓角色轉向）
        self.blink_face_sec: float = 0.2

        # 跟隨迴圈內使用（每輪 _loop 開頭重置）
        self._last_stick_xy: Tuple[float, float] | None = None
        self._coast_started_at: float | None = None
        self._last_blink_at: float | None = None
        self._blink_release_at: float | None = None
        self._blink_aim_started_at: float | None = None
        self._holding_at_target: bool = False
        self._blink_distance_armed: bool = True
        self._smoothed_stick_xy: Tuple[float, float] | None = None
        self._last_valid_self_pos: Tuple[int, int] | None = None

        # ── 通用化設定：截圖區域與 HSV 閾值（None = 使用 MinimapAnalyzer 預設）──
        self.capture_region:    dict | None        = None
        self.self_hsv_lower:    np.ndarray | None  = None
        self.self_hsv_upper:    np.ndarray | None  = None
        self.target_hsv_lower:  np.ndarray | None  = None
        self.target_hsv_upper:  np.ndarray | None  = None
        self.wall_hsv_lower:    np.ndarray | None  = None
        self.wall_hsv_upper:    np.ndarray | None  = None

        # 與另一跟隨槽共用螢幕擷取／分析時設定
        self.shared_minimap_grabber: SharedMinimapGrabber | None = None
        self.shared_minimap_analysis: SharedMinimapAnalysis | None = None

        # A* 可走矩陣列快取（供 find_path_on_minimap 跨幀重用）
        self._astar_walk_cache: dict = {}

        # 跟隨回報（FollowReporter；由 UI 在 start 前設定）
        self.reporter: object | None = None

        # ── Callbacks ─────────────────────────────────────────────────
        self.on_update:   Callable[[FollowState], None] | None = None
        self.on_finished: Callable[[], None]            | None = None
        self.on_error:    Callable[[str], None]         | None = None

    @property
    def map_width(self) -> int:
        """截圖區域的寬度（動態從 capture_region 取得）。"""
        if self.capture_region:
            return int(self.capture_region.get("width", 344))
        return 344

    @property
    def map_height(self) -> int:
        """截圖區域的高度（動態從 capture_region 取得）。"""
        if self.capture_region:
            return int(self.capture_region.get("height", 251))
        return 251

    # ── 公開 API ─────────────────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, controller: int | None = None) -> None:
        """啟動跟隨循環（已在執行中則忽略）。"""
        if self.is_running:
            return
        if controller is not None:
            self.controller = controller
        self._stop_evt.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="FollowController"
        )
        self._thread.start()

    def stop(self, *, join: bool = False, join_timeout: float = 1.0) -> None:
        """發出停止訊號並立即歸桿。join=True 時等待背景執行緒結束（供暫停後立即重啟）。"""
        self._stop_evt.set()
        self._last_stick_xy = None
        self._smoothed_stick_xy = None
        self._coast_started_at = None
        self._reset_stick()
        self._release_blink_immediate()
        self._blink_aim_started_at = None
        self._holding_at_target = False
        self._smoothed_stick_xy = None
        self._last_valid_self_pos = None
        if join and self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=join_timeout)

    def close(self) -> None:
        """停止跟隨循環（mss 資源由 _loop 的 finally 區塊自行釋放）。"""
        self.stop()

    # ── 主循環 ───────────────────────────────────────────────────────

    def _loop(self) -> None:
        interval  = 1.0 / max(self.update_fps, 1.0)
        fps_alpha = 0.3
        smoothed  = self.update_fps

        shared_analysis = self.shared_minimap_analysis
        shared = self.shared_minimap_grabber if shared_analysis is None else None
        if shared_analysis is not None:
            shared_analysis.attach()
        elif shared is not None:
            shared.attach()

        # mss 使用 thread-local 內部狀態，必須在使用它的執行緒中建立
        # 共用分析時不建立本機 analyzer
        analyzer: MinimapAnalyzer | None = None
        if shared_analysis is None:
            analyzer = MinimapAnalyzer(
                capture_region   = self.capture_region,
                self_hsv_lower   = self.self_hsv_lower,
                self_hsv_upper   = self.self_hsv_upper,
                target_hsv_lower = self.target_hsv_lower,
                target_hsv_upper = self.target_hsv_upper,
                wall_hsv_lower   = self.wall_hsv_lower,
                wall_hsv_upper   = self.wall_hsv_upper,
                target_pick_farthest_when_pair=self.target_pick_farthest_when_pair,
                self_pick_closest_to_center_when_pair=(
                    self.self_pick_closest_to_center_when_pair
                ),
                self_tracker_max_jump_px=self.self_tracker_max_jump_px,
                self_tracker_jump_confirm=self.self_tracker_jump_confirm,
            )
        lost_since: float | None = None
        self._last_stick_xy = None
        self._coast_started_at = None
        self._last_blink_at = None
        self._blink_release_at = None
        self._blink_aim_started_at = None
        self._holding_at_target = False
        self._blink_distance_armed = True
        self._smoothed_stick_xy = None
        self._last_valid_self_pos = None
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
                analyze_ms = 0.0
                try:
                    ta0 = time.perf_counter()
                    if shared_analysis is not None:
                        frame, mstate = shared_analysis.get_frame_and_state(
                            path_wall_downsample=max(1, int(self.grid_scale))
                        )
                    else:
                        assert analyzer is not None
                        if shared is not None:
                            frame = shared.get_frame_bgr()
                        else:
                            frame = analyzer.capture()
                        analyzer.path_wall_downsample = max(1, int(self.grid_scale))
                        mstate = analyzer.analyze(frame)
                    analyze_ms = (time.perf_counter() - ta0) * 1000.0
                    if profile_follow:
                        prof_acc["analyze"] += analyze_ms / 1000.0
                        prof_acc["frames"] += 1
                    fstate = self._process(mstate, profile_follow, prof_acc)
                    fstate.analyze_ms = round(analyze_ms, 2)
                    self._attach_stick_to_state(fstate)

                    now = time.perf_counter()
                    lim = float(self.lost_timeout_sec)
                    # 維持期（coasting）暫停 lost_timeout 累計；following/at_target 歸零
                    if lim > 0 and fstate.status in ("no_self", "no_target"):
                        if lost_since is None:
                            lost_since = now
                        elif now - lost_since >= lim:
                            elapsed = now - t0
                            smoothed = (
                                fps_alpha / max(elapsed, 1e-3)
                                + (1.0 - fps_alpha) * smoothed
                            )
                            lost_state = FollowState(
                                self_pos=fstate.self_pos,
                                target_pos=fstate.target_pos,
                                path=[],
                                distance=fstate.distance,
                                status="lost_timeout",
                                fps=round(smoothed, 1),
                                path_margin=0,
                                analyze_ms=fstate.analyze_ms,
                                find_path_ms=fstate.find_path_ms,
                            )
                            self._attach_stick_to_state(lost_state)
                            if self.include_preview_frame or report_active:
                                lost_state.frame_bgr = self._draw_overlay(
                                    frame.copy(), lost_state
                                )
                            if report_active:
                                try:
                                    self.reporter.on_frame(
                                        self,
                                        frame,
                                        mstate.wall_mask,
                                        lost_state,
                                        analyze_ms=lost_state.analyze_ms,
                                        find_path_ms=lost_state.find_path_ms,
                                    )
                                except Exception:
                                    pass
                            if self.on_update:
                                self.on_update(lost_state)
                            self._stop_evt.set()
                            continue
                    elif fstate.status in ("following", "at_target"):
                        lost_since = None

                    elapsed  = time.perf_counter() - t0
                    smoothed = fps_alpha / max(elapsed, 1e-3) + (1.0 - fps_alpha) * smoothed
                    fstate.fps = round(smoothed, 1)

                    if self.include_preview_frame or report_active:
                        fstate.frame_bgr = self._draw_overlay(
                            frame.copy(), fstate
                        )
                    else:
                        fstate.frame_bgr = None

                    if report_active:
                        try:
                            self.reporter.on_frame(
                                self,
                                frame,
                                mstate.wall_mask,
                                fstate,
                                analyze_ms=fstate.analyze_ms,
                                find_path_ms=fstate.find_path_ms,
                            )
                        except Exception:
                            pass

                    if self.on_update:
                        self.on_update(fstate)

                    if profile_follow and prof_acc["frames"] > 0:
                        nowp = time.perf_counter()
                        if nowp - prof_last_print >= 5.0:
                            n = max(1, prof_acc["frames"])
                            nfp = prof_acc["fp_calls"]
                            fp_part = (
                                f"avg_find_path_ms={prof_acc['find_path']/max(1,nfp)*1000:.2f} "
                                f"(fp_calls={nfp})"
                                if nfp
                                else "find_path=n/a (0 calls)"
                            )
                            logger.info(
                                "[AUTO_POE2_PROFILE_FOLLOW] "
                                f"frames={prof_acc['frames']} "
                                f"avg_analyze_ms={prof_acc['analyze']/n*1000:.2f} "
                                f"{fp_part}",
                            )
                            prof_acc["analyze"] = 0.0
                            prof_acc["find_path"] = 0.0
                            prof_acc["frames"] = 0
                            prof_acc["fp_calls"] = 0
                            prof_last_print = nowp

                except Exception as e:
                    if self.on_error:
                        self.on_error(str(e))

                sleep_t = interval - (time.perf_counter() - t0)
                if sleep_t > 0:
                    self._stop_evt.wait(sleep_t)
        finally:
            if analyzer is not None:
                analyzer.close()
            if shared_analysis is not None:
                shared_analysis.detach()
            elif shared is not None:
                shared.detach()

        if self.reporter is not None and getattr(self.reporter, "active", False):
            try:
                self.reporter.finish_session("stopped")
            except Exception:
                pass

        self._last_stick_xy = None
        self._coast_started_at = None
        self._reset_stick()
        self._release_blink_immediate()
        if self.on_finished:
            self.on_finished()

    # ── 核心處理 ─────────────────────────────────────────────────────

    def _effective_self_pos(
        self, mstate: MinimapState
    ) -> tuple[Optional[Tuple[int, int]], bool]:
        """
        回傳跟隨用自身座標；若原始偵測瞬移但與目標距離劇變，沿用上一有效點。
        """
        pos = mstate.self_pos
        if pos is None:
            self._last_valid_self_pos = None
            return None, False

        raw = mstate.self_pos_raw
        last = self._last_valid_self_pos
        rejected = bool(mstate.self_jump_rejected)

        if (
            not rejected
            and last is not None
            and raw is not None
            and mstate.target_pos is not None
        ):
            jump = float(np.hypot(raw[0] - last[0], raw[1] - last[1]))
            if jump > float(self.self_max_jump_px):
                tgt = mstate.target_pos
                d_raw = float(np.hypot(raw[0] - tgt[0], raw[1] - tgt[1]))
                d_last = float(np.hypot(last[0] - tgt[0], last[1] - tgt[1]))
                if abs(d_raw - d_last) > float(self.self_jump_dist_delta_px):
                    rejected = True
                    pos = last

        if rejected and last is not None:
            pos = last
        elif pos is not None:
            self._last_valid_self_pos = pos

        return pos, rejected

    def _process(
        self,
        mstate: MinimapState,
        profile_find_path: bool = False,
        prof_acc: dict | None = None,
    ) -> FollowState:
        now = time.perf_counter()
        self_pos, self_rejected = self._effective_self_pos(mstate)
        fs = FollowState(
            self_pos=self_pos,
            target_pos=mstate.target_pos,
            self_jump_rejected=self_rejected,
        )

        if self_pos is None:
            return self._handle_blind(fs, "no_self", now)

        if mstate.target_pos is None:
            return self._handle_blind(fs, "no_target", now)

        # tracker 記憶座標：不全速尋路，改 coast／降速以免朝過期點推桿
        if getattr(mstate, "self_method", "") == "memory":
            return self._handle_blind(fs, "no_self", now)

        sx, sy = self_pos
        tx, ty = mstate.target_pos
        dist = float(np.hypot(tx - sx, ty - sy))
        fs.distance = round(dist, 1)

        resume_dist = self.stop_distance + float(self.resume_hysteresis_px)

        if self._holding_at_target:
            if dist > resume_dist:
                self._holding_at_target = False
            else:
                fs.status = "at_target"
                self._last_stick_xy = None
                self._smoothed_stick_xy = None
                self._coast_started_at = None
                self._blink_aim_started_at = None
                self._reset_stick()
                fs.blink_enabled = self.blink_enabled
                fs.blink_cooldown_remaining = self._blink_cooldown_remaining(now)
                return fs

        if dist <= self.stop_distance:
            self._holding_at_target = True
            fs.status = "at_target"
            self._last_stick_xy = None
            self._smoothed_stick_xy = None
            self._coast_started_at = None
            self._blink_aim_started_at = None
            self._reset_stick()
            fs.blink_enabled = self.blink_enabled
            fs.blink_cooldown_remaining = self._blink_cooldown_remaining(now)
            return fs

        self._poll_blink_release(now)
        blink_controls_stick = self._handle_blink(
            now, dist, self_pos, mstate.target_pos
        )

        fs.blink_enabled = self.blink_enabled
        fs.blink_cooldown_remaining = self._blink_cooldown_remaining(now)

        wp_step = int(getattr(mstate, "wall_path_pixel_step", 1) or 1)
        time_fp = profile_find_path or (
            self.reporter is not None and getattr(self.reporter, "active", False)
        )
        if time_fp:
            tfp0 = time.perf_counter()
        path, used_margin = self._find_path(
            mstate.wall_mask,
            self_pos,
            mstate.target_pos,
            wall_path_pixel_step=wp_step,
        )
        if time_fp:
            fs.find_path_ms = round((time.perf_counter() - tfp0) * 1000.0, 2)
        if profile_find_path and prof_acc is not None:
            prof_acc["find_path"] += fs.find_path_ms / 1000.0
            prof_acc["fp_calls"] += 1
        fs.path        = path
        fs.path_margin = used_margin

        next_wp = self._next_waypoint(path, self_pos)
        if next_wp is None:
            next_wp = mstate.target_pos

        if blink_controls_stick:
            sticks = self._last_stick_xy
        else:
            sticks = self._move_towards(self_pos, next_wp)
        if sticks is not None:
            self._last_stick_xy = sticks
        else:
            self._last_stick_xy = None
        self._coast_started_at = None
        fs.status = "following"
        return fs

    def _attach_stick_to_state(self, fs: FollowState) -> None:
        if self._last_stick_xy is not None:
            fs.stick_x, fs.stick_y = self._last_stick_xy
        else:
            fs.stick_x = 0.0
            fs.stick_y = 0.0

    def _handle_blind(self, fs: FollowState, kind: str, now: float) -> FollowState:
        """缺自身或目標時：可選在 coast_stick_sec 內維持上一搖桿向量。"""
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
                self._manager.joystick_move(
                    self.controller, sx, sy, stick="left"
                )
            except Exception:
                pass
            fs.status = "coasting"
            return fs

        self._reset_stick()
        self._last_stick_xy = None
        self._coast_started_at = None
        fs.status = kind
        return fs

    # ── A* 尋路 ──────────────────────────────────────────────────────

    def _find_path(
        self,
        wall_mask: np.ndarray,
        start:     Tuple[int, int],
        end:       Tuple[int, int],
        *,
        wall_path_pixel_step: int = 1,
    ) -> tuple[list[tuple[int, int]], int]:
        from ai.pathfinder import find_path_on_minimap

        return find_path_on_minimap(
            wall_mask,
            start,
            end,
            grid_scale=self.grid_scale,
            wall_margin_px=self.wall_margin_px,
            wall_path_pixel_step=wall_path_pixel_step,
            walkable_cache=self._astar_walk_cache,
        )

    def _next_waypoint(
        self,
        path:     List[Tuple[int, int]],
        self_pos: Tuple[int, int],
    ) -> Optional[Tuple[int, int]]:
        """
        從路徑中找到距離 self_pos 超過 lookahead_px 的第一個點，
        避免在起點附近原地打轉。
        """
        if len(path) < 2:
            return None
        sx, sy = self_pos
        for pt in path[1:]:
            if np.hypot(pt[0] - sx, pt[1] - sy) >= self.lookahead_px:
                return pt
        return path[-1]

    # ── 搖桿控制 ──────────────────────────────────────────────────────

    def _stick_vector_towards(
        self,
        self_pos: Tuple[int, int],
        target: Tuple[int, int],
    ) -> Optional[Tuple[float, float]]:
        dx = target[0] - self_pos[0]
        dy = target[1] - self_pos[1]
        dist = float(np.hypot(dx, dy))
        if dist < 1e-3:
            return None

        stick_x = (dx / dist) * self.stick_magnitude
        stick_y_raw = -(dy / dist)
        if self.invert_y:
            stick_y_raw = -stick_y_raw
        stick_y = stick_y_raw * self.stick_magnitude

        stick_x = max(-1.0, min(1.0, stick_x))
        stick_y = max(-1.0, min(1.0, stick_y))
        return (stick_x, stick_y)

    def _apply_stick_smoothing(
        self, raw: Tuple[float, float]
    ) -> Tuple[float, float]:
        """指數移動平均，抑制窄道前瞻切換造成的搖桿抖動。"""
        alpha = max(0.0, min(1.0, float(self.stick_smoothing_alpha)))
        if alpha >= 1.0:
            self._smoothed_stick_xy = raw
            return raw
        if self._smoothed_stick_xy is None:
            self._smoothed_stick_xy = raw
            return raw
        px, py = self._smoothed_stick_xy
        sx = px + alpha * (raw[0] - px)
        sy = py + alpha * (raw[1] - py)
        sx = max(-1.0, min(1.0, sx))
        sy = max(-1.0, min(1.0, sy))
        smoothed = (sx, sy)
        self._smoothed_stick_xy = smoothed
        return smoothed

    def _move_towards(
        self,
        self_pos: Tuple[int, int],
        target:   Tuple[int, int],
    ) -> Optional[Tuple[float, float]]:
        sticks = self._stick_vector_towards(self_pos, target)
        if sticks is None:
            self._reset_stick()
            self._smoothed_stick_xy = None
            return None

        stick_x, stick_y = self._apply_stick_smoothing(sticks)
        self._manager.joystick_move(self.controller, stick_x, stick_y, stick="left")
        return (stick_x, stick_y)

    def _face_towards(
        self,
        self_pos: Tuple[int, int],
        target: Tuple[int, int],
    ) -> Optional[Tuple[float, float]]:
        """左搖桿朝向目標（閃現前讓角色面向目標）。"""
        sticks = self._stick_vector_towards(self_pos, target)
        if sticks is None:
            self._reset_stick()
            return None
        stick_x, stick_y = sticks
        try:
            self._manager.joystick_move(
                self.controller, stick_x, stick_y, stick="left"
            )
        except Exception:
            return None
        return sticks

    def _reset_stick(self) -> None:
        try:
            self._manager.joystick_move(self.controller, 0.0, 0.0, stick="left")
        except Exception:
            pass

    # ── 遠距閃現 ─────────────────────────────────────────────────────

    def _blink_button_const(self) -> int:
        name = self.blink_button if self.blink_button in BUTTON_NAME_TO_CONST else "B"
        return BUTTON_NAME_TO_CONST[name]

    def _blink_cooldown_remaining(self, now: float) -> float:
        if not self.blink_enabled or self._last_blink_at is None:
            return 0.0
        cd = float(self.blink_cooldown_sec)
        if cd <= 0.0:
            return 0.0
        rem = cd - (now - self._last_blink_at)
        return max(0.0, round(rem, 2))

    def _update_blink_distance_arm(self, dist: float) -> None:
        """距離門檻遲滯：低於 min 解除武裝，高於 min+hysteresis 才再允許閃現。"""
        min_d = float(self.blink_min_distance_px)
        hyst = max(0.0, float(self.blink_distance_hysteresis_px))
        if dist <= min_d:
            self._blink_distance_armed = False
        elif dist >= min_d + hyst:
            self._blink_distance_armed = True

    def _should_start_blink(self, dist: float, now: float) -> bool:
        if not self.blink_enabled:
            return False
        if self._blink_release_at is not None:
            return False
        if self._blink_aim_started_at is not None:
            return False
        near_target = self.stop_distance + float(self.resume_hysteresis_px)
        if dist <= near_target:
            return False
        self._update_blink_distance_arm(dist)
        if not self._blink_distance_armed:
            return False
        cd = float(self.blink_cooldown_sec)
        if cd > 0.0 and self._last_blink_at is not None:
            if now - self._last_blink_at < cd:
                return False
        return True

    def _handle_blink(
        self,
        now: float,
        dist: float,
        self_pos: Tuple[int, int],
        target_pos: Tuple[int, int],
    ) -> bool:
        """
        閃現前先朝目標推左搖桿，短暫等待後再按鍵。

        回傳 True 表示本幀由閃現瞄準邏輯掌管左搖桿（不走路徑前瞻）。
        """
        self._poll_blink_release(now)

        if self._blink_aim_started_at is not None:
            sticks = self._face_towards(self_pos, target_pos)
            if sticks is not None:
                self._last_stick_xy = sticks
            face_sec = max(0.0, float(self.blink_face_sec))
            if now - self._blink_aim_started_at >= face_sec:
                self._fire_blink(now)
                self._blink_aim_started_at = None
            return True

        if not self._should_start_blink(dist, now):
            return False

        self._blink_aim_started_at = now
        sticks = self._face_towards(self_pos, target_pos)
        if sticks is not None:
            self._last_stick_xy = sticks
        return True

    def _fire_blink(self, now: float) -> None:
        btn = self._blink_button_const()
        try:
            self._manager.press_button(self.controller, btn)
        except Exception:
            return
        press_sec = max(0.0, float(self.blink_press_ms) / 1000.0)
        self._blink_release_at = now + press_sec
        self._last_blink_at = now

    def _poll_blink_release(self, now: float) -> None:
        if self._blink_release_at is None:
            return
        if now >= self._blink_release_at:
            self._release_blink_if_due(now)

    def _release_blink_if_due(self, now: float) -> None:
        if self._blink_release_at is None or now < self._blink_release_at:
            return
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

    # ── 視覺化疊加 ───────────────────────────────────────────────────

    @staticmethod
    def _draw_overlay(frame: np.ndarray, state: FollowState) -> np.ndarray:
        """在 BGR 幀上疊加 A* 路徑、自身標記（綠）與目標標記（紅）。

        路徑顏色：
          橙色 = 正常帶 margin 路徑
          紅色 = margin 被捨棄（降級路徑），表示走廊過窄，可能貼牆行走
          灰色虛直線 = fallback 直線（A* 完全失敗）
        """
        path_len = len(state.path)
        if path_len > 1:
            pts = np.array(state.path, dtype=np.int32)
            if path_len == 2:
                # fallback 直線：灰色虛線提示 A* 失敗
                cv2.line(frame, state.path[0], state.path[1], (160, 160, 160), 1,
                         cv2.LINE_AA)
                cv2.putText(frame, "NO PATH", (6, frame.shape[0] - 6),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.45, (80, 80, 255), 1,
                            cv2.LINE_AA)
            elif state.path_margin == 0:
                # 降級路徑（有 margin 設定但走廊封死）：橘紅色
                cv2.polylines(frame, [pts.reshape(-1, 1, 2)], False, (0, 80, 255), 2)
                cv2.putText(frame, "MARGIN SKIP", (6, frame.shape[0] - 6),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 80, 255), 1,
                            cv2.LINE_AA)
            else:
                # 正常路徑（橙色）
                cv2.polylines(frame, [pts.reshape(-1, 1, 2)], False, (30, 140, 255), 2)

        # 目標（紅點 + 白邊）
        if state.target_pos:
            cv2.circle(frame, state.target_pos, 7, (0, 30, 220), -1)
            cv2.circle(frame, state.target_pos, 7, (255, 255, 255), 1)

        # 自身（綠點 + 白邊）
        if state.self_pos:
            cv2.circle(frame, state.self_pos, 7, (0, 210, 60), -1)
            cv2.circle(frame, state.self_pos, 7, (255, 255, 255), 1)

        return frame
