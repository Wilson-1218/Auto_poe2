"""HSV 即時過濾純函式測試。"""

from __future__ import annotations

import numpy as np

from vision.hsv_live_filter import apply_hsv_mask, clamp_hsv_bounds


def test_clamp_hsv_bounds_swaps_inverted() -> None:
    lo, hi = clamp_hsv_bounds((100, 200, 50), (80, 100, 200))
    assert int(lo[0]) <= int(hi[0])
    assert int(lo[1]) <= int(hi[1])
    assert int(lo[2]) <= int(hi[2])


def test_apply_hsv_mask_keeps_in_range_pixels() -> None:
    # 純綠 BGR (0,255,0) → OpenCV H≈60
    frame = np.zeros((40, 40, 3), dtype=np.uint8)
    frame[10:20, 10:20] = (0, 255, 0)
    mask = apply_hsv_mask(frame, (50, 100, 100), (75, 255, 255))
    assert mask[15, 15] == 255
    assert mask[0, 0] == 0


def test_morph_open_removes_isolated_noise() -> None:
    frame = np.zeros((40, 40, 3), dtype=np.uint8)
    # 大塊綠
    frame[8:28, 8:28] = (0, 255, 0)
    # 孤立 1px 綠雜點
    frame[2, 2] = (0, 255, 0)

    raw = apply_hsv_mask(frame, (50, 100, 100), (75, 255, 255), morph_open=0)
    assert raw[2, 2] == 255

    cleaned = apply_hsv_mask(
        frame, (50, 100, 100), (75, 255, 255), morph_open=3, morph_close=0
    )
    assert cleaned[2, 2] == 0
    assert cleaned[15, 15] == 255
