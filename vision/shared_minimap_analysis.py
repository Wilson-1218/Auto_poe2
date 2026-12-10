"""
vision/shared_minimap_analysis.py

兩槽 capture_region 與視覺設定皆相同時，單一 MinimapAnalyzer 分析每幀一次，
供多個 FollowController 共用 MinimapState（避免雙倍 HSV／模板成本）。
"""

from __future__ import annotations

import threading
from typing import Any

import numpy as np

from vision.minimap_analyzer import MinimapAnalyzer, MinimapState
from vision.shared_minimap_grab import SharedMinimapGrabber, capture_regions_equal


_VISION_LIST_KEYS = (
    "self_hsv_lower",
    "self_hsv_upper",
    "target_hsv_lower",
    "target_hsv_upper",
    "wall_hsv_lower",
    "wall_hsv_upper",
)
_VISION_SCALAR_KEYS = (
    "follow_pick_farthest_target",
    "follow_pick_closest_self_center",
    "follow_self_tracker_max_jump_px",
    "follow_self_tracker_jump_confirm",
    "grid_scale",
)


def _norm_hsv_list(v: Any) -> tuple[int, ...] | None:
    if v is None:
        return None
    try:
        return tuple(int(x) for x in v)
    except (TypeError, ValueError):
        return None


def follow_vision_configs_equal(a: dict | None, b: dict | None) -> bool:
    """兩槽跟隨視覺／尋路相關設定是否足以共用同一 analyzer。"""
    if not a or not b:
        return False
    if not capture_regions_equal(a.get("capture_region"), b.get("capture_region")):
        return False
    for k in _VISION_LIST_KEYS:
        if _norm_hsv_list(a.get(k)) != _norm_hsv_list(b.get(k)):
            return False
    for k in _VISION_SCALAR_KEYS:
        if a.get(k) != b.get(k):
            return False
    return True


def analyzer_kwargs_from_follow_settings(fs: dict) -> dict[str, Any]:
    """由 follow settings 組出 MinimapAnalyzer 建構參數。"""

    def _arr(key: str) -> np.ndarray | None:
        v = fs.get(key)
        return np.array(v, dtype=np.uint8) if v is not None else None

    return {
        "capture_region": fs.get("capture_region"),
        "self_hsv_lower": _arr("self_hsv_lower"),
        "self_hsv_upper": _arr("self_hsv_upper"),
        "target_hsv_lower": _arr("target_hsv_lower"),
        "target_hsv_upper": _arr("target_hsv_upper"),
        "wall_hsv_lower": _arr("wall_hsv_lower"),
        "wall_hsv_upper": _arr("wall_hsv_upper"),
        "target_pick_farthest_when_pair": bool(
            fs.get("follow_pick_farthest_target", False)
        ),
        "self_pick_closest_to_center_when_pair": bool(
            fs.get("follow_pick_closest_self_center", True)
        ),
        "self_tracker_max_jump_px": float(
            fs.get("follow_self_tracker_max_jump_px", 50.0)
        ),
        "self_tracker_jump_confirm": int(
            fs.get("follow_self_tracker_jump_confirm", 6)
        ),
    }


class SharedMinimapAnalysis:
    """
    共用擷取 + 每幀 generation 只 analyze 一次。

    Follow 執行緒：attach() → 迴圈 get_frame_and_state() → detach()。
    """

    def __init__(
        self,
        region: dict[str, Any],
        *,
        fps: float = 12.0,
        analyzer_kwargs: dict[str, Any] | None = None,
    ) -> None:
        self._grabber = SharedMinimapGrabber(region, fps=fps)
        self._analyzer_kwargs = dict(analyzer_kwargs or {})
        self._lock = threading.Lock()
        self._analyzer: MinimapAnalyzer | None = None
        self._refcount = 0
        self._analyzed_gen = -1
        self._frame: np.ndarray | None = None
        self._state: MinimapState | None = None

    def attach(self) -> None:
        self._grabber.attach()
        with self._lock:
            self._refcount += 1
            if self._analyzer is None:
                kwargs = dict(self._analyzer_kwargs)
                kwargs.setdefault("owns_capture", False)
                self._analyzer = MinimapAnalyzer(**kwargs)

    def detach(self) -> None:
        with self._lock:
            self._refcount = max(0, self._refcount - 1)
            if self._refcount == 0 and self._analyzer is not None:
                try:
                    self._analyzer.close()
                except Exception:
                    pass
                self._analyzer = None
                self._analyzed_gen = -1
                self._frame = None
                self._state = None
        self._grabber.detach()

    def get_frame_and_state(
        self, *, path_wall_downsample: int = 1
    ) -> tuple[np.ndarray, MinimapState]:
        """回傳 (frame BGR 複本, MinimapState)。同一 generation 只分析一次。"""
        gen, frame = self._grabber.get_frame_bgr_with_generation()
        with self._lock:
            if self._analyzer is None:
                raise RuntimeError("SharedMinimapAnalysis 尚未 attach")
            if gen != self._analyzed_gen or self._state is None:
                self._analyzer.path_wall_downsample = max(1, int(path_wall_downsample))
                self._state = self._analyzer.analyze(frame)
                self._frame = frame
                self._analyzed_gen = gen
            # 呼叫端可能畫 overlay；給 frame 複本。state 唯讀共用。
            return self._frame.copy(), self._state
