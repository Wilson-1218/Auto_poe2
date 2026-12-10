"""優化後行為回歸（可自動化部分，對應 docs/regression_checklist.md）。"""

from __future__ import annotations

from unittest.mock import MagicMock

import numpy as np

from ai.pathfinder import find_path_on_minimap
from automation.follow_controller import FollowController
from core.controller_gate import ControllerGate
from vision.minimap_analyzer import MinimapState


def test_regression_astar_does_not_cut_l_corner() -> None:
    mask = np.zeros((20, 20), dtype=np.uint8)
    mask[0:11, 10] = 255
    mask[10, 10:20] = 255
    path, _ = find_path_on_minimap(
        mask, (5, 5), (15, 15), grid_scale=1, wall_margin_px=0
    )
    assert len(path) >= 3
    for x, y in path:
        assert mask[y, x] == 0


def test_regression_memory_self_coasts_not_pathfollows() -> None:
    fc = FollowController(MagicMock())
    fc.coast_stick_sec = 0.5
    fc._last_stick_xy = (1.0, 0.0)
    mstate = MinimapState(
        self_pos=(10, 10),
        target_pos=(50, 10),
        wall_mask=np.zeros((60, 60), dtype=np.uint8),
        self_method="memory",
    )
    fs = fc._process(mstate)
    assert fs.status in ("coasting", "no_self")


def test_regression_controller_gate_mutex() -> None:
    gate = ControllerGate()
    stopped: list[str] = []
    gate.claim(0, "follow", "f0", on_evict=lambda: stopped.append("follow"))
    gate.claim(0, "macro", "m0", on_evict=lambda: stopped.append("macro"))
    assert stopped == ["follow"]
    assert gate.owner(0) == ("macro", "m0")
