"""
vision/minimap_analyzer.py
小地圖視覺感知模組 (Phase 5 Step 1)

負責從螢幕擷取小地圖區域，透過雙模偵測策略分析：
  - 自己的位置（青藍色 X 標記）
  - 目標的位置（橙色 X 標記）
  - 牆壁/邊界輪廓（淡紫色線條）

小地圖螢幕座標：左上 (1456, 0)，右下 (1912, 280)

── 雙模偵測策略 ──────────────────────────────────────────────────────
  每個標記的偵測流程：

    1. Template Matching（首選）
       若 vision/templates/ 目錄下有對應的模板圖片，
       優先使用 cv2.matchTemplate + TM_CCOEFF_NORMED 進行比對。
       信心值 ≥ TEMPLATE_THRESHOLD 才採用。

    2. HSV Centroid（備援）
       模板比對失敗 / 尚未建立模板時，改用 HSV 顏色範圍
       + cv2.findContours 計算輪廓重心。

  → 兩者結合：平時靠模板精準定位，場景特殊時 HSV 兜底，互補不互斥。

── 模板建立流程 ──────────────────────────────────────────────────────
  執行 __main__ 後，確認畫面中兩個標記都有被正確偵測（圓圈）：

    按 'e' → 自動把當前幀中「Self」和「Target」的偵測結果裁切
             存成模板（vision/templates/self_marker.png / target_marker.png）

  下次啟動程式後，load_templates() 會自動讀取並改用模板比對。

── 偵錯視窗 ──────────────────────────────────────────────────────────
  視窗 "Minimap Debug" ：左半 = 原始畫面（含標記），右半 = Target Mask
  視窗 "HSV Tuner"     ：6 個滑桿即時調整 Target (橙色 X) 的 HSV 範圍

  標記旁的標籤格式：  S[T:0.82]  → 用模板找到，信心 0.82
                      S[H]        → 用 HSV 找到（無信心值）
                      S[?]        → 找不到

── 面積過濾 (Contour Area Filter，僅 HSV 模式用) ─────────────────────
  MIN_MARKER_AREA < 面積 < MAX_MARKER_AREA 才採納
  實測 X 標記面積約 15~20 px²，MAX=40 可過濾大型 UI 雜訊
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path
import sys
from typing import List, Optional, Tuple

import cv2
import mss
import numpy as np

from core.paths import app_base_dir


def _minimap_template_dir() -> Path:
    """開發時用 vision/templates/；打包後用 exe 同層 vision/templates/。"""
    bundled = app_base_dir() / "vision" / "templates"
    if bundled.is_dir():
        return bundled
    return Path(__file__).resolve().parent / "templates"


# ──────────────────────────────────────────────
#  資料結構
# ──────────────────────────────────────────────

@dataclass
class MinimapState:
    """
    get_state() 的回傳值，封裝單一幀的小地圖解析結果。

    method 欄位值：
        "template" → 模板比對成功
        "hsv"      → HSV 備援成功
        "memory"   → 本幀未偵測到，使用追蹤器的記憶位置
        "none"     → 完全遺失
    """
    self_pos:        Optional[Tuple[int, int]]
    target_pos:      Optional[Tuple[int, int]]
    wall_mask:       np.ndarray
    self_method:     str   = field(default="none")   # "template"/"hsv"/"memory"/"none"
    target_method:   str   = field(default="none")
    self_conf:       float = field(default=0.0)
    target_conf:     float = field(default=0.0)
    # ── 追蹤器附加資訊 ──────────────────────────────────────────────────
    self_pos_raw:    Optional[Tuple[int, int]] = field(default=None)  # 未經平滑的原始偵測
    target_pos_raw:  Optional[Tuple[int, int]] = field(default=None)
    self_lost:       int = field(default=0)   # 連續遺失幀數（0 = 本幀有偵測到）
    target_lost:     int = field(default=0)
    # wall_mask 若經 path 用下採樣，每格對應之螢幕像素邊長（1=與截圖 1:1）
    wall_path_pixel_step: int = field(default=1)


# ──────────────────────────────────────────────
#  位置追蹤器
# ──────────────────────────────────────────────

class PositionTracker:
    """
    位置追蹤器：結合 EMA 平滑、最大位移過濾與遮擋記憶。

    特性
    ─────
    EMA 平滑
        指數移動平均，抑制單幀偵測噪聲，讓輸出位置連續不跳動。

    最大位移過濾
        單幀位移超過 max_jump_px 時暫時忽略（視為誤偵測）。
        若連續 jump_confirm 幀皆落在同一新位置附近，才承認為真實大移動
        （例如角色傳送、地圖縮放）。

    遮擋記憶
        偵測失敗（None）時，輸出仍延用上一刻記憶，最多持續 max_lost_frames 幀。
        超過後才放棄並回傳 None。
    """

    def __init__(
        self,
        smooth_alpha:    float = 0.45,  # EMA 權重；越大越跟隨新值，越小越平滑
        max_jump_px:     float = 60.0,  # 單幀最大合理位移（像素）
        max_lost_frames: int   = 12,    # 遺失後最多保留記憶的幀數
        jump_confirm:    int   = 3,     # 連續幾幀都超過 max_jump_px 才確認大移動
    ) -> None:
        self._alpha        = smooth_alpha
        self._max_jump     = max_jump_px
        self._max_lost     = max_lost_frames
        self._jump_confirm = jump_confirm

        self._pos:       Optional[Tuple[float, float]] = None
        self._lost_count: int = 0
        self._jump_count: int = 0
        self._jump_cand:  Optional[Tuple[float, float]] = None

    # ── 公開 API ─────────────────────────────────────────────────

    def update(self, raw: Optional[Tuple[int, int]]) -> Optional[Tuple[int, int]]:
        """
        輸入本幀原始偵測位置，輸出平滑後的最佳估計。

        Args:
            raw: 本幀偵測到的 (x, y)；None 表示本幀未偵測到。

        Returns:
            平滑後的位置（int 像素），或 None（長時間遺失後）。
        """
        if raw is not None:
            rx, ry = float(raw[0]), float(raw[1])

            if self._pos is None:
                # 第一次偵測：直接初始化
                self._pos       = (rx, ry)
                self._jump_count = 0
                self._jump_cand  = None
            else:
                px, py = self._pos
                dist = math.hypot(rx - px, ry - py)

                if dist <= self._max_jump:
                    # ── 正常移動幅度 → EMA 平滑 ──
                    a = self._alpha
                    self._pos = (
                        a * rx + (1.0 - a) * px,
                        a * ry + (1.0 - a) * py,
                    )
                    self._jump_count = 0
                    self._jump_cand  = None
                else:
                    # ── 位移過大 → 確認是否為連續跳變 ──
                    if self._jump_cand is not None:
                        cx, cy = self._jump_cand
                        if math.hypot(rx - cx, ry - cy) <= self._max_jump:
                            self._jump_count += 1   # 與候選一致：累計
                        else:
                            self._jump_count = 1    # 跑到另一個地方：重設
                            self._jump_cand  = (rx, ry)
                    else:
                        self._jump_count = 1
                        self._jump_cand  = (rx, ry)

                    if self._jump_count >= self._jump_confirm:
                        # 確認為真實大移動（傳送/縮放）→ 直接跳至新位置
                        self._pos       = (rx, ry)
                        self._jump_count = 0
                        self._jump_cand  = None

            self._lost_count = 0

        else:
            # ── 本幀未偵測到 ──
            if self._pos is not None:
                self._lost_count += 1
                if self._lost_count > self._max_lost:
                    # 長時間遺失 → 清除記憶
                    self._pos       = None
                    self._jump_count = 0
                    self._jump_cand  = None

        return self._int_pos()

    @property
    def lost_count(self) -> int:
        """當前連續遺失幀數（0 = 本幀有偵測到）。"""
        return self._lost_count

    @property
    def is_from_memory(self) -> bool:
        """本幀輸出是否來自記憶（raw 為 None 但仍有輸出）。"""
        return self._lost_count > 0 and self._pos is not None

    def reset(self) -> None:
        """清除所有狀態（場景切換時呼叫）。"""
        self._pos        = None
        self._lost_count = 0
        self._jump_count = 0
        self._jump_cand  = None

    # ── 私有 ─────────────────────────────────────────────────────

    def _int_pos(self) -> Optional[Tuple[int, int]]:
        if self._pos is None:
            return None
        return (int(round(self._pos[0])), int(round(self._pos[1])))

class MinimapAnalyzer:
    """
    小地圖分析器：雙模（Template Matching + HSV）偵測自己與目標的位置。

    HSV 備援閾值說明
    ─────────────────
    OpenCV HSV 範圍：H ∈ [0, 179]、S ∈ [0, 255]、V ∈ [0, 255]

    self_color   : 純綠色   (#00FF00) H ≈  50– 75（標準 120°）
    target_color : 純洋紅色 (#FF00FF) H ≈ 138–165，S ≥ 210
    wall_color   : 亮黃色輪廓         H ≈  18– 40（標準 60°，與目標完全不重疊）
    """

    # ── 擷取區域 ──  左上 (1562, 10) → 右下 (1906, 261)
    CAPTURE_REGION: dict = {
        "top":    10,
        "left":   1562,
        "width":  344,
        "height": 251,
    }

    # ── 模板設定 ────────────────────────────────────────────────────
    # 模板目錄見 _minimap_template_dir()（支援 PyInstaller onedir）
    # 儲存模板時，以中心點往外延伸的半徑（像素）；實際尺寸 = (2×HALF+1)²
    TEMPLATE_HALF: int = 12
    # 模板比對信心閾值（0~1），低於此值不採用，改用 HSV 備援
    TEMPLATE_THRESHOLD: float = 0.55

    # ── 自己（純綠色 #00FF00）HSV 備援閾值 ──
    # OpenCV H = 60（標準 120°），實心正方形，高飽和度高亮度
    SELF_HSV_LOWER = np.array([ 50, 180, 180], dtype=np.uint8)
    SELF_HSV_UPPER = np.array([ 75, 255, 255], dtype=np.uint8)

    # ── 目標（純洋紅色 #FF00FF）HSV 備援閾值 ──
    # OpenCV H = 150（標準 300°），S 下限設 210 以與低飽和牆壁區分
    TARGET_HSV_LOWER = np.array([138, 210, 180], dtype=np.uint8)
    TARGET_HSV_UPPER = np.array([165, 255, 255], dtype=np.uint8)

    # ── 牆壁（亮黃色輪廓）HSV 閾值 ──
    # 新牆體為純亮黃，OpenCV H≈30（標準 60°），高飽和高亮度
    WALL_HSV_LOWER = np.array([ 18, 150, 150], dtype=np.uint8)
    WALL_HSV_UPPER = np.array([ 40, 255, 255], dtype=np.uint8)

    # ── HSV 輪廓面積過濾（像素²，僅 HSV 備援時使用）──
    # 實心正方形面積遠大於舊的 X 標記，放寬上限
    MIN_MARKER_AREA: int =   4   # 2×2 最小值
    MAX_MARKER_AREA: int = 500   # 約 22×22 上限
    # 兩個同色塊重心至少相隔此像素，才視為「兩個明顯標記」（目標／自身多塊邏輯）
    MIN_MARKER_PAIR_SEP_PX: float = 12.0

    # ────────────────────────────────────────────────────────────────

    def __init__(
        self,
        capture_region:    Optional[dict]       = None,
        self_hsv_lower:    Optional[np.ndarray] = None,
        self_hsv_upper:    Optional[np.ndarray] = None,
        target_hsv_lower:  Optional[np.ndarray] = None,
        target_hsv_upper:  Optional[np.ndarray] = None,
        wall_hsv_lower:    Optional[np.ndarray] = None,
        wall_hsv_upper:    Optional[np.ndarray] = None,
        *,
        target_pick_farthest_when_pair: bool = True,
        self_pick_closest_to_center_when_pair: bool = True,
    ) -> None:
        # 若外部未傳入，則退回類別預設常數
        self._capture_region   = capture_region   if capture_region   is not None else self.CAPTURE_REGION
        self._self_hsv_lower   = self_hsv_lower   if self_hsv_lower   is not None else self.SELF_HSV_LOWER
        self._self_hsv_upper   = self_hsv_upper   if self_hsv_upper   is not None else self.SELF_HSV_UPPER
        self._target_hsv_lower = target_hsv_lower if target_hsv_lower is not None else self.TARGET_HSV_LOWER
        self._target_hsv_upper = target_hsv_upper if target_hsv_upper is not None else self.TARGET_HSV_UPPER
        self._wall_hsv_lower   = wall_hsv_lower   if wall_hsv_lower   is not None else self.WALL_HSV_LOWER
        self._wall_hsv_upper   = wall_hsv_upper   if wall_hsv_upper   is not None else self.WALL_HSV_UPPER
        self._target_pick_farthest_when_pair = bool(target_pick_farthest_when_pair)
        self._self_pick_closest_to_center_when_pair = bool(
            self_pick_closest_to_center_when_pair
        )
        # >1 時 analyze 輸出之 wall_mask 為尋路用下採樣（max pool），減少牆運算量
        self.path_wall_downsample: int = 1

        self._sct = mss.mss()
        self._self_template:   Optional[np.ndarray] = None
        self._target_template: Optional[np.ndarray] = None
        self.load_templates()

        # ── 位置追蹤器 ──────────────────────────────────────────────
        # self 與 target 各自獨立追蹤，參數可分別調整
        self._self_tracker   = PositionTracker(smooth_alpha=0.45, max_jump_px=60, max_lost_frames=12)
        self._target_tracker = PositionTracker(smooth_alpha=0.40, max_jump_px=60, max_lost_frames=12)

    # ── 模板管理 ──────────────────────────────────────────────────

    def load_templates(self) -> None:
        """
        從 TEMPLATE_DIR 載入模板圖片。
        若檔案不存在不報錯，仍可正常以 HSV 備援運作。
        """
        for attr, filename in [
            ("_self_template",   "self_marker.png"),
            ("_target_template", "target_marker.png"),
        ]:
            path = _minimap_template_dir() / filename
            if path.exists():
                tmpl = cv2.imread(str(path))
                if tmpl is not None:
                    setattr(self, attr, tmpl)

    @property
    def templates_loaded(self) -> dict:
        """回傳目前哪些模板已載入。"""
        return {
            "self":   self._self_template   is not None,
            "target": self._target_template is not None,
        }

    def save_template(
        self,
        frame_bgr: np.ndarray,
        center: Tuple[int, int],
        filename: str,
    ) -> Path:
        """
        從 frame_bgr 中以 center 為中心，裁切 (2×HALF+1)² 的模板並儲存。

        儲存後會立刻呼叫 load_templates() 使其生效，
        下一幀就能使用模板比對。

        Args:
            frame_bgr : 原始擷取幀（BGR）。
            center    : 裁切中心點 (x, y)。
            filename  : 輸出檔名，例如 "self_marker.png"。

        Returns:
            儲存後的完整路徑。
        """
        cx, cy = center
        h = self.TEMPLATE_HALF
        x1 = max(0, cx - h)
        y1 = max(0, cy - h)
        x2 = min(frame_bgr.shape[1], cx + h + 1)
        y2 = min(frame_bgr.shape[0], cy + h + 1)

        crop = frame_bgr[y1:y2, x1:x2]
        td = _minimap_template_dir()
        td.mkdir(parents=True, exist_ok=True)
        save_path = td / filename
        cv2.imwrite(str(save_path), crop)
        self.load_templates()   # 立刻重新載入使其生效
        return save_path

    # ── 擷取 / 分析 API ──────────────────────────────────────────

    def capture(self) -> np.ndarray:
        """
        擷取小地圖螢幕畫面，回傳 BGR 格式的 numpy array (H, W, 3)。
        """
        raw   = self._sct.grab(self._capture_region)
        frame = np.array(raw)
        return frame[:, :, :3]

    def analyze(self, frame_bgr: np.ndarray) -> MinimapState:
        """
        分析單一幀，回傳 MinimapState（含追蹤器平滑結果）。

        偵測流程：
            1. 對全幀做 HSV Mask（生成候選搜尋區域）。
            2. 先嘗試 Template Matching；若信心值不足，改用 HSV Centroid。
            3. 原始偵測結果交由 PositionTracker 平滑 + 遮擋記憶處理。
            4. 牆壁永遠使用 HSV Mask。
        """
        hsv    = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))

        # ── 產生 HSV Mask ──
        self_mask   = cv2.inRange(hsv, self._self_hsv_lower,   self._self_hsv_upper)
        target_mask = cv2.inRange(hsv, self._target_hsv_lower, self._target_hsv_upper)
        wall_mask   = cv2.inRange(hsv, self._wall_hsv_lower,   self._wall_hsv_upper)

        self_mask   = cv2.morphologyEx(self_mask,   cv2.MORPH_OPEN,  kernel)
        target_mask = cv2.morphologyEx(target_mask, cv2.MORPH_OPEN,  kernel)
        wall_mask   = cv2.morphologyEx(wall_mask,   cv2.MORPH_CLOSE, kernel)

        wp_step = max(1, int(self.path_wall_downsample))
        fh, fw = frame_bgr.shape[:2]
        if wp_step > 1:
            hn, wn = fh // wp_step, fw // wp_step
            if hn > 0 and wn > 0:
                cropped = wall_mask[: hn * wp_step, : wn * wp_step]
                wall_for_path = cropped.reshape(hn, wp_step, wn, wp_step).max(
                    axis=(1, 3)
                ).astype(np.uint8)
            else:
                wall_for_path = wall_mask
                wp_step = 1
        else:
            wall_for_path = wall_mask

        # ── 雙模偵測（原始值）──
        self_raw,   self_method,   self_conf   = self._resolve_self_position(
            frame_bgr, self_mask
        )
        target_raw, target_method, target_conf = self._resolve_target_position(
            frame_bgr, target_mask, self_raw
        )

        # ── PositionTracker：平滑 + 遮擋記憶 ──
        self_pos   = self._self_tracker.update(self_raw)
        target_pos = self._target_tracker.update(target_raw)

        # 若輸出來自記憶（本幀未偵測到），更新 method 標記
        if self_raw is None and self_pos is not None:
            self_method = "memory"
        if target_raw is None and target_pos is not None:
            target_method = "memory"

        return MinimapState(
            self_pos=self_pos,
            target_pos=target_pos,
            wall_mask=wall_for_path,
            self_method=self_method,
            target_method=target_method,
            self_conf=self_conf,
            target_conf=target_conf,
            self_pos_raw=self_raw,
            target_pos_raw=target_raw,
            self_lost=self._self_tracker.lost_count,
            target_lost=self._target_tracker.lost_count,
            wall_path_pixel_step=wp_step,
        )

    def get_state(self) -> MinimapState:
        """擷取畫面並分析，一步到位的便利方法。"""
        return self.analyze(self.capture())

    def reset_trackers(self) -> None:
        """
        重置兩個位置追蹤器的狀態。

        在以下情況呼叫：
          - 切換地圖 / 場景
          - 長時間暫停後重新開始跟隨
          - 偵測到位置明顯異常時手動重設
        """
        self._self_tracker.reset()
        self._target_tracker.reset()

    # ── 私有方法 ──────────────────────────────────────────────────

    def _detect_marker(
        self,
        frame_bgr: np.ndarray,
        template: Optional[np.ndarray],
        hsv_mask: np.ndarray,
    ) -> Tuple[Optional[Tuple[int, int]], str, float]:
        """
        雙模偵測核心：先嘗試 Template，不足時 fallback 到 HSV。

        Returns:
            (position, method, confidence)
        """
        # ── 1. Template Matching ──
        if template is not None:
            pos, conf = self._find_by_template(frame_bgr, template, hsv_mask)
            if pos is not None:
                return pos, "template", conf

        # ── 2. HSV Centroid（備援）──
        pos = self._find_centroid(hsv_mask)
        if pos is not None:
            return pos, "hsv", 0.0

        return None, "none", 0.0

    def _list_marker_centroids_by_area(self, mask: np.ndarray) -> List[Tuple[int, int]]:
        """mask 內所有符合面積門檻的輪廓重心，由大到小排序（自身／目標共用）。"""
        contours, _ = cv2.findContours(
            mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        items: list[tuple[float, Tuple[int, int]]] = []
        for c in contours:
            a = cv2.contourArea(c)
            if not (self.MIN_MARKER_AREA <= a <= self.MAX_MARKER_AREA):
                continue
            M = cv2.moments(c)
            if M["m00"] == 0:
                continue
            cx = int(M["m10"] / M["m00"])
            cy = int(M["m01"] / M["m00"])
            items.append((float(a), (cx, cy)))
        items.sort(key=lambda t: t[0], reverse=True)
        return [p for _, p in items]

    def _resolve_self_position(
        self,
        frame_bgr: np.ndarray,
        self_mask: np.ndarray,
    ) -> Tuple[Optional[Tuple[int, int]], str, float]:
        """
        自身點解析：若 HSV 出現至少兩個明顯分離的自身色塊，
        則選重心最接近擷取畫面幾何中心者；否則走模板 + 單一 HSV 重心（原邏輯）。
        """
        ranked = self._list_marker_centroids_by_area(self_mask)
        if (
            self._self_pick_closest_to_center_when_pair
            and len(ranked) >= 2
        ):
            ax, ay = ranked[0]
            bx, by = ranked[1]
            if math.hypot(ax - bx, ay - by) >= self.MIN_MARKER_PAIR_SEP_PX:
                fh, fw = frame_bgr.shape[:2]
                cx = 0.5 * float(max(fw - 1, 0))
                cy = 0.5 * float(max(fh - 1, 0))
                closest = min(
                    ranked,
                    key=lambda p: math.hypot(p[0] - cx, p[1] - cy),
                )
                return closest, "hsv", 0.0

        return self._detect_marker(
            frame_bgr, self._self_template, self_mask
        )

    def _resolve_target_position(
        self,
        frame_bgr: np.ndarray,
        target_mask: np.ndarray,
        self_ref: Optional[Tuple[int, int]],
    ) -> Tuple[Optional[Tuple[int, int]], str, float]:
        """
        目標點解析：若 HSV 出現至少兩個明顯分離的色塊且本幀已偵測到自身，
        則選與自身歐氏距離最遠的那一塊；否則走模板 + 單一 HSV 重心（原邏輯）。
        """
        ranked = self._list_marker_centroids_by_area(target_mask)
        if (
            self._target_pick_farthest_when_pair
            and self_ref is not None
            and len(ranked) >= 2
        ):
            ax, ay = ranked[0]
            bx, by = ranked[1]
            if math.hypot(ax - bx, ay - by) >= self.MIN_MARKER_PAIR_SEP_PX:
                sx, sy = self_ref
                farthest = max(
                    ranked,
                    key=lambda p: math.hypot(p[0] - sx, p[1] - sy),
                )
                return farthest, "hsv", 0.0

        return self._detect_marker(
            frame_bgr, self._target_template, target_mask
        )

    def _find_by_template(
        self,
        frame_bgr: np.ndarray,
        template: np.ndarray,
        hsv_mask: Optional[np.ndarray] = None,
    ) -> Tuple[Optional[Tuple[int, int]], float]:
        """
        在 frame_bgr 中搜尋 template，回傳 (center, confidence)。

        搜尋策略
        ─────────
        若提供 hsv_mask，先將 mask 膨脹以建立候選搜尋視窗，
        再對該視窗外的像素清零後做 matchTemplate。
        這樣可以大幅降低在背景中的假陽性，同時不影響在正確區域的
        偵測（即使 HSV 找色稍有偏差，膨脹後的 mask 仍有足夠餘裕）。

        若 mask 完全空白（無候選區域），退化為全幀搜尋。
        """
        th, tw = template.shape[:2]
        fh, fw = frame_bgr.shape[:2]
        if th >= fh or tw >= fw:
            return None, 0.0

        if hsv_mask is not None and np.any(hsv_mask > 0):
            # 膨脹 mask，半徑 = 模板對角線長度，確保視窗涵蓋整個標記
            dilation_r = int((th**2 + tw**2) ** 0.5) + self.TEMPLATE_HALF
            dilate_k   = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (dilation_r * 2 + 1, dilation_r * 2 + 1)
            )
            search_mask  = cv2.dilate(hsv_mask, dilate_k)
            mask_3ch     = cv2.cvtColor(search_mask, cv2.COLOR_GRAY2BGR)
            search_frame = cv2.bitwise_and(frame_bgr, mask_3ch)
        else:
            # mask 空白（顏色完全不在範圍內）→ 全幀搜尋
            search_frame = frame_bgr

        result = cv2.matchTemplate(search_frame, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)

        if max_val < self.TEMPLATE_THRESHOLD:
            return None, float(max_val)

        center = (max_loc[0] + tw // 2, max_loc[1] + th // 2)
        return center, float(max_val)

    def _find_centroid(
        self,
        mask: np.ndarray,
        min_area: Optional[int] = None,
        max_area: Optional[int] = None,
    ) -> Optional[Tuple[int, int]]:
        """
        在二值化 mask 中找面積最大且在合理範圍內的輪廓，
        回傳其重心 (x, y)；找不到則回傳 None。
        """
        if min_area is None:
            min_area = self.MIN_MARKER_AREA
        if max_area is None:
            max_area = self.MAX_MARKER_AREA

        contours, _ = cv2.findContours(
            mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        if not contours:
            return None

        valid = [c for c in contours if min_area <= cv2.contourArea(c) <= max_area]
        if not valid:
            return None

        largest = max(valid, key=cv2.contourArea)
        M = cv2.moments(largest)
        if M["m00"] == 0:
            return None

        return (int(M["m10"] / M["m00"]), int(M["m01"] / M["m00"]))

    def close(self) -> None:
        """釋放 mss 資源。"""
        self._sct.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


# ──────────────────────────────────────────────
#  偵錯 / 測試迴圈
# ──────────────────────────────────────────────

def _label(method: str, conf: float) -> str:
    """產生標記旁的偵錯標籤字串。"""
    if method == "template":
        return f"[T:{conf:.2f}]"
    if method == "hsv":
        return "[H]"
    if method == "memory":
        return "[M]"    # 記憶位置（遮擋中）
    return "[?]"


def _build_debug_frame(
    frame_bgr: np.ndarray,
    state: MinimapState,
    target_mask: np.ndarray,
) -> np.ndarray:
    """
    在原始畫面上疊加偵錯標記，右側拼接 Target Mask 黑白圖。

    標記說明：
      綠圈（實線） = Self 已偵測
      綠圈（虛線） = Self 記憶位置（遮擋中）
      紅圈（實線） = Target 已偵測
      藍紫圈（虛線）= Target 記憶位置（遮擋中）
      小十字   = 本幀原始偵測點（與平滑位置不同時顯示）

    標籤：[T:0.82]=模板  [H]=HSV備援  [M]=記憶  [?]=遺失
    """
    vis = frame_bgr.copy()

    # ── Self ──
    if state.self_pos is not None:
        cx, cy = state.self_pos
        is_mem = state.self_lost > 0
        if is_mem:
            color = (180, 220, 180)   # 淡綠 = 記憶
            thick = 1
        elif state.self_method == "template":
            color = (0, 255, 0)       # 亮綠 = 模板
            thick = 2
        else:
            color = (0, 200, 100)     # 中綠 = HSV
            thick = 2
        cv2.circle(vis, (cx, cy), 9, color, thick)
        lbl = "S" + _label(state.self_method, state.self_conf)
        if is_mem:
            lbl += f"×{state.self_lost}"
        cv2.putText(vis, lbl, (cx + 10, cy - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.38, color, 1)
        # 原始偵測點（若與平滑位置不同則顯示小十字）
        if state.self_pos_raw and state.self_pos_raw != state.self_pos:
            rx, ry = state.self_pos_raw
            cv2.drawMarker(vis, (rx, ry), (100, 255, 100),
                           cv2.MARKER_CROSS, 7, 1)

    # ── Target ──
    if state.target_pos is not None:
        tx, ty = state.target_pos
        is_mem = state.target_lost > 0
        if is_mem:
            color = (200, 180, 255)   # 淡紫 = 記憶
            thick = 1
        elif state.target_method == "template":
            color = (0, 0, 255)       # 亮紅 = 模板
            thick = 2
        else:
            color = (0, 100, 220)     # 橙紅 = HSV
            thick = 2
        cv2.circle(vis, (tx, ty), 9, color, thick)
        lbl = "T" + _label(state.target_method, state.target_conf)
        if is_mem:
            lbl += f"×{state.target_lost}"
        cv2.putText(vis, lbl, (tx + 10, ty - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.38, color, 1)
        # 原始偵測點
        if state.target_pos_raw and state.target_pos_raw != state.target_pos:
            rx, ry = state.target_pos_raw
            cv2.drawMarker(vis, (rx, ry), (100, 100, 255),
                           cv2.MARKER_CROSS, 7, 1)

    mask_3ch = cv2.cvtColor(target_mask, cv2.COLOR_GRAY2BGR)
    cv2.putText(mask_3ch, "Target Mask", (4, 16),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (80, 220, 80), 1)
    cv2.putText(mask_3ch, "(HSV fallback view)", (4, 30),
                cv2.FONT_HERSHEY_SIMPLEX, 0.33, (120, 120, 120), 1)

    return np.hstack([vis, mask_3ch])


# ── HSV Tuner 滑桿設定 ────────────────────────────────────────────
_TB_DEFAULTS = {
    "H_MIN": 140,   # 洋紅色 #FF00FF
    "H_MAX": 165,
    "S_MIN": 180,
    "S_MAX": 255,
    "V_MIN": 180,
    "V_MAX": 255,
}
_TUNER_WIN = "HSV Tuner"


def _create_trackbars() -> None:
    blank = np.zeros((60, 400, 3), dtype=np.uint8)
    cv2.imshow(_TUNER_WIN, blank)
    cv2.createTrackbar("H_MIN", _TUNER_WIN, _TB_DEFAULTS["H_MIN"], 179, lambda _: None)
    cv2.createTrackbar("H_MAX", _TUNER_WIN, _TB_DEFAULTS["H_MAX"], 179, lambda _: None)
    cv2.createTrackbar("S_MIN", _TUNER_WIN, _TB_DEFAULTS["S_MIN"], 255, lambda _: None)
    cv2.createTrackbar("S_MAX", _TUNER_WIN, _TB_DEFAULTS["S_MAX"], 255, lambda _: None)
    cv2.createTrackbar("V_MIN", _TUNER_WIN, _TB_DEFAULTS["V_MIN"], 255, lambda _: None)
    cv2.createTrackbar("V_MAX", _TUNER_WIN, _TB_DEFAULTS["V_MAX"], 255, lambda _: None)


def _read_trackbars() -> Tuple[np.ndarray, np.ndarray]:
    lower = np.array([
        cv2.getTrackbarPos("H_MIN", _TUNER_WIN),
        cv2.getTrackbarPos("S_MIN", _TUNER_WIN),
        cv2.getTrackbarPos("V_MIN", _TUNER_WIN),
    ], dtype=np.uint8)
    upper = np.array([
        cv2.getTrackbarPos("H_MAX", _TUNER_WIN),
        cv2.getTrackbarPos("S_MAX", _TUNER_WIN),
        cv2.getTrackbarPos("V_MAX", _TUNER_WIN),
    ], dtype=np.uint8)
    return lower, upper


def _set_topmost(*window_names: str) -> None:
    """
    將指定的 OpenCV 視窗設為 Always-on-Top（Windows only）。

    必須在 cv2.imshow() + cv2.waitKey(1) 至少執行一次後才能呼叫，
    因為視窗要先讓 Windows 完成建立才能透過 Win32 API 找到它。

    Args:
        *window_names: 一個或多個視窗標題字串。
    """
    if sys.platform != "win32":
        return

    import ctypes
    user32 = ctypes.windll.user32
    HWND_TOPMOST = -1
    SWP_NOMOVE   = 0x0002
    SWP_NOSIZE   = 0x0001
    flags        = SWP_NOMOVE | SWP_NOSIZE

    for name in window_names:
        hwnd = user32.FindWindowW(None, name)
        if hwnd:
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)


if __name__ == "__main__":
    TARGET_FPS  = 20
    FRAME_DELAY = 1.0 / TARGET_FPS

    r = MinimapAnalyzer.CAPTURE_REGION
    print("=== Minimap Analyzer Debug（雙模偵測 + 位置追蹤）===")
    print(f"擷取區域 : 左上 ({r['left']}, {r['top']}) → "
          f"右下 ({r['left']+r['width']}, {r['top']+r['height']})  "
          f"[{r['width']} × {r['height']} px]")
    print(f"模板目錄 : {_minimap_template_dir()}")
    print(f"目標 FPS : {TARGET_FPS}")
    print()
    print("標籤說明：")
    print("  S[T:0.82] = Self 用模板找到，信心 0.82")
    print("  S[H]      = Self 用 HSV 備援找到")
    print("  S[?]      = Self 找不到")
    print()
    print("按鍵：")
    print("  e → 把當前幀的偵測結果存成模板（self_marker.png / target_marker.png）")
    print("      ※ 兩個標記都要先被找到（圓圈出現）才能存")
    print("  p → 列印目前 HSV 滑桿數值（可貼回程式碼）")
    print("  s → 截圖存檔")
    print("  q → 退出\n")

    screenshot_count = 0
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))

    with MinimapAnalyzer() as analyzer:
        # 啟動時顯示模板載入狀態
        tl = analyzer.templates_loaded
        print(f"模板載入：Self={'✓' if tl['self'] else '✗'}  "
              f"Target={'✓' if tl['target'] else '✗'}")
        if not any(tl.values()):
            print("  → 尚無模板，目前使用 HSV 備援模式")
            print("  → 等畫面中出現標記後按 'e' 建立模板\n")
        else:
            print()

        _create_trackbars()

        _topmost_set = False   # 只需設定一次
        while True:
            t_start = time.perf_counter()

            frame = analyzer.capture()
            hsv   = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)

            # ── 從滑桿讀取 Target 的即時 HSV 閾值 ──
            tuner_lower, tuner_upper = _read_trackbars()
            live_target_mask = cv2.inRange(hsv, tuner_lower, tuner_upper)
            live_target_mask = cv2.morphologyEx(
                live_target_mask, cv2.MORPH_OPEN, kernel
            )

            # ── 完整分析（使用固定閾值 + 模板）──
            state = analyzer.analyze(frame)

            # ── 終端機輸出 ──
            sp = state.self_pos
            tp = state.target_pos
            self_str   = f"({sp[0]:3d},{sp[1]:3d}){_label(state.self_method,state.self_conf)}" \
                         if sp else "  NOT FOUND  "
            target_str = f"({tp[0]:3d},{tp[1]:3d}){_label(state.target_method,state.target_conf)}" \
                         if tp else "  NOT FOUND  "
            print(
                f"\r[Self]{self_str}  [Target]{target_str}  "
                f"H[{tuner_lower[0]:3d}~{tuner_upper[0]:3d}] "
                f"S[{tuner_lower[1]:3d}~{tuner_upper[1]:3d}] "
                f"V[{tuner_lower[2]:3d}~{tuner_upper[2]:3d}]",
                end="", flush=True,
            )

            debug_frame = _build_debug_frame(frame, state, live_target_mask)
            cv2.imshow("Minimap Debug", debug_frame)

            key = cv2.waitKey(1) & 0xFF

            # 第一幀渲染完後設頂置（waitKey 後視窗才真正建立完成）
            if not _topmost_set:
                _set_topmost("Minimap Debug", _TUNER_WIN)
                _topmost_set = True

            if key == ord("q"):
                print("\n結束偵錯。")
                break

            elif key == ord("e"):
                # ── 存模板 ──
                saved = []
                if state.self_pos is not None:
                    p = analyzer.save_template(frame, state.self_pos, "self_marker.png")
                    saved.append(f"Self  → {p}")
                if state.target_pos is not None:
                    p = analyzer.save_template(frame, state.target_pos, "target_marker.png")
                    saved.append(f"Target→ {p}")
                if saved:
                    print(f"\n模板已儲存：")
                    for s in saved:
                        print(f"  {s}")
                    tl = analyzer.templates_loaded
                    print(f"  現在：Self={'✓' if tl['self'] else '✗'}  "
                          f"Target={'✓' if tl['target'] else '✗'}")
                else:
                    print("\n  ✗ 無偵測結果，無法儲存模板（請先確認圓圈出現）")

            elif key == ord("p"):
                print(
                    f"\n>>> TARGET_HSV_LOWER = np.array([{tuner_lower[0]:3d}, "
                    f"{tuner_lower[1]:3d}, {tuner_lower[2]:3d}], dtype=np.uint8)"
                )
                print(
                    f">>> TARGET_HSV_UPPER = np.array([{tuner_upper[0]:3d}, "
                    f"{tuner_upper[1]:3d}, {tuner_upper[2]:3d}], dtype=np.uint8)"
                )

            elif key == ord("s"):
                screenshot_count += 1
                fname = f"minimap_debug_{screenshot_count:03d}.png"
                cv2.imwrite(fname, debug_frame)
                print(f"\n截圖已存至 {fname}")

            elapsed    = time.perf_counter() - t_start
            sleep_time = FRAME_DELAY - elapsed
            if sleep_time > 0:
                time.sleep(sleep_time)

    cv2.destroyAllWindows()
