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

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

import cv2
import numpy as np

from core.gamepad_manager import GamepadManager
from vision.minimap_analyzer import MinimapAnalyzer, MinimapState
from vision.shared_minimap_grab import SharedMinimapGrabber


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
        self.stop_distance:   float = 25.0
        self.update_fps:      float = 5.0
        self.stick_magnitude: float = 1.0
        self.grid_scale:      int   = 3
        self.lookahead_px:    int   = 20
        self.wall_margin_px:  int   = 5      # A* 前對牆壁 mask 膨脹的像素數（遠離牆身）
        self.invert_y:        bool  = False
        self.controller:      int   = 1      # 預設控制器 2（0-indexed）
        # <= 0 表示關閉：連續 no_self / no_target 達此秒數則自動結束跟隨
        self.lost_timeout_sec: float = 30.0
        # <= 0 關閉：單幀缺自身/目標時，在秒數內維持上一有效跟隨的左搖桿向量
        self.coast_stick_sec: float = 0.35
        # 小地圖目標色 HSV 若偵測到兩塊以上明顯分離區域，改跟隨離自身較遠者
        self.target_pick_farthest_when_pair: bool = True
        # 自身色 HSV 多塊時，選重心最接近擷取區域中心者
        self.self_pick_closest_to_center_when_pair: bool = True
        # 主執行緒依「跟隨分頁可見或偵錯開啟」設為 True，才每幀產生 frame_bgr
        self.include_preview_frame: bool = False

        # 跟隨迴圈內使用（每輪 _loop 開頭重置）
        self._last_stick_xy: Tuple[float, float] | None = None
        self._coast_started_at: float | None = None

        # ── 通用化設定：截圖區域與 HSV 閾值（None = 使用 MinimapAnalyzer 預設）──
        self.capture_region:    dict | None        = None
        self.self_hsv_lower:    np.ndarray | None  = None
        self.self_hsv_upper:    np.ndarray | None  = None
        self.target_hsv_lower:  np.ndarray | None  = None
        self.target_hsv_upper:  np.ndarray | None  = None
        self.wall_hsv_lower:    np.ndarray | None  = None
        self.wall_hsv_upper:    np.ndarray | None  = None

        # 與另一跟隨槽共用螢幕擷取時設定（單一 mss 執行緒）
        self.shared_minimap_grabber: SharedMinimapGrabber | None = None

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

    def stop(self) -> None:
        """發出停止訊號並立即歸桿。"""
        self._stop_evt.set()
        self._last_stick_xy = None
        self._coast_started_at = None
        self._reset_stick()

    def close(self) -> None:
        """停止跟隨循環（mss 資源由 _loop 的 finally 區塊自行釋放）。"""
        self.stop()

    # ── 主循環 ───────────────────────────────────────────────────────

    def _loop(self) -> None:
        interval  = 1.0 / max(self.update_fps, 1.0)
        fps_alpha = 0.3
        smoothed  = self.update_fps

        shared = self.shared_minimap_grabber
        if shared is not None:
            shared.attach()

        # mss 使用 thread-local 內部狀態，必須在使用它的執行緒中建立
        # 將通用化設定（capture_region / HSV 閾值）傳入；None 表示使用類別預設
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
        )
        lost_since: float | None = None
        self._last_stick_xy = None
        self._coast_started_at = None
        prof_env = os.environ.get("AUTO_POE2_PROFILE_FOLLOW", "").strip().lower()
        profile_follow = prof_env in ("1", "true", "yes")
        prof_acc = {"analyze": 0.0, "find_path": 0.0, "frames": 0, "fp_calls": 0}
        prof_last_print = time.perf_counter()
        try:
            while not self._stop_evt.is_set():
                t0 = time.perf_counter()
                try:
                    if shared is not None:
                        frame = shared.get_frame_bgr()
                    else:
                        frame = analyzer.capture()
                    analyzer.path_wall_downsample = max(1, int(self.grid_scale))
                    if profile_follow:
                        ta0 = time.perf_counter()
                    mstate = analyzer.analyze(frame)
                    if profile_follow:
                        prof_acc["analyze"] += time.perf_counter() - ta0
                        prof_acc["frames"] += 1
                    fstate = self._process(mstate, profile_follow, prof_acc)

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
                            )
                            if self.include_preview_frame:
                                lost_state.frame_bgr = self._draw_overlay(
                                    frame.copy(), lost_state
                                )
                            if self.on_update:
                                self.on_update(lost_state)
                            self._stop_evt.set()
                            continue
                    elif fstate.status in ("following", "at_target"):
                        lost_since = None

                    elapsed  = time.perf_counter() - t0
                    smoothed = fps_alpha / max(elapsed, 1e-3) + (1.0 - fps_alpha) * smoothed
                    fstate.fps = round(smoothed, 1)

                    if self.include_preview_frame:
                        fstate.frame_bgr = self._draw_overlay(
                            frame.copy(), fstate
                        )
                    else:
                        fstate.frame_bgr = None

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
                            print(
                                "[AUTO_POE2_PROFILE_FOLLOW] "
                                f"frames={prof_acc['frames']} "
                                f"avg_analyze_ms={prof_acc['analyze']/n*1000:.2f} "
                                f"{fp_part}",
                                flush=True,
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
            analyzer.close()
            if shared is not None:
                shared.detach()

        self._last_stick_xy = None
        self._coast_started_at = None
        self._reset_stick()
        if self.on_finished:
            self.on_finished()

    # ── 核心處理 ─────────────────────────────────────────────────────

    def _process(
        self,
        mstate: MinimapState,
        profile_find_path: bool = False,
        prof_acc: dict | None = None,
    ) -> FollowState:
        now = time.perf_counter()
        fs = FollowState(
            self_pos=mstate.self_pos,
            target_pos=mstate.target_pos,
        )

        if mstate.self_pos is None:
            return self._handle_blind(fs, "no_self", now)

        if mstate.target_pos is None:
            return self._handle_blind(fs, "no_target", now)

        sx, sy = mstate.self_pos
        tx, ty = mstate.target_pos
        dist = float(np.hypot(tx - sx, ty - sy))
        fs.distance = round(dist, 1)

        if dist <= self.stop_distance:
            fs.status = "at_target"
            self._last_stick_xy = None
            self._coast_started_at = None
            self._reset_stick()
            return fs

        wp_step = int(getattr(mstate, "wall_path_pixel_step", 1) or 1)
        if profile_find_path and prof_acc is not None:
            tfp0 = time.perf_counter()
        path, used_margin = self._find_path(
            mstate.wall_mask,
            mstate.self_pos,
            mstate.target_pos,
            wall_path_pixel_step=wp_step,
        )
        if profile_find_path and prof_acc is not None:
            prof_acc["find_path"] += time.perf_counter() - tfp0
            prof_acc["fp_calls"] += 1
        fs.path        = path
        fs.path_margin = used_margin

        next_wp = self._next_waypoint(path, mstate.self_pos)
        if next_wp is None:
            next_wp = mstate.target_pos

        sticks = self._move_towards(mstate.self_pos, next_wp)
        if sticks is not None:
            self._last_stick_xy = sticks
        else:
            self._last_stick_xy = None
        self._coast_started_at = None
        fs.status = "following"
        return fs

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

    def _walkable_rows_cached(
        self, wgrid: np.ndarray, cache_tag: str
    ) -> list[list[int]]:
        """將 (wgrid==0) 轉成可走矩陣列；牆未變時重用 tolist 結果。"""
        if not hasattr(self, "_astar_walk_cache"):
            self._astar_walk_cache = {}
        key = (cache_tag, wgrid.shape, wgrid.tobytes())
        c = self._astar_walk_cache
        hit = c.get(cache_tag)
        if hit is not None and hit[0] == key:
            return hit[1]
        mat = ((wgrid == 0).astype(np.int8)).tolist()
        c[cache_tag] = (key, mat)
        return mat

    def _find_path(
        self,
        wall_mask: np.ndarray,
        start:     Tuple[int, int],
        end:       Tuple[int, int],
        *,
        wall_path_pixel_step: int = 1,
    ) -> tuple[list[tuple[int, int]], int]:
        """
        在 wall_mask 上執行 A*，回傳路徑點列表（原始像素座標）。

        執行順序（避免 margin 過大封死走廊）：
          1. 先下採樣 wall_mask（grid_scale），或与 MinimapAnalyzer 預下採樣對齊
          2. 在格子空間施加 wall_margin 膨脹（margin_cells = margin_px / scale）
          3. 強制清空起終點附近 clear_r 格範圍，確保 A* 能出發
          4. 若帶 margin 的 A* 失敗，自動 retry（無 margin）
          5. 若仍失敗，回傳直線 fallback [start, end]
        """
        try:
            from pathfinding.core.diagonal_movement import DiagonalMovement
            from pathfinding.core.grid import Grid
            from pathfinding.finder.a_star import AStarFinder
        except ImportError:
            return [start, end], 0

        scale = max(1, int(self.grid_scale))
        step = max(1, int(wall_path_pixel_step))

        # ── 1. 下採樣：與 analyze 端 path_wall_downsample 對齊時略過重採樣 ──
        if step == scale:
            wall_ds = np.ascontiguousarray(wall_mask).astype(np.uint8, copy=False)
            h_new, w_new = wall_ds.shape
        elif scale > 1:
            H, W = wall_mask.shape
            h_new = H // scale
            w_new = W // scale
            cropped = wall_mask[: h_new * scale, : w_new * scale]
            wall_ds = cropped.reshape(h_new, scale, w_new, scale).max(axis=(1, 3))
            wall_ds = wall_ds.astype(np.uint8)
        else:
            wall_ds = wall_mask.copy()

        # 起終點格子座標（每格 = scale 像素）
        sx_g = min(int(start[0]) // scale, w_new - 1)
        sy_g = min(int(start[1]) // scale, h_new - 1)
        ex_g = min(int(end[0]) // scale, w_new - 1)
        ey_g = min(int(end[1]) // scale, h_new - 1)

        # ── 2. 格子空間 margin 膨脹 ──────────────────────────────────
        margin_cells = int(round(self.wall_margin_px / scale))
        if margin_cells > 0:
            mk = margin_cells * 2 + 1
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (mk, mk))
            wall_margined = cv2.dilate(wall_ds, kernel)
        else:
            wall_margined = wall_ds

        # ── 內部輔助：可走矩陣列快取 + 端點清空 + A* ─────────────────
        def _astar(wgrid: np.ndarray, clear_r: int, cache_tag: str) -> list:
            base = self._walkable_rows_cached(wgrid, cache_tag)
            mat = [row[:] for row in base]
            for (gx, gy) in [(sx_g, sy_g), (ex_g, ey_g)]:
                for dy in range(-clear_r, clear_r + 1):
                    for dx in range(-clear_r, clear_r + 1):
                        ny, nx = gy + dy, gx + dx
                        if 0 <= ny < h_new and 0 <= nx < w_new:
                            mat[ny][nx] = 1
            g = Grid(matrix=mat)
            finder = AStarFinder(diagonal_movement=DiagonalMovement.always)
            nodes, _ = finder.find_path(g.node(sx_g, sy_g), g.node(ex_g, ey_g), g)
            return nodes

        # ── 3. 嘗試帶 margin 的路徑 ──────────────────────────────────
        nodes = _astar(wall_margined, max(1, margin_cells), "wm")
        used_margin = margin_cells

        # ── 4. 若失敗，降級到無 margin 重試 ──────────────────────────
        if not nodes and margin_cells > 0:
            nodes = _astar(wall_ds, 1, "wd")
            used_margin = 0

        if not nodes:
            return [start, end], 0

        return [(int(n.x) * scale, int(n.y) * scale) for n in nodes], used_margin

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

    def _move_towards(
        self,
        self_pos: Tuple[int, int],
        target:   Tuple[int, int],
    ) -> Optional[Tuple[float, float]]:
        dx = target[0] - self_pos[0]
        dy = target[1] - self_pos[1]
        dist = float(np.hypot(dx, dy))
        if dist < 1e-3:
            self._reset_stick()
            return None

        stick_x = (dx / dist) * self.stick_magnitude
        # 小地圖 Y 向下 → 搖桿 Y 向下為負 → 預設取負號
        stick_y_raw = -(dy / dist)
        if self.invert_y:
            stick_y_raw = -stick_y_raw
        stick_y = stick_y_raw * self.stick_magnitude

        stick_x = max(-1.0, min(1.0, stick_x))
        stick_y = max(-1.0, min(1.0, stick_y))

        self._manager.joystick_move(self.controller, stick_x, stick_y, stick="left")
        return (stick_x, stick_y)

    def _reset_stick(self) -> None:
        try:
            self._manager.joystick_move(self.controller, 0.0, 0.0, stick="left")
        except Exception:
            pass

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
