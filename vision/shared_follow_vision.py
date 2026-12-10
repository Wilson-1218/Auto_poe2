"""
vision/shared_follow_vision.py
單一背景 mss 擷取 + 共用雙訊號分析執行緒（Auto-Follow v2）。

遵循 mss thread-local 規則：
  - 僅背景擷取執行緒內建立與關閉 mss.mss()。
  - 跟隨槽 1 與槽 2 透過 attach()/detach() 引用計數共用同一份最新分析結果，
    無須重複截圖與重複分析。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Optional

import mss
import numpy as np

from vision.follow_types import (
    DEFAULT_MINIMAP_REGION,
    DEFAULT_SCREEN_REGION,
    FollowObservation,
)
from vision.hybrid_tracker import HybridFollowVision

logger = logging.getLogger(__name__)


def capture_screen_once(
    region: Optional[dict[str, int]] = None,
) -> np.ndarray:
    """一次性安全擷取螢幕 BGR 幀（在呼叫者執行緒建立並立刻釋放 mss，供校準用）。"""
    reg = dict(region or DEFAULT_SCREEN_REGION)
    with mss.mss() as sct:
        raw = sct.grab(reg)
        arr = np.array(raw)
        return np.ascontiguousarray(arr[:, :, :3])


class SharedFollowVision:
    """
    兩跟隨槽共用之單一背景截圖與雙訊號分析器。

    用法：
      shared.attach()
      frame, obs = shared.get_latest(path_wall_downsample=3)
      shared.detach()
    """

    def __init__(
        self,
        *,
        screen_region: Optional[dict[str, int]] = None,
        minimap_region: Optional[dict[str, int]] = None,
        minimap_palette: str = "vanilla",
        fps: float = 15.0,
        path_wall_downsample: int = 3,
    ) -> None:
        self._screen_region: dict[str, int] = dict(
            screen_region or DEFAULT_SCREEN_REGION
        )
        self._minimap_region: dict[str, int] = dict(
            minimap_region or DEFAULT_MINIMAP_REGION
        )
        self._fps = max(1.0, float(fps))
        self._downsample = max(1, int(path_wall_downsample))

        self._vision = HybridFollowVision(
            minimap_region=self._minimap_region,
            path_wall_downsample=self._downsample,
            minimap_palette=minimap_palette,
        )

        self._lock = threading.Lock()
        self._vision_lock = threading.Lock()
        self._ready = threading.Event()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._refs: int = 0

        self._latest_frame: Optional[np.ndarray] = None
        self._latest_obs: Optional[FollowObservation] = None
        self._latest_gen: int = 0
        self._last_error: Optional[str] = None

    def set_minimap_region(self, region: dict[str, int]) -> None:
        reg = dict(region)
        with self._lock:
            self._minimap_region = reg
        with self._vision_lock:
            self._vision.set_minimap_region(reg)

    def set_minimap_palette(self, palette_key: str) -> None:
        with self._vision_lock:
            self._vision.set_minimap_palette(palette_key)

    def set_target_fps(self, fps: float) -> None:
        with self._lock:
            self._fps = max(1.0, float(fps))

    def reload_templates(self) -> None:
        with self._vision_lock:
            self._vision.reload_templates()

    def attach(self) -> None:
        need_start = False
        with self._lock:
            self._refs += 1
            if self._thread is None or not self._thread.is_alive():
                self._stop_evt.clear()
                self._ready.clear()
                self._last_error = None
                need_start = True
        if need_start:
            with self._vision_lock:
                self._vision.reset()
            with self._lock:
                if self._refs > 0 and (self._thread is None or not self._thread.is_alive()):
                    self._thread = threading.Thread(
                        target=self._loop,
                        daemon=True,
                        name="SharedFollowVision",
                    )
                    self._thread.start()

    def detach(self) -> None:
        thread_to_join: Optional[threading.Thread] = None
        with self._lock:
            self._refs = max(0, self._refs - 1)
            if self._refs == 0 and self._thread is not None:
                self._stop_evt.set()
                thread_to_join = self._thread
                self._thread = None
        if thread_to_join is not None and thread_to_join.is_alive():
            thread_to_join.join(timeout=1.0)

    def get_latest(
        self, *, timeout: float = 1.5
    ) -> tuple[np.ndarray, FollowObservation]:
        """取得最新一幀 BGR 與對應的雙訊號分析結果。"""
        if not self._ready.wait(timeout=timeout):
            with self._lock:
                err = self._last_error
            if err:
                raise RuntimeError(err)
            raise TimeoutError("SharedFollowVision 等待首幀逾時")
        with self._lock:
            if self._latest_frame is None or self._latest_obs is None:
                raise RuntimeError(self._last_error or "尚未取得任何有效畫面")
            return self._latest_frame, self._latest_obs

    def _loop(self) -> None:
        sct = None
        try:
            sct = mss.mss()
            while not self._stop_evt.is_set():
                t0 = time.perf_counter()
                with self._lock:
                    scr_reg = dict(self._screen_region)
                    fps = self._fps
                    ds = self._downsample
                try:
                    raw = sct.grab(scr_reg)
                    frame = np.ascontiguousarray(np.array(raw)[:, :, :3])
                    with self._vision_lock:
                        obs = self._vision.analyze(frame, path_wall_downsample=ds)
                    with self._lock:
                        self._latest_frame = frame
                        self._latest_obs = obs
                        self._latest_gen += 1
                        self._last_error = None
                    self._ready.set()
                except Exception as exc:
                    logger.warning("SharedFollowVision 擷取/分析失敗：%s", exc)
                    with self._lock:
                        self._last_error = str(exc)

                sleep_t = (1.0 / max(fps, 1.0)) - (time.perf_counter() - t0)
                if sleep_t > 0:
                    self._stop_evt.wait(sleep_t)
        finally:
            if sct is not None:
                try:
                    sct.close()
                except Exception:
                    pass
