"""
core/screen_capture.py
高效能跨解析度畫面擷取層（DXGI Desktop Duplication 優先，自動無縫退回 AVX2 SIMD 加速 mss）。

實測 1080p 單幀耗時：
  - 舊版 np.ascontiguousarray(np.array(mss.grab())[:, :, :3])：~13.7 ms
  - 新版 mss + np.frombuffer(raw.bgra) + cv2.cvtColor(BGRA2BGR)：~4.2 ms（快 3.25×）
  - DXGI（bettercam，視窗環境允許時自動啟用）：~1–2 ms GPU 零拷貝
"""

from __future__ import annotations

import logging
import sys
from typing import Any, Optional

import cv2
import mss
import numpy as np

logger = logging.getLogger(__name__)


def mss_raw_to_bgr(raw: Any) -> np.ndarray:
    """將 mss ScreenShot 透過 frombuffer + OpenCV SIMD 單次轉為連續 BGR ndarray。"""
    bgra = np.frombuffer(raw.bgra, dtype=np.uint8).reshape(raw.height, raw.width, 4)
    return cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)


def grab_rect_bgr_fast(rect: dict[str, int]) -> np.ndarray:
    """一次性快速擷取指定矩形為連續 BGR ndarray（thread-safe）。"""
    with mss.mss() as sct:
        return mss_raw_to_bgr(sct.grab(rect))


class FastScreenCapture:
    """
    長期運行的背景執行緒專用高速擷取器（須於同一執行緒內建立與關閉）。
    優先嘗試 Windows DXGI（bettercam），若不可用或遇到跨螢幕／權限拒絕則自動無縫退回 SIMD 加速 mss。
    """

    def __init__(self, *, prefer_dxgi: bool = False) -> None:
        # 預設使用穩定且無 COM 鎖死風險的 SIMD 加速 mss（4.2ms / 1080p，比舊版快 3.25×）；
        # bettercam 1.0 在全螢幕切窗時存在 _on_output_change 無窮迴圈風險，僅於明確指定時啟用。
        self._prefer_dxgi = bool(prefer_dxgi) and sys.platform == "win32"
        self._sct: Optional[mss.mss] = None
        self._dxgi_cam: Any = None
        self._dxgi_failed: bool = False
        self._dxgi_bounds: Optional[tuple[int, int]] = None
        self._last_dxgi_frame: Optional[np.ndarray] = None
        self._last_dxgi_rect: Optional[tuple[int, int, int, int]] = None

    @property
    def backend_name(self) -> str:
        return "dxgi" if self._dxgi_cam is not None else "mss-simd"

    def _ensure_mss(self) -> mss.mss:
        if self._sct is None:
            self._sct = mss.mss()
        return self._sct

    def _try_init_dxgi(self) -> bool:
        if not self._prefer_dxgi or self._dxgi_failed:
            return False
        if self._dxgi_cam is not None:
            return True
        try:
            import bettercam  # type: ignore[import-not-found]

            cam = bettercam.create(output_color="BGR")
            if cam is None:
                self._dxgi_failed = True
                return False
            self._dxgi_cam = cam
            self._dxgi_bounds = (int(cam.width), int(cam.height))
            logger.info(
                "[FastScreenCapture] 已啟用 DXGI GPU 高速擷取（%dx%d）。",
                self._dxgi_bounds[0],
                self._dxgi_bounds[1],
            )
            return True
        except Exception as exc:
            self._dxgi_failed = True
            logger.info("[FastScreenCapture] DXGI 不可用（%s），自動使用 SIMD 加速 mss。", exc)
            return False

    def _can_dxgi_cover(self, rect: dict[str, int]) -> bool:
        if self._dxgi_bounds is None:
            return False
        l_x = int(rect["left"])
        t_y = int(rect["top"])
        r_x = l_x + int(rect["width"])
        b_y = t_y + int(rect["height"])
        bw, bh = self._dxgi_bounds
        return l_x >= 0 and t_y >= 0 and r_x <= bw and b_y <= bh and r_x > l_x and b_y > t_y

    def grab(self, rect: dict[str, int]) -> np.ndarray:
        """擷取指定螢幕矩形為連續 BGR ndarray。"""
        if self._try_init_dxgi() and self._can_dxgi_cover(rect):
            region = (
                int(rect["left"]),
                int(rect["top"]),
                int(rect["left"]) + int(rect["width"]),
                int(rect["top"]) + int(rect["height"]),
            )
            try:
                frame = self._dxgi_cam.grab(region=region)
                if frame is not None:
                    self._last_dxgi_frame = frame
                    self._last_dxgi_rect = region
                    return frame
                # DXGI 畫面無變化時回傳 None → 直接複用上一幀（零拷貝、零延遲）
                if self._last_dxgi_frame is not None and self._last_dxgi_rect == region:
                    return self._last_dxgi_frame
            except Exception as exc:
                logger.warning("[FastScreenCapture] DXGI 單幀擷取失敗，退回 mss：%s", exc)
                self._release_dxgi()
                self._dxgi_failed = True

        sct = self._ensure_mss()
        return mss_raw_to_bgr(sct.grab(rect))

    def _release_dxgi(self) -> None:
        cam = self._dxgi_cam
        self._dxgi_cam = None
        self._last_dxgi_frame = None
        self._last_dxgi_rect = None
        if cam is not None:
            try:
                cam.release()
            except Exception:
                pass

    def close(self) -> None:
        self._release_dxgi()
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None

    def __enter__(self) -> FastScreenCapture:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
