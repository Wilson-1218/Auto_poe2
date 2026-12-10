"""
ai/pathfinder.py
高速 A* 尋路模組（v2：扁平陣列 + 距離場軟牆距 + 視線拉直）

特性：
  1. 扁平陣列 + heapq Octile A*（世代 stamp 重用記憶體，單幀 < 2ms）
  2. cv2.distanceTransform 距離場軟懲罰：寬道走中線、窄門自然收縮通過，不貼牆刮擦
  3. 嚴禁對角斜切牆角（兩側正交格皆須可走才允許斜走）
  4. Bresenham 視線檢查（LOS）與路徑拉直（String Pulling），減少鋸齒抖動
"""

from __future__ import annotations

import heapq
import math
from typing import List, Optional, Tuple

import cv2
import numpy as np

Pos = Tuple[int, int]
Path = List[Pos]

_SQRT2 = math.sqrt(2.0)
_SOFT_WALL_WEIGHT = 6.0

# 8 方向：(dx, dy, step_cost, is_diagonal)
_DIRS: tuple[tuple[int, int, float, bool], ...] = (
    (1, 0, 1.0, False),
    (-1, 0, 1.0, False),
    (0, 1, 1.0, False),
    (0, -1, 1.0, False),
    (1, 1, _SQRT2, True),
    (1, -1, _SQRT2, True),
    (-1, 1, _SQRT2, True),
    (-1, -1, _SQRT2, True),
)


def downsample_wall_mask(
    wall_mask: np.ndarray,
    grid_scale: int,
    wall_path_pixel_step: int = 1,
) -> np.ndarray:
    """將牆壁二值遮罩降採樣至尋路網格尺度（max-pool 保留薄牆）。"""
    scale = max(1, int(grid_scale))
    step = max(1, int(wall_path_pixel_step))
    if step == scale:
        return np.ascontiguousarray(wall_mask, dtype=np.uint8)
    if scale > 1:
        h_orig, w_orig = wall_mask.shape[:2]
        h_new = max(1, h_orig // scale)
        w_new = max(1, w_orig // scale)
        if h_orig < scale or w_orig < scale:
            return np.ascontiguousarray(wall_mask, dtype=np.uint8)
        cropped = wall_mask[: h_new * scale, : w_new * scale]
        return (
            cropped.reshape(h_new, scale, w_new, scale)
            .max(axis=(1, 3))
            .astype(np.uint8)
        )
    return np.ascontiguousarray(wall_mask, dtype=np.uint8)


def _bresenham_cells(
    x0: int, y0: int, x1: int, y1: int
) -> list[tuple[int, int]]:
    """標準整數 Bresenham 射線走訪所有經過的網格座標。"""
    cells: list[tuple[int, int]] = []
    dx = abs(x1 - x0)
    dy = abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    x, y = x0, y0
    while True:
        cells.append((x, y))
        if x == x1 and y == y1:
            break
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            x += sx
        if e2 < dx:
            err += dx
            y += sy
    return cells


def _grid_line_clear(
    walkable: np.ndarray,
    dist_map: Optional[np.ndarray],
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    min_clearance: float = 0.0,
) -> bool:
    """檢查網格上 (x0,y0) 到 (x1,y1) 之間是否無牆（且可選滿足最小離牆距離）。"""
    h, w = walkable.shape
    prev_x, prev_y = x0, y0
    for idx, (x, y) in enumerate(_bresenham_cells(x0, y0, x1, y1)):
        if not (0 <= x < w and 0 <= y < h):
            return False
        if not walkable[y, x]:
            return False
        # 防止斜向單步跨過相鄰牆角
        if idx > 0 and x != prev_x and y != prev_y:
            if not (walkable[prev_y, x] and walkable[y, prev_x]):
                return False
        if (
            min_clearance > 0.0
            and dist_map is not None
            and idx > 0
            and (x != x1 or y != y1)
            and float(dist_map[y, x]) < min_clearance
        ):
            return False
        prev_x, prev_y = x, y
    return True


def is_direct_path_clear(
    wall_mask: np.ndarray,
    start: Pos,
    end: Pos,
    *,
    grid_scale: int = 3,
    wall_path_pixel_step: int = 1,
    clearance_px: float = 3.0,
) -> bool:
    """
    快速判斷小地圖上 start → end 是否無牆阻擋，供控制器決定直走或進 A*。
    """
    if wall_mask is None or wall_mask.size == 0:
        return True
    scale = max(1, int(grid_scale))
    wall_ds = downsample_wall_mask(wall_mask, scale, wall_path_pixel_step)
    h, w = wall_ds.shape[:2]
    sx = max(0, min(int(start[0]) // scale, w - 1))
    sy = max(0, min(int(start[1]) // scale, h - 1))
    ex = max(0, min(int(end[0]) // scale, w - 1))
    ey = max(0, min(int(end[1]) // scale, h - 1))
    walkable = wall_ds == 0
    # 起終點本身可能剛好壓到像素邊緣，寬容起終點 1 格
    walkable_check = walkable.copy()
    walkable_check[sy, sx] = True
    walkable_check[ey, ex] = True
    min_c = max(0.0, float(clearance_px) / float(scale))
    dist_map = (
        cv2.distanceTransform(walkable.astype(np.uint8), cv2.DIST_L2, 3)
        if min_c > 0.0
        else None
    )
    return _grid_line_clear(walkable_check, dist_map, sx, sy, ex, ey, min_c)


def _smooth_grid_path(
    grid_pts: list[tuple[int, int]],
    walkable: np.ndarray,
    dist_map: np.ndarray,
    margin_cells: float,
) -> list[tuple[int, int]]:
    """視線拉直（String Pulling）：消除格子鋸齒，同時保持離牆安全距離。"""
    if len(grid_pts) <= 2:
        return grid_pts

    smoothed: list[tuple[int, int]] = [grid_pts[0]]
    i = 0
    n = len(grid_pts)
    while i < n - 1:
        ax, ay = grid_pts[i]
        best_j = i + 1
        # 從遠往近找最遠可視點；安全距離取 margin 與端點實際離牆距離的較小值
        a_clear = float(dist_map[ay, ax])
        for j in range(n - 1, i + 1, -1):
            bx, by = grid_pts[j]
            req = min(margin_cells, a_clear, float(dist_map[by, bx]))
            # 若走廊寬敞至少保留 1.1 格淨空，窄道則只要求不碰牆
            req_clear = max(0.0, min(req, margin_cells)) if req >= 1.2 else 0.0
            if _grid_line_clear(walkable, dist_map, ax, ay, bx, by, req_clear):
                best_j = j
                break
        smoothed.append(grid_pts[best_j])
        i = best_j
    return smoothed


def _nearest_walkable(
    walkable: np.ndarray, gx: int, gy: int, max_radius: int = 5
) -> tuple[int, int] | None:
    """若起點或終點落在牆格內，找最近的可走格。"""
    h, w = walkable.shape
    if walkable[gy, gx]:
        return (gx, gy)
    for r in range(1, max_radius + 1):
        best: tuple[int, tuple[int, int]] | None = None
        for dy in range(-r, r + 1):
            ny = gy + dy
            if not (0 <= ny < h):
                continue
            for dx in range(-r, r + 1):
                if abs(dx) != r and abs(dy) != r:
                    continue
                nx = gx + dx
                if 0 <= nx < w and walkable[ny, nx]:
                    d2 = dx * dx + dy * dy
                    if best is None or d2 < best[0]:
                        best = (d2, (nx, ny))
        if best is not None:
            return best[1]
    return None


def _ensure_astar_buffers(cache: dict, size: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    """跨幀重用扁平陣列並遞增世代 stamp，避免每幀重新配置記憶體。"""
    buf_size = cache.get("_buf_size", 0)
    if buf_size != size:
        cache["_g"] = np.empty(size, dtype=np.float32)
        cache["_parent"] = np.empty(size, dtype=np.int32)
        cache["_stamp"] = np.zeros(size, dtype=np.int32)
        cache["_closed"] = np.zeros(size, dtype=np.int32)
        cache["_gen"] = 0
        cache["_buf_size"] = size

    gen = int(cache["_gen"]) + 1
    if gen >= 1_000_000_000:
        cache["_stamp"].fill(0)
        cache["_closed"].fill(0)
        gen = 1
    cache["_gen"] = gen
    return cache["_g"], cache["_parent"], cache["_stamp"], gen


def find_path_on_minimap(
    wall_mask: np.ndarray,
    start: Pos,
    end: Pos,
    *,
    grid_scale: int = 3,
    wall_margin_px: int = 8,
    wall_path_pixel_step: int = 1,
    walkable_cache: dict | None = None,
    smooth: bool = True,
) -> tuple[Path, int]:
    """
    在小地圖 wall_mask 上執行高速距離場 A* 尋路。

    Returns:
        (path_px, effective_margin_cells)
        - path_px：小地圖像素座標路徑；找不到路徑時回傳 [start, end] 且 margin=0。
        - effective_margin_cells：沿路徑的最小離牆格數（供 UI/回報判斷是否貼牆窄道）。
    """
    if wall_mask is None or wall_mask.size == 0:
        return [start, end], 0

    cache = walkable_cache if walkable_cache is not None else {}
    scale = max(1, int(grid_scale))
    wall_ds = downsample_wall_mask(wall_mask, scale, wall_path_pixel_step)
    h, w = wall_ds.shape[:2]
    if h <= 0 or w <= 0:
        return [start, end], 0

    sx = max(0, min(int(start[0]) // scale, w - 1))
    sy = max(0, min(int(start[1]) // scale, h - 1))
    ex = max(0, min(int(end[0]) // scale, w - 1))
    ey = max(0, min(int(end[1]) // scale, h - 1))

    if sx == ex and sy == ey:
        return [start, end], max(1, int(round(wall_margin_px / scale)))

    walkable = wall_ds == 0
    dist_map = cv2.distanceTransform(walkable.astype(np.uint8), cv2.DIST_L2, 3)

    # 若起終點略壓到牆邊緣，先吸附至附近可走格（不強行打穿整面牆）
    snapped_start = _nearest_walkable(walkable, sx, sy, max_radius=4)
    snapped_end = _nearest_walkable(walkable, ex, ey, max_radius=4)
    if snapped_start is None or snapped_end is None:
        return [start, end], 0
    sx, sy = snapped_start
    ex, ey = snapped_end

    margin_cells = max(0.0, float(wall_margin_px) / float(scale))

    # 計算軟牆懲罰表（距離 < margin_cells 時給予平滑二次懲罰，使路徑優先走中線）
    if margin_cells > 0.5:
        ratio = np.clip(1.0 - (dist_map / (margin_cells + 0.5)), 0.0, 1.0)
        penalty_flat = (_SOFT_WALL_WEIGHT * (ratio * ratio)).astype(np.float32).ravel()
    else:
        penalty_flat = np.zeros(h * w, dtype=np.float32)

    walk_flat = walkable.ravel()
    size = h * w
    g_arr, parent_arr, stamp_arr, gen = _ensure_astar_buffers(cache, size)
    closed_arr: np.ndarray = cache["_closed"]

    start_idx = sy * w + sx
    goal_idx = ey * w + ex

    g_arr[start_idx] = 0.0
    parent_arr[start_idx] = -1
    stamp_arr[start_idx] = gen

    dx0 = abs(ex - sx)
    dy0 = abs(ey - sy)
    h0 = float(max(dx0, dy0) + (_SQRT2 - 1.0) * min(dx0, dy0))
    open_heap: list[tuple[float, int]] = [(h0, start_idx)]

    found = False
    while open_heap:
        _, cur = heapq.heappop(open_heap)
        if closed_arr[cur] == gen:
            continue
        if cur == goal_idx:
            found = True
            break
        closed_arr[cur] = gen

        cy, cx = divmod(cur, w)
        cur_g = float(g_arr[cur])

        for dx, dy, step_cost, is_diag in _DIRS:
            nx = cx + dx
            ny = cy + dy
            if not (0 <= nx < w and 0 <= ny < h):
                continue
            nidx = ny * w + nx
            if not walk_flat[nidx] or closed_arr[nidx] == gen:
                continue
            if is_diag:
                # 嚴禁斜切牆角：兩側正交相鄰格皆須可走
                if not (walk_flat[cy * w + nx] and walk_flat[ny * w + cx]):
                    continue

            tentative_g = cur_g + step_cost + float(penalty_flat[nidx])
            if stamp_arr[nidx] != gen or tentative_g < float(g_arr[nidx]):
                stamp_arr[nidx] = gen
                g_arr[nidx] = tentative_g
                parent_arr[nidx] = cur
                ddx = abs(ex - nx)
                ddy = abs(ey - ny)
                h_val = max(ddx, ddy) + (_SQRT2 - 1.0) * min(ddx, ddy)
                heapq.heappush(open_heap, (tentative_g + h_val, nidx))

    if not found:
        return [start, end], 0

    # 回溯網格路徑
    grid_path: list[tuple[int, int]] = []
    cur = goal_idx
    while cur != -1:
        py, px = divmod(cur, w)
        grid_path.append((px, py))
        cur = int(parent_arr[cur])
    grid_path.reverse()

    # 計算中間節點最小離牆距離（供偵錯顯示是否經過窄廊）
    if len(grid_path) > 2:
        min_d = min(float(dist_map[y, x]) for x, y in grid_path[1:-1])
        effective_margin = int(round(min_d))
    else:
        effective_margin = int(round(margin_cells))

    if smooth and len(grid_path) > 2:
        grid_path = _smooth_grid_path(grid_path, walkable, dist_map, margin_cells)

    half = scale // 2
    pixel_path: Path = [(gx * scale + half, gy * scale + half) for gx, gy in grid_path]
    if pixel_path:
        pixel_path[0] = start
        pixel_path[-1] = end
    return pixel_path, effective_margin


class AStarPathfinder:
    """``find_path_on_minimap`` 的薄包裝（腳本／實驗用）。"""

    def __init__(self, diagonal: bool = True, snap_radius: int = 20) -> None:
        self._diagonal = bool(diagonal)
        self._snap_radius = int(snap_radius)
        self._cache: dict = {}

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
            walkable_cache=self._cache,
        )
        return path
