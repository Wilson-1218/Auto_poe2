"""
從螢幕區域擷取 BGR 影像，並由 ROI 像素估計 OpenCV HSV 上下限（供 UI 0–179 / 0–255）。
色相在 0/180 邊界橫跨時採簡化 min/max + clip，極端紅色等可能需使用者手動微調。
"""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np

# 與 FollowSlotPanel._save_hsv_settings 驗證一致
H_MAX = 179
SV_MAX = 255


def grab_region_bgr(region: dict[str, Any]) -> np.ndarray:
    """
    以 mss 擷取 region（top, left, width, height），回傳 BGR uint8，形狀 (H, W, 3)。

    Raises:
        RuntimeError: mss 擷取失敗。
    """
    import mss

    with mss.mss() as sct:
        raw = sct.grab(region)
        bgra = np.asarray(raw, dtype=np.uint8)
    return cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)


def hsv_bounds_from_bgr_roi(
    bgr_roi: np.ndarray,
    *,
    margin_h: int = 8,
    margin_sv: int = 25,
    use_percentile: tuple[float, float] = (5.0, 95.0),
) -> tuple[np.ndarray, np.ndarray]:
    """
    由 BGR ROI 估計 HSV lower / upper（uint8 向量長度 3）。

    使用各通道 percentile 中央帶，再加 margin；最後 clip 至合法範圍並確保 lower <= upper。
    """
    if bgr_roi.size == 0 or bgr_roi.shape[0] < 1 or bgr_roi.shape[1] < 1:
        raise ValueError("ROI 為空或尺寸不足")

    hsv = cv2.cvtColor(bgr_roi, cv2.COLOR_BGR2HSV)
    flat = hsv.reshape(-1, 3).astype(np.float32)
    lo_p, hi_p = use_percentile

    h_lo, h_hi = np.percentile(flat[:, 0], [lo_p, hi_p])
    s_lo, s_hi = np.percentile(flat[:, 1], [lo_p, hi_p])
    v_lo, v_hi = np.percentile(flat[:, 2], [lo_p, hi_p])

    lower = np.array(
        [h_lo - margin_h, s_lo - margin_sv, v_lo - margin_sv], dtype=np.float64
    )
    upper = np.array(
        [h_hi + margin_h, s_hi + margin_sv, v_hi + margin_sv], dtype=np.float64
    )

    lower = np.clip(lower, [0, 0, 0], [H_MAX, SV_MAX, SV_MAX])
    upper = np.clip(upper, [0, 0, 0], [H_MAX, SV_MAX, SV_MAX])

    for i in range(3):
        if lower[i] > upper[i]:
            lower[i], upper[i] = upper[i], lower[i]

    return (
        np.round(lower).astype(np.uint8),
        np.round(upper).astype(np.uint8),
    )
