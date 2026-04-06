"""
ai/pathfinder.py
A* 尋路模組 (Phase 5 Step 2)

產品內「自動跟隨」實際使用之尋路（含 grid_scale、牆距 margin、與小地圖預下採樣
wall_mask 對齊）在 automation/follow_controller.py 的 FollowController._find_path。
本模組之 AStarPathfinder 供獨立測試、實驗或工具腳本使用，GUI 主流程未直接引用。

從小地圖視覺感知取得的 wall_mask 中計算兩點之間的最短路徑。

座標慣例
─────────
  所有座標格式皆為 (x, y)，與 OpenCV 的 (col, row) 相同。
  wall_mask 的形狀為 (height, width)，因此存取時需 mask[y][x]。

wall_mask 格式（來自 MinimapAnalyzer）
─────────────────────────────────────
  0   → 可行走區域（黑色）
  255 → 牆壁障礙物（白色）

pathfinding 函式庫格式
─────────────────────
  0 → 障礙物
  1 → 可行走

  轉換公式：matrix = np.where(wall_mask > 127, 0, 1)

防呆機制
─────────
  若 start 或 target 剛好落在牆壁上，會以 BFS 向外擴展，
  自動找到最近的可行走格點（_snap_to_walkable），再進行尋路。
  若整張地圖都是牆壁則回傳空列表。
"""

from __future__ import annotations

from collections import deque
from typing import List, Optional, Tuple

import numpy as np

from pathfinding.core.diagonal_movement import DiagonalMovement
from pathfinding.core.grid import Grid
from pathfinding.finder.a_star import AStarFinder


# ──────────────────────────────────────────────
#  型別別名
# ──────────────────────────────────────────────

Pos  = Tuple[int, int]          # (x, y)
Path = List[Pos]                # [(x1,y1), (x2,y2), ...]


# ──────────────────────────────────────────────
#  主類別
# ──────────────────────────────────────────────

class AStarPathfinder:
    """
    封裝 pathfinding 函式庫的 A* 尋路器。

    每次呼叫 calculate_path 都會根據傳入的 wall_mask 重新建立 Grid，
    因此可以應對地圖即時變化（小地圖更新後直接傳新的 mask 即可）。

    Parameters
    ----------
    diagonal : bool
        是否允許對角線移動，預設 True。
        True  → DiagonalMovement.only_when_no_obstacle
               （只有兩側都無牆壁時才允許對角，較保守）
        False → DiagonalMovement.never
    snap_radius : int
        「座標吸附」BFS 搜尋的最大半徑（像素），預設 20。
        若在此半徑內找不到可行走點，視為無解並回傳空列表。
    """

    def __init__(
        self,
        diagonal: bool = True,
        snap_radius: int = 20,
    ) -> None:
        self._diagonal_mode = (
            DiagonalMovement.only_when_no_obstacle
            if diagonal
            else DiagonalMovement.never
        )
        self._snap_radius = snap_radius

    # ── 公開 API ──────────────────────────────────────────────────

    def calculate_path(
        self,
        start_pos: Pos,
        target_pos: Pos,
        wall_mask: np.ndarray,
    ) -> Path:
        """
        計算從 start_pos 到 target_pos 的 A* 路徑。

        Args:
            start_pos  : 起點 (x, y)，座標相對於 wall_mask 圖片左上角。
            target_pos : 終點 (x, y)。
            wall_mask  : OpenCV 二值化 numpy 陣列，shape=(H, W)，
                         0=可行走，255=牆壁。

        Returns:
            路徑座標列表 [(x1,y1), ...]，包含起點和終點。
            找不到路徑時回傳 []。
        """
        # ── 1. 將 wall_mask 轉換為 pathfinding 的 matrix 格式 ──
        #    wall_mask: 255=牆→0(障礙), 0=空地→1(可走)
        matrix_np = np.where(wall_mask > 127, 0, 1).astype(np.int8)

        # ── 2. 防呆：將起終點吸附到最近的可行走格點 ──
        snapped_start  = self._snap_to_walkable(matrix_np, *start_pos)
        snapped_target = self._snap_to_walkable(matrix_np, *target_pos)

        if snapped_start is None:
            return []   # 起點附近找不到可行走點
        if snapped_target is None:
            return []   # 終點附近找不到可行走點

        sx, sy = snapped_start
        tx, ty = snapped_target

        # 起點與終點相同，直接回傳
        if (sx, sy) == (tx, ty):
            return [(sx, sy)]

        # ── 3. 建立 Grid 並執行 A* ──
        #    注意：每次都必須重新建立 Grid，因為 Grid 物件是有狀態的
        grid   = Grid(matrix=matrix_np.tolist())
        start  = grid.node(sx, sy)
        end    = grid.node(tx, ty)
        finder = AStarFinder(diagonal_movement=self._diagonal_mode)

        path, _ = finder.find_path(start, end, grid)

        if not path:
            return []

        return [(node.x, node.y) for node in path]

    # ── 私有方法 ──────────────────────────────────────────────────

    def _snap_to_walkable(
        self,
        matrix_np: np.ndarray,
        x: int,
        y: int,
    ) -> Optional[Pos]:
        """
        以 BFS 從 (x, y) 向外搜尋最近的可行走格點（值為 1）。

        - 若 (x, y) 本身可行走，直接回傳。
        - 若在 snap_radius 內找到可行走點，回傳該點。
        - 否則回傳 None。

        座標超出 matrix_np 邊界時也會自動夾緊後再搜尋。
        """
        h, w = matrix_np.shape

        # 夾緊邊界
        x = int(np.clip(x, 0, w - 1))
        y = int(np.clip(y, 0, h - 1))

        # 已經可行走
        if matrix_np[y, x] == 1:
            return (x, y)

        # BFS
        visited = {(x, y)}
        queue   = deque([(x, y, 0)])   # (x, y, distance)

        while queue:
            cx, cy, dist = queue.popleft()

            if dist > self._snap_radius:
                break

            for dx, dy in [
                (0, -1), (0, 1), (-1, 0), (1, 0),   # 十字
                (-1, -1), (-1, 1), (1, -1), (1, 1),  # 對角
            ]:
                nx, ny = cx + dx, cy + dy
                if (nx, ny) in visited:
                    continue
                if not (0 <= nx < w and 0 <= ny < h):
                    continue
                visited.add((nx, ny))
                if matrix_np[ny, nx] == 1:
                    return (nx, ny)
                queue.append((nx, ny, dist + 1))

        return None   # snap_radius 內無可行走點


# ──────────────────────────────────────────────
#  測試區塊
# ──────────────────────────────────────────────

if __name__ == "__main__":
    import cv2

    # ── 建立模擬 456x280 的 wall_mask ──
    MASK_W, MASK_H = 456, 280
    wall_mask = np.zeros((MASK_H, MASK_W), dtype=np.uint8)

    # 中間一條粗白線作為障礙物
    wall_mask[80:200, 200:225] = 255

    # 額外加一個 L 形障礙，讓路徑更有趣
    wall_mask[170:200, 150:225] = 255

    START  = (50,  150)
    TARGET = (400, 150)

    # ── 執行尋路 ──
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

    # ── 視覺化 ──
    vis = cv2.cvtColor(wall_mask, cv2.COLOR_GRAY2BGR)

    # 畫路徑（綠色折線）
    if len(path) >= 2:
        pts = np.array(path, dtype=np.int32).reshape(-1, 1, 2)
        cv2.polylines(vis, [pts], isClosed=False, color=(0, 220, 60), thickness=2)

    # 標記起點（藍色圓）和終點（紅色圓）
    cv2.circle(vis, START,  6, (255, 100, 0),   -1)
    cv2.circle(vis, TARGET, 6, (0,   60,  255), -1)
    cv2.putText(vis, "S", (START[0]  + 8, START[1]  - 6),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 200, 0), 1)
    cv2.putText(vis, "T", (TARGET[0] + 8, TARGET[1] - 6),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0,  120, 255), 1)

    # 若有吸附發生，標記吸附後的實際起終點
    pf = AStarPathfinder()
    matrix_np = np.where(wall_mask > 127, 0, 1).astype(np.int8)
    snapped_s = pf._snap_to_walkable(matrix_np, *START)
    snapped_t = pf._snap_to_walkable(matrix_np, *TARGET)
    if snapped_s and snapped_s != START:
        cv2.circle(vis, snapped_s, 4, (200, 255, 0), -1)
        cv2.putText(vis, "S'", (snapped_s[0] + 6, snapped_s[1] - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.35, (200, 255, 0), 1)
    if snapped_t and snapped_t != TARGET:
        cv2.circle(vis, snapped_t, 4, (0, 200, 255), -1)
        cv2.putText(vis, "T'", (snapped_t[0] + 6, snapped_t[1] - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 200, 255), 1)

    # 縮放顯示（放大 2 倍方便觀察）
    SCALE = 2
    vis_large = cv2.resize(vis, (MASK_W * SCALE, MASK_H * SCALE),
                           interpolation=cv2.INTER_NEAREST)

    cv2.putText(vis_large, f"Path length: {len(path)} steps",
                (10, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1)
    cv2.putText(vis_large, "Press 'q' to quit",
                (10, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (150, 150, 150), 1)

    cv2.imshow("A* Pathfinder Test", vis_large)
    while True:
        if cv2.waitKey(30) & 0xFF == ord("q"):
            break
    cv2.destroyAllWindows()
