"""MinimapAnalyzer 合成幀測試（不需真實螢幕）。"""

from __future__ import annotations

from unittest.mock import MagicMock

import numpy as np
import pytest

from vision.minimap_analyzer import MinimapAnalyzer


def _bgr_frame(h: int = 80, w: int = 80) -> np.ndarray:
    return np.zeros((h, w, 3), dtype=np.uint8)


def _paint_square(frame: np.ndarray, cx: int, cy: int, bgr: tuple[int, int, int], half: int = 4) -> None:
    y0, y1 = max(0, cy - half), min(frame.shape[0], cy + half + 1)
    x0, x1 = max(0, cx - half), min(frame.shape[1], cx + half + 1)
    frame[y0:y1, x0:x1] = bgr


@pytest.fixture
def analyzer(monkeypatch: pytest.MonkeyPatch) -> MinimapAnalyzer:
    monkeypatch.setattr("vision.minimap_analyzer.mss.mss", lambda: MagicMock())
    a = MinimapAnalyzer(
        capture_region={"top": 0, "left": 0, "width": 80, "height": 80},
        target_pick_farthest_when_pair=True,
        self_pick_closest_to_center_when_pair=True,
        self_tracker_max_jump_px=25.0,
        self_tracker_jump_confirm=6,
        target_tracker_max_jump_px=25.0,
        target_tracker_jump_confirm=6,
    )
    a._self_template = None
    a._target_template = None
    return a


# OpenCV BGR：純綠 / 純洋紅（對應預設 HSV 閾值）
_GREEN = (0, 255, 0)
_MAGENTA = (255, 0, 255)


def test_pair_self_picks_closest_to_center(analyzer: MinimapAnalyzer) -> None:
    frame = _bgr_frame()
    # 兩塊綠：一近中心 (40,40)、一偏邊 (10,10)
    _paint_square(frame, 40, 40, _GREEN)
    _paint_square(frame, 10, 10, _GREEN)
    state = analyzer.analyze(frame)
    assert state.self_pos is not None
    sx, sy = state.self_pos
    assert abs(sx - 40) <= 6 and abs(sy - 40) <= 6


def test_pair_target_picks_farthest_from_self(analyzer: MinimapAnalyzer) -> None:
    frame = _bgr_frame()
    _paint_square(frame, 20, 40, _GREEN)
    _paint_square(frame, 35, 40, _MAGENTA)   # nearer to self
    _paint_square(frame, 65, 40, _MAGENTA)   # farther
    state = analyzer.analyze(frame)
    assert state.self_pos is not None
    assert state.target_pos is not None
    tx, ty = state.target_pos
    assert abs(tx - 65) <= 8


def test_self_jump_rejected_until_confirm(analyzer: MinimapAnalyzer) -> None:
    frame = _bgr_frame()
    _paint_square(frame, 20, 20, _GREEN)
    s0 = analyzer.analyze(frame)
    assert s0.self_pos is not None

    for _ in range(3):
        jumped = _bgr_frame()
        _paint_square(jumped, 70, 70, _GREEN)
        s = analyzer.analyze(jumped)
        assert s.self_pos is not None
        # 未達 jump_confirm：應仍靠近原點，且標記 rejected
        assert analyzer._self_tracker.rejected_jump is True
        assert abs(s.self_pos[0] - s0.self_pos[0]) < 15


def test_lost_self_becomes_memory_then_none(analyzer: MinimapAnalyzer) -> None:
    frame = _bgr_frame()
    _paint_square(frame, 30, 30, _GREEN)
    assert analyzer.analyze(frame).self_method in ("hsv", "template")

    blank = _bgr_frame()
    mem = analyzer.analyze(blank)
    assert mem.self_pos is not None
    assert mem.self_method == "memory"

    for _ in range(20):
        last = analyzer.analyze(blank)
    assert last.self_pos is None
    assert last.self_method == "none"
