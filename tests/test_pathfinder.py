"""ai/pathfinder.py v2（扁平陣列高速 A* + 距離場軟牆距 + LOS 拉直）單元測試。"""

from __future__ import annotations

import numpy as np

from ai.pathfinder import find_path_on_minimap, is_direct_path_clear


def test_find_path_simple_corridor() -> None:
    mask = np.zeros((30, 60), dtype=np.uint8)
    mask[0:22, 30] = 255  # 上半阻擋，需從 y >= 22 繞過
    path, margin = find_path_on_minimap(
        mask, (5, 10), (50, 10), grid_scale=1, wall_margin_px=2
    )
    assert len(path) >= 3
    assert path[0] == (5, 10)
    assert path[-1] == (50, 10)
    assert max(y for _, y in path) >= 22
    assert margin >= 1


def test_find_path_does_not_cut_l_corner() -> None:
    mask = np.zeros((20, 20), dtype=np.uint8)
    mask[0:11, 10] = 255
    mask[10, 10:20] = 255
    path, _ = find_path_on_minimap(
        mask, (5, 5), (15, 15), grid_scale=1, wall_margin_px=0, smooth=False
    )
    assert len(path) >= 3
    for x, y in path:
        assert mask[y, x] == 0
    for (x0, y0), (x1, y1) in zip(path, path[1:]):
        if x0 != x1 and y0 != y1:
            assert mask[y0, x1] == 0 and mask[y1, x0] == 0


def test_soft_wall_passes_narrow_door_and_centers_wide_corridor() -> None:
    # 寬走廊（y=5..25）中間有一道窄門（x=20 處僅 y=15 可走）
    mask = np.zeros((31, 41), dtype=np.uint8)
    mask[0:5, :] = 255
    mask[26:31, :] = 255
    mask[:, 20] = 255
    mask[15, 20] = 0  # 1 格寬窄門

    path, _ = find_path_on_minimap(
        mask, (4, 15), (36, 15), grid_scale=1, wall_margin_px=6, smooth=False
    )
    assert path[0] == (4, 15)
    assert path[-1] == (36, 15)
    assert (20, 15) in path
    for x, y in path:
        assert mask[y, x] == 0


def test_is_direct_path_clear_and_blocked() -> None:
    mask = np.zeros((40, 40), dtype=np.uint8)
    assert is_direct_path_clear(mask, (5, 5), (35, 35), grid_scale=1, clearance_px=0)
    mask[:, 20] = 255
    assert not is_direct_path_clear(mask, (5, 20), (35, 20), grid_scale=1, clearance_px=0)


def test_walkable_cache_reuse_across_calls() -> None:
    mask = np.zeros((45, 45), dtype=np.uint8)
    mask[10:35, 22] = 255
    cache: dict = {}
    p1, _ = find_path_on_minimap(
        mask, (6, 20), (38, 20), grid_scale=3, wall_margin_px=6, walkable_cache=cache
    )
    p2, _ = find_path_on_minimap(
        mask, (6, 22), (38, 22), grid_scale=3, wall_margin_px=6, walkable_cache=cache
    )
    assert len(p1) >= 2 and len(p2) >= 2
    assert cache.get("_gen") == 2
