"""
ai/pathfinder.py
A* 尋路模組

產品與測試統一走 ``find_path_on_minimap``（含 grid_scale、牆距 margin、
失敗降級）。``AStarPathfinder`` 為薄包裝，供腳本／``__main__`` 使用。
"""

from __future__ import annotations

from typing import List, Tuple

import numpy as np

Pos = Tuple[int, int]
Path = List[Pos]


def find_path_on_minimap(
    wall_mask: np.ndarray,
    start: tuple[int, int],
    end: tuple[int, int],
    *,
    grid_scale: int = 1,
    wall_margin_px: int = 0,
    wall_path_pixel_step: int = 1,
    walkable_cache: dict | None = None,
) -> tuple[list[tuple[int, int]], int]:
    """
    在小地圖 wall_mask 上執行 A*（含下採樣、margin 膨脹、失敗降級）。

    供 FollowController 與測試共用。ImportError 時回傳直線 fallback。
    """
    try:
        import cv2
        from pathfinding.core.diagonal_movement import DiagonalMovement
        from pathfinding.core.grid import Grid
        from pathfinding.finder.a_star import AStarFinder
    except ImportError:
        return [start, end], 0

    cache = walkable_cache if walkable_cache is not None else {}
    scale = max(1, int(grid_scale))
    step = max(1, int(wall_path_pixel_step))

    if step == scale:
        wall_ds = np.ascontiguousarray(wall_mask).astype(np.uint8, copy=False)
        h_new, w_new = wall_ds.shape
    elif scale > 1:
        h_orig, w_orig = wall_mask.shape
        h_new = h_orig // scale
        w_new = w_orig // scale
        cropped = wall_mask[: h_new * scale, : w_new * scale]
        wall_ds = cropped.reshape(h_new, scale, w_new, scale).max(axis=(1, 3))
        wall_ds = wall_ds.astype(np.uint8)
    else:
        wall_ds = wall_mask.copy()
        h_new, w_new = wall_ds.shape

    sx_g = min(int(start[0]) // scale, w_new - 1)
    sy_g = min(int(start[1]) // scale, h_new - 1)
    ex_g = min(int(end[0]) // scale, w_new - 1)
    ey_g = min(int(end[1]) // scale, h_new - 1)

    margin_cells = int(round(wall_margin_px / scale))
    if margin_cells > 0:
        mk = margin_cells * 2 + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (mk, mk))
        wall_margined = cv2.dilate(wall_ds, kernel)
    else:
        wall_margined = wall_ds

    def _mask_fingerprint(wgrid: np.ndarray) -> tuple:
        """便宜指紋，避免每幀 wall_mask.tobytes() 大分配。"""
        h, w = wgrid.shape
        return (
            wgrid.shape,
            wgrid.dtype.str,
            int(wgrid.sum()),
            int(wgrid[0, 0]) if w > 0 and h > 0 else 0,
            int(wgrid[0, w - 1]) if w > 0 and h > 0 else 0,
            int(wgrid[h - 1, 0]) if w > 0 and h > 0 else 0,
            int(wgrid[h - 1, w - 1]) if w > 0 and h > 0 else 0,
            int(wgrid[h // 2, w // 2]) if w > 0 and h > 0 else 0,
        )

    def _walkable_rows(wgrid: np.ndarray, cache_tag: str) -> list[list[int]]:
        key = (cache_tag, _mask_fingerprint(wgrid))
        hit = cache.get(cache_tag)
        if hit is not None and hit[0] == key:
            return hit[1]
        mat = ((wgrid == 0).astype(np.int8)).tolist()
        cache[cache_tag] = (key, mat)
        return mat

    def _astar(wgrid: np.ndarray, clear_r: int, cache_tag: str) -> list:
        base = _walkable_rows(wgrid, cache_tag)
        mat = [row[:] for row in base]
        for gx, gy in ((sx_g, sy_g), (ex_g, ey_g)):
            for dy in range(-clear_r, clear_r + 1):
                for dx in range(-clear_r, clear_r + 1):
                    ny, nx = gy + dy, gx + dx
                    if 0 <= ny < h_new and 0 <= nx < w_new:
                        mat[ny][nx] = 1
        g = Grid(matrix=mat)
        finder = AStarFinder(
            diagonal_movement=DiagonalMovement.only_when_no_obstacle
        )
        nodes, _ = finder.find_path(g.node(sx_g, sy_g), g.node(ex_g, ey_g), g)
        return nodes

    nodes = _astar(wall_margined, max(1, margin_cells), "wm")
    used_margin = margin_cells

    if not nodes and margin_cells > 0:
        nodes = _astar(wall_ds, 1, "wd")
        used_margin = 0

    if not nodes:
        return [start, end], 0

    return [(int(n.x) * scale, int(n.y) * scale) for n in nodes], used_margin


class AStarPathfinder:
    """
    ``find_path_on_minimap`` 的薄包裝（腳本／實驗用）。

    GUI 跟隨請直接呼叫 ``find_path_on_minimap``。
    ``diagonal`` / ``snap_radius`` 保留於建構子以相容舊呼叫端，實際尋路
    固定為 only_when_no_obstacle，並由 margin／clear 處理起終點。
    """

    def __init__(self, diagonal: bool = True, snap_radius: int = 20) -> None:
        self._diagonal = bool(diagonal)
        self._snap_radius = int(snap_radius)

    def calculate_path(
        self,
        start_pos: Pos,
        target_pos: Pos,
        wall_mask: np.ndarray,
    ) -> Path:
        path, _ = find_path_on_minimap(
            wall_mask,
            start_pos,
            target_pos,
            grid_scale=1,
            wall_margin_px=0,
        )
        return path


if __name__ == "__main__":
    import cv2

    MASK_W, MASK_H = 456, 280
    wall_mask = np.zeros((MASK_H, MASK_W), dtype=np.uint8)
    wall_mask[80:200, 200:225] = 255
    wall_mask[170:200, 150:225] = 255

    START = (50, 150)
    TARGET = (400, 150)

    pathfinder = AStarPathfinder(diagonal=True)
    path = pathfinder.calculate_path(START, TARGET, wall_mask)

    print(f"起點   : {START}")
    print(f"終點   : {TARGET}")
    print(f"路徑長 : {len(path)} 步")
    if path:
        print(f"前 5 點: {path[:5]}")
        print(f"後 5 點: {path[-5:]}")
    else:
        print("找不到路徑！")

    vis = cv2.cvtColor(wall_mask, cv2.COLOR_GRAY2BGR)
    if len(path) >= 2:
        pts = np.array(path, dtype=np.int32).reshape(-1, 1, 2)
        cv2.polylines(vis, [pts], isClosed=False, color=(0, 220, 60), thickness=2)
    cv2.circle(vis, START, 6, (255, 100, 0), -1)
    cv2.circle(vis, TARGET, 6, (0, 60, 255), -1)

    SCALE = 2
    vis_large = cv2.resize(
        vis, (MASK_W * SCALE, MASK_H * SCALE), interpolation=cv2.INTER_NEAREST
    )
    cv2.imshow("A* Pathfinder Test", vis_large)
    while True:
        if cv2.waitKey(30) & 0xFF == ord("q"):
            break
    cv2.destroyAllWindows()
