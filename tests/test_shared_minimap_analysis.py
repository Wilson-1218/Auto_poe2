"""SharedMinimapAnalysis / vision config 共用測試。"""

from __future__ import annotations

from unittest.mock import MagicMock

import numpy as np
import pytest

from vision.shared_minimap_analysis import (
    SharedMinimapAnalysis,
    follow_vision_configs_equal,
)


def test_follow_vision_configs_equal_requires_same_hsv() -> None:
    base = {
        "capture_region": {"left": 1, "top": 2, "width": 10, "height": 10},
        "self_hsv_lower": [50, 160, 180],
        "self_hsv_upper": [75, 255, 255],
        "target_hsv_lower": [143, 225, 195],
        "target_hsv_upper": [158, 255, 255],
        "wall_hsv_lower": [24, 175, 175],
        "wall_hsv_upper": [36, 255, 255],
        "follow_pick_farthest_target": False,
        "follow_pick_closest_self_center": True,
        "follow_self_tracker_max_jump_px": 50.0,
        "follow_self_tracker_jump_confirm": 6,
        "grid_scale": 2,
    }
    other = dict(base)
    assert follow_vision_configs_equal(base, other)
    other2 = dict(base)
    other2["self_hsv_lower"] = [1, 2, 3]
    assert not follow_vision_configs_equal(base, other2)


def test_shared_analysis_analyzes_once_per_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("vision.minimap_analyzer.mss.mss", lambda: MagicMock())

    calls = {"n": 0}
    region = {"left": 0, "top": 0, "width": 40, "height": 40}

    shared = SharedMinimapAnalysis(region, fps=30.0, analyzer_kwargs={"capture_region": region})
    shared.attach()
    try:
        frame = np.zeros((40, 40, 3), dtype=np.uint8)
        frame[18:23, 18:23] = (0, 255, 0)

        with shared._grabber._cond:
            shared._grabber._latest = frame
            shared._grabber._generation = 7

        real_analyze = shared._analyzer.analyze

        def counting_analyze(f):
            calls["n"] += 1
            return real_analyze(f)

        shared._analyzer.analyze = counting_analyze  # type: ignore[method-assign]

        f1, s1 = shared.get_frame_and_state(path_wall_downsample=1)
        f2, s2 = shared.get_frame_and_state(path_wall_downsample=1)
        assert calls["n"] == 1
        assert s1 is s2
        assert f1.shape == frame.shape
    finally:
        shared.detach()
