"""pathfinder 共用尋路測試。"""

from __future__ import annotations

import numpy as np

from ai.pathfinder import find_path_on_minimap


def test_find_path_simple_corridor() -> None:
    mask = np.zeros((20, 40), dtype=np.uint8)
    mask[5:15, 18:22] = 255  # vertical wall
    start = (5, 10)
    end = (35, 10)
    path, margin = find_path_on_minimap(
        mask, start, end, grid_scale=1, wall_margin_px=0
    )
    assert len(path) >= 2
    assert path[0] == start or path[-1] == end
    assert margin == 0


def test_find_path_does_not_cut_l_corner() -> None:
    """L 形牆角不可對角穿障礙格。"""
    mask = np.zeros((20, 20), dtype=np.uint8)
    # 垂直牆 x=10, y=0..10；水平牆 y=10, x=10..19 → L 形
    mask[0:11, 10] = 255
    mask[10, 10:20] = 255
    start = (5, 5)
    end = (15, 15)
    path, _margin = find_path_on_minimap(
        mask, start, end, grid_scale=1, wall_margin_px=0
    )
    assert len(path) >= 3
    for x, y in path:
        assert mask[y, x] == 0, f"path cell ({x},{y}) is wall"


def test_find_path_margin_fallback_when_dilated_blocks() -> None:
    """wall_margin 膨脹堵死窄縫時，應降級 margin=0 仍可走通。"""
    mask = np.zeros((30, 30), dtype=np.uint8)
    mask[:, 14:16] = 255
    mask[14, 14:16] = 0  # 單列縫隙
    path, used_margin = find_path_on_minimap(
        mask, (5, 14), (25, 14), grid_scale=1, wall_margin_px=3
    )
    assert used_margin == 0
    assert len(path) >= 2
    assert path[0] == (5, 14) or path[-1] == (25, 14)
