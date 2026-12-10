"""
vision/shared_minimap_grab.py

當兩個跟隨槽使用相同 capture_region 時，以單一背景執行緒擷取螢幕，
供多個 FollowController 共用，避免重複 mss.grab。
"""

from __future__ import annotations

import threading
import time
from typing import Any

import mss
import numpy as np


def capture_regions_equal(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    """比對兩個 capture_region 是否相同（整數化後）。"""
    if not a or not b:
        return False
    keys = ("left", "top", "width", "height")
    try:
        return all(int(a[k]) == int(b[k]) for k in keys)
    except (KeyError, TypeError, ValueError):
        return False


class SharedMinimapGrabber:
    """
    單一區域的共用擷取器。每個使用中的 FollowController 執行緒應在循環進入前
    attach()、結束後 detach()（由 FollowController._loop 的 try/finally 負責）。
    """

    def __init__(self, region: dict[str, Any], fps: float = 12.0) -> None:
        self._region = {
            "left":   int(region["left"]),
            "top":    int(region["top"]),
            "width":  int(region["width"]),
            "height": int(region["height"]),
        }
        self._fps = max(float(fps), 1.0)
        self._refcount = 0
        self._ref_lock = threading.Lock()
        self._frame_lock = threading.Lock()
        self._cond = threading.Condition(self._frame_lock)
        self._latest: np.ndarray | None = None
        self._generation = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def attach(self) -> None:
        with self._ref_lock:
            self._refcount += 1
            if self._refcount == 1:
                self._stop.clear()
                self._thread = threading.Thread(
                    target=self._run, daemon=True, name="SharedMinimapGrab"
                )
                self._thread.start()

    def detach(self) -> None:
        t: threading.Thread | None = None
        with self._ref_lock:
            self._refcount = max(0, self._refcount - 1)
            if self._refcount == 0:
                self._stop.set()
                t = self._thread
                self._thread = None
        if t is not None:
            t.join(timeout=3.0)

    def get_frame_bgr(self) -> np.ndarray:
        """取得最新一幀 BGR 複本（由 Follow 執行緒呼叫）。"""
        _gen, frame = self.get_frame_bgr_with_generation()
        return frame

    def get_frame_bgr_with_generation(self) -> tuple[int, np.ndarray]:
        """取得 (generation, BGR 複本)。"""
        with self._cond:
            while self._latest is None and not self._stop.is_set():
                self._cond.wait(timeout=1.0)
            if self._latest is None:
                raise RuntimeError("共用小地圖擷取已停止或尚未有畫面")
            return self._generation, self._latest.copy()

    def _run(self) -> None:
        interval = 1.0 / self._fps
        with mss.mss() as sct:
            while not self._stop.is_set():
                t0 = time.perf_counter()
                try:
                    raw = sct.grab(self._region)
                    frame = np.asarray(raw, dtype=np.uint8)[:, :, :3]
                    with self._cond:
                        self._latest = frame
                        self._generation += 1
                        self._cond.notify_all()
                except Exception:
                    pass
                elapsed = time.perf_counter() - t0
                wait = interval - elapsed
                if wait > 0:
                    self._stop.wait(wait)
