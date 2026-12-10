"""HSV 即時過濾：inRange + 可選形態學（校準工具用，不進跟隨熱路徑）。"""

from __future__ import annotations

import cv2
import numpy as np

from vision.hsv_from_roi import H_MAX, SV_MAX


def clamp_hsv_bounds(
    lo: np.ndarray | list[int] | tuple[int, ...],
    hi: np.ndarray | list[int] | tuple[int, ...],
) -> tuple[np.ndarray, np.ndarray]:
    """將 lower/upper clip 至合法範圍並確保 lower <= upper。"""
    lower = np.asarray(lo, dtype=np.int32).reshape(3).copy()
    upper = np.asarray(hi, dtype=np.int32).reshape(3).copy()
    lower = np.clip(lower, [0, 0, 0], [H_MAX, SV_MAX, SV_MAX])
    upper = np.clip(upper, [0, 0, 0], [H_MAX, SV_MAX, SV_MAX])
    for i in range(3):
        if lower[i] > upper[i]:
            lower[i], upper[i] = upper[i], lower[i]
    return lower.astype(np.uint8), upper.astype(np.uint8)


def apply_hsv_mask(
    bgr: np.ndarray,
    lo: np.ndarray | list[int] | tuple[int, ...],
    hi: np.ndarray | list[int] | tuple[int, ...],
    *,
    morph_open: int = 0,
    morph_close: int = 0,
) -> np.ndarray:
    """
    對 BGR 幀做 HSV inRange，可選 open／close 去雜訊。

    Args:
        bgr: (H, W, 3) BGR uint8
        lo / hi: HSV 下／上限（長度 3）
        morph_open: 開運算核大小（奇數；<=1 略過）
        morph_close: 閉運算核大小（奇數；<=1 略過）

    Returns:
        二值 mask uint8（0 / 255），形狀 (H, W)
    """
    if bgr.ndim != 3 or bgr.shape[2] < 3:
        raise ValueError("bgr 須為 (H, W, 3)")
    lower, upper = clamp_hsv_bounds(lo, hi)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, lower, upper)

    def _odd_ksize(n: int) -> int:
        n = int(n)
        if n <= 1:
            return 0
        return n if n % 2 == 1 else n + 1

    ko = _odd_ksize(morph_open)
    if ko >= 3:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ko, ko))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)

    kc = _odd_ksize(morph_close)
    if kc >= 3:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kc, kc))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)

    return mask


def mask_to_preview_bgr(mask: np.ndarray) -> np.ndarray:
    """二值 mask → 三通道灰階預覽（方便 PhotoImage）。"""
    return cv2.cvtColor(mask, cv2.COLOR_GRAY2BGR)
