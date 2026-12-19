"""
vision/vanilla_minimap_detector.py
1080p 原版 POE2 右上角小地圖偵測器（無須修改 GGPK）。

負責：
  1. 原版橘色 P1 ×（H≈11, S≈218）與青藍色 P2 ×（H≈101, S≈215）辨識，
     嚴格過濾黃色 NPC ×（H≈24, S≈130）與青色外牆邊線。
  2. 套用本機雙人同屏（Couch Co-op）幾何先驗：
     (P1 + P2) / 2 靠近小地圖中心，且可與主畫面方向向量交叉評分。
  3. 原版藍白／淡紫牆線提取（H∈[90,138], S∈[28,220], V≥95），
     自動排除疊在小地圖上的純白 NPC／物品文字標籤（如「重鑄台」「倉庫」）。
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from vision.follow_types import (
    DEFAULT_MINIMAP_REGION,
    PlayerDetection,
    Point,
    cv_imread,
    cv_imwrite,
    template_dir,
)
from vision.minimap_palettes import (
    DEFAULT_PALETTE_KEY,
    MinimapPalette,
    get_minimap_palette,
)

logger = logging.getLogger(__name__)


class VanillaMinimapDetector:
    """原版 POE2 小地圖分析器：雙人 × 標記 + 原版牆壁遮罩。"""

    # 原版 1080p 實測 HSV 閾值（嚴格區隔橘 P1 / 藍 P2 / 黃 NPC / 藍白牆線）
    P1_HSV_LOWER = np.array([5, 135, 115], dtype=np.uint8)
    P1_HSV_UPPER = np.array([18, 255, 255], dtype=np.uint8)

    P2_HSV_LOWER = np.array([92, 135, 115], dtype=np.uint8)
    P2_HSV_UPPER = np.array([118, 255, 255], dtype=np.uint8)

    # 牆線要求帶藍紫色調（S>=28），可濾除純白/淺灰標籤文字
    WALL_HSV_LOWER = np.array([90, 28, 95], dtype=np.uint8)
    WALL_HSV_UPPER = np.array([138, 220, 255], dtype=np.uint8)

    # 金黃牆補丁自動偵測（實測 screenshot_new2.png：牆線 H∈[26,29], 連通像素 > 4000px；原版 <= 52px）
    GOLD_WALL_HSV_LOWER = np.array([23, 105, 100], dtype=np.uint8)
    GOLD_WALL_HSV_UPPER = np.array([35, 255, 255], dtype=np.uint8)
    GOLD_WALL_AUTO_MIN_PIXELS: int = 350

    TEMPLATE_THRESHOLD: float = 0.55
    WALL_MIN_COMPONENT_AREA: int = 35

    def __init__(
        self,
        *,
        minimap_region: Optional[dict[str, int]] = None,
        templates_path: Optional[Path] = None,
        path_wall_downsample: int = 3,
        palette: Optional[MinimapPalette | str] = None,
    ) -> None:
        self.minimap_region: dict[str, int] = dict(
            minimap_region or DEFAULT_MINIMAP_REGION
        )
        self._templates_path = templates_path or template_dir()
        self.path_wall_downsample = max(1, int(path_wall_downsample))

        self._p1_tmpl: Optional[np.ndarray] = None
        self._p2_tmpl: Optional[np.ndarray] = None
        self._close_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        self._palette: MinimapPalette = get_minimap_palette(DEFAULT_PALETTE_KEY)
        self.set_palette(palette or DEFAULT_PALETTE_KEY)
        self.reload_templates()

    def set_palette(self, palette: MinimapPalette | str) -> None:
        """套用指定小地圖配色（可為內建 key、自訂 JSON key 或 MinimapPalette 實例）。"""
        pal = (
            palette
            if isinstance(palette, MinimapPalette)
            else get_minimap_palette(str(palette))
        )
        self._palette = pal
        (
            self._p1_lo,
            self._p1_hi,
            self._p2_lo,
            self._p2_hi,
            self._wall_lo,
            self._wall_hi,
        ) = pal.as_arrays()
        self._p1_hue_range = pal.p1_hue_range
        self._p2_hue_range = pal.p2_hue_range
        self._wall_min_area = pal.wall_min_area

    @property
    def palette(self) -> MinimapPalette:
        return self._palette

    def reload_templates(self) -> None:
        td = self._templates_path
        self._p1_tmpl = cv_imread(td / "minimap_p1.png", cv2.IMREAD_COLOR)
        self._p2_tmpl = cv_imread(td / "minimap_p2.png", cv2.IMREAD_COLOR)

    @property
    def templates_ready(self) -> dict[str, bool]:
        return {
            "p1": self._p1_tmpl is not None,
            "p2": self._p2_tmpl is not None,
        }

    def crop_minimap(
        self,
        full_frame_bgr: np.ndarray,
        *,
        region: Optional[dict[str, int]] = None,
    ) -> np.ndarray:
        """從完整遊戲畫面裁切出右上角小地圖區域。"""
        reg = region if region is not None else self.minimap_region
        fh, fw = full_frame_bgr.shape[:2]
        x1 = max(0, min(int(reg.get("left", 1548)), fw - 1))
        y1 = max(0, min(int(reg.get("top", 5)), fh - 1))
        x2 = max(x1 + 1, min(x1 + int(reg.get("width", 362)), fw))
        y2 = max(y1 + 1, min(y1 + int(reg.get("height", 275)), fh))
        return full_frame_bgr[y1:y2, x1:x2]

    def analyze_minimap(
        self,
        mm_bgr: np.ndarray,
        *,
        screen_hint_vec: Optional[tuple[float, float]] = None,
        downsample_step: Optional[int] = None,
    ) -> tuple[
        Optional[PlayerDetection],
        Optional[PlayerDetection],
        np.ndarray,
        int,
    ]:
        """
        分析已裁切的小地圖畫面。

        Args:
            mm_bgr: 小地圖 BGR 圖。
            screen_hint_vec: 選填，主畫面偵測到的單位向量 (P1 -> P2)，供同屏配對加權。
            downsample_step: 覆寫牆壁下採樣倍數（預設使用 self.path_wall_downsample）。

        Returns:
            (p1_det, p2_det, wall_mask_for_path, wall_step)
        """
        if mm_bgr is None or mm_bgr.size == 0:
            return None, None, np.zeros((1, 1), dtype=np.uint8), 1

        hsv = cv2.cvtColor(mm_bgr, cv2.COLOR_BGR2HSV)
        mh, mw = mm_bgr.shape[:2]

        p1_cands = self._find_candidates(mm_bgr, hsv, is_p1=True)
        p2_cands = self._find_candidates(mm_bgr, hsv, is_p1=False)

        p1_det, p2_det = self._select_coop_pair(
            p1_cands, p2_cands, (mw * 0.5, mh * 0.5), screen_hint_vec
        )

        # 提取原版藍白牆壁遮罩，並挖空已偵測的 P1 / P2 標記
        wall_full = self._extract_wall_mask(
            hsv,
            p1_det.pos if p1_det is not None else None,
            p2_det.pos if p2_det is not None else None,
        )

        step = max(
            1,
            int(
                downsample_step
                if downsample_step is not None
                else self.path_wall_downsample
            ),
        )
        if step > 1 and mh >= step and mw >= step:
            hn, wn = mh // step, mw // step
            cropped = wall_full[: hn * step, : wn * step]
            wall_out = (
                cropped.reshape(hn, step, wn, step).max(axis=(1, 3)).astype(np.uint8)
            )
        else:
            wall_out = wall_full
            step = 1

        return p1_det, p2_det, wall_out, step

    def _find_candidates(
        self,
        mm_bgr: np.ndarray,
        hsv: np.ndarray,
        *,
        is_p1: bool,
        max_candidates: int = 5,
    ) -> list[PlayerDetection]:
        tmpl = self._p1_tmpl if is_p1 else self._p2_tmpl
        lo = self._p1_lo if is_p1 else self._p2_lo
        hi = self._p1_hi if is_p1 else self._p2_hi
        mh, mw = mm_bgr.shape[:2]

        color_mask = cv2.inRange(hsv, lo, hi)
        candidates: list[PlayerDetection] = []

        # 1. 模板比對 + 色彩純度驗證（避開黃色 NPC × 與藍色長牆）
        if tmpl is not None and tmpl.shape[0] < mh and tmpl.shape[1] < mw:
            th, tw = tmpl.shape[:2]
            res = cv2.matchTemplate(mm_bgr, tmpl, cv2.TM_CCOEFF_NORMED)
            work = res.copy()
            for _ in range(max_candidates * 3):
                _, mv, _, ml = cv2.minMaxLoc(work)
                if not np.isfinite(mv) or mv < self.TEMPLATE_THRESHOLD:
                    break
                cx = int(ml[0]) + tw // 2
                cy = int(ml[1]) + th // 2
                cv2.circle(work, ml, max(tw, th), -1.0, -1)

                # 驗證該位置確實具備對應 P1(橘) / P2(藍) 飽和色，濾除黃 NPC ×
                if not self._verify_marker_color(color_mask, hsv, cx, cy, is_p1=is_p1):
                    continue
                candidates.append(
                    PlayerDetection(pos=(cx, cy), confidence=min(1.0, float(mv)), method="template")
                )
                if len(candidates) >= max_candidates:
                    break

        # 2. 若模板未命中，退回 HSV 孤立小塊偵測（面積與長寬比限制排除長牆）
        if not candidates:
            cnts, _ = cv2.findContours(
                color_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )
            scored: list[tuple[float, Point]] = []
            for c in cnts:
                area = cv2.contourArea(c)
                if not (6.0 <= area <= 110.0):
                    continue
                bx, by, bw, bh = cv2.boundingRect(c)
                if bw > 18 or bh > 18 or bw < 4 or bh < 4:
                    continue
                ratio = bw / max(bh, 1)
                if not (0.5 <= ratio <= 2.0):
                    continue
                cx = bx + bw // 2
                cy = by + bh // 2
                # P2 額外檢查：避免選到牆線末端小碎片（牆線周圍有大片相連牆）
                if not is_p1 and self._looks_like_wall_edge(hsv, cx, cy):
                    continue
                scored.append((float(area), (cx, cy)))
            scored.sort(key=lambda t: t[0], reverse=True)
            for _, pt in scored[:max_candidates]:
                candidates.append(
                    PlayerDetection(pos=pt, confidence=0.60, method="color")
                )

        return candidates

    def _verify_marker_color(
        self,
        color_mask: np.ndarray,
        hsv: np.ndarray,
        cx: int,
        cy: int,
        *,
        is_p1: bool,
    ) -> bool:
        h, w = color_mask.shape[:2]
        x1, x2 = max(0, cx - 5), min(w, cx + 6)
        y1, y2 = max(0, cy - 5), min(h, cy + 6)
        patch_m = color_mask[y1:y2, x1:x2]
        px_cnt = int(np.count_nonzero(patch_m))
        if px_cnt < 5:
            return False
        sel_h = hsv[y1:y2, x1:x2][patch_m > 0][:, 0]
        med_h = float(np.median(sel_h))
        lo_h, hi_h = self._p1_hue_range if is_p1 else self._p2_hue_range
        return lo_h <= med_h <= hi_h

    @staticmethod
    def _looks_like_wall_edge(hsv: np.ndarray, cx: int, cy: int) -> bool:
        """若候選點周圍 17×17 內有過多亮藍像素（> 75 px），多半是弧形外牆而非 8×8 的 P2 ×。"""
        h, w = hsv.shape[:2]
        x1, x2 = max(0, cx - 8), min(w, cx + 9)
        y1, y2 = max(0, cy - 8), min(h, cy + 9)
        sub = hsv[y1:y2, x1:x2]
        cyan_wall = cv2.inRange(sub, (90, 80, 120), (125, 255, 255))
        return int(np.count_nonzero(cyan_wall)) > 75

    @staticmethod
    def _select_coop_pair(
        p1_cands: list[PlayerDetection],
        p2_cands: list[PlayerDetection],
        mm_center: tuple[float, float],
        screen_hint_vec: Optional[tuple[float, float]],
    ) -> tuple[Optional[PlayerDetection], Optional[PlayerDetection]]:
        """
        套用本機雙人同屏先驗選出最佳 (P1, P2)：
          - 單邊有候選時：選 confidence 最高且接近小地圖中心者
          - 雙邊皆有候選時：同時考量模板信心、中點距小地圖中心距離、以及與主畫面向量一致性
        """
        cx, cy = mm_center
        diag = max(1.0, math.hypot(cx * 2.0, cy * 2.0))

        def _single_score(d: PlayerDetection) -> float:
            dist_c = math.hypot(d.pos[0] - cx, d.pos[1] - cy) / diag
            return d.confidence - 0.55 * dist_c

        if not p1_cands and not p2_cands:
            return None, None
        if not p2_cands:
            return max(p1_cands, key=_single_score), None
        if not p1_cands:
            return None, max(p2_cands, key=_single_score)

        best_score = -1e9
        best_pair: tuple[PlayerDetection, PlayerDetection] = (p1_cands[0], p2_cands[0])

        for d1 in p1_cands:
            for d2 in p2_cands:
                mid_x = 0.5 * (d1.pos[0] + d2.pos[0])
                mid_y = 0.5 * (d1.pos[1] + d2.pos[1])
                mid_err = math.hypot(mid_x - cx, mid_y - cy) / diag
                score = d1.confidence + d2.confidence - 1.1 * mid_err

                if screen_hint_vec is not None:
                    vx = float(d2.pos[0] - d1.pos[0])
                    vy = float(d2.pos[1] - d1.pos[1])
                    vn = math.hypot(vx, vy)
                    if vn > 2.0:
                        cos_sim = (vx * screen_hint_vec[0] + vy * screen_hint_vec[1]) / vn
                        score += 0.65 * cos_sim

                if score > best_score:
                    best_score = score
                    best_pair = (d1, d2)

        return best_pair

    def _extract_wall_mask(
        self,
        hsv: np.ndarray,
        p1_pos: Optional[Point],
        p2_pos: Optional[Point],
    ) -> np.ndarray:
        # 原版配色模式自動相容「金黃牆補丁」：若小地圖出現大量連通金黃牆線（>= 350px，排除零星黃色 NPC），
        # 自動切換以金黃牆線建立 A* 障礙遮罩，避免漏抓內牆或把外圈探索青光當作牆壁。
        use_gold = False
        if self._palette.key == "vanilla":
            gold_raw = cv2.inRange(hsv, self.GOLD_WALL_HSV_LOWER, self.GOLD_WALL_HSV_UPPER)
            if p1_pos is not None:
                cv2.circle(gold_raw, p1_pos, 9, 0, -1)
            if p2_pos is not None:
                cv2.circle(gold_raw, p2_pos, 9, 0, -1)
            gold_closed = cv2.morphologyEx(gold_raw, cv2.MORPH_CLOSE, self._close_kernel)
            g_num, g_labels, g_stats, _ = cv2.connectedComponentsWithStats(
                gold_closed, connectivity=8
            )
            gold_cleaned = np.zeros_like(gold_closed)
            gold_area = 0
            for i in range(1, g_num):
                a = int(g_stats[i, cv2.CC_STAT_AREA])
                if a >= 20:
                    gold_cleaned[g_labels == i] = 255
                    gold_area += a
            if gold_area >= self.GOLD_WALL_AUTO_MIN_PIXELS:
                use_gold = True
                return gold_cleaned

        if not use_gold:
            wall = cv2.inRange(hsv, self._wall_lo, self._wall_hi)
            # 挖掉 P1 / P2 標記圓形區域，避免角色本身成為假牆
            if p1_pos is not None:
                cv2.circle(wall, p1_pos, 9, 0, -1)
            if p2_pos is not None:
                cv2.circle(wall, p2_pos, 9, 0, -1)
            wall = cv2.morphologyEx(wall, cv2.MORPH_CLOSE, self._close_kernel)
            num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(
                wall, connectivity=8
            )
            cleaned = np.zeros_like(wall)
            min_area = self._wall_min_area
            for i in range(1, num_labels):
                if int(stats[i, cv2.CC_STAT_AREA]) >= min_area:
                    cleaned[labels == i] = 255
            return cleaned
        return np.zeros(hsv.shape[:2], dtype=np.uint8)

    def save_template_from_center(
        self, mm_bgr: np.ndarray, center: Point, *, is_p1: bool
    ) -> Path:
        """從小地圖畫面以 center 為中心裁切 13×12 原版 × 模板並存檔。"""
        mh, mw = mm_bgr.shape[:2]
        x1 = max(0, center[0] - 6)
        y1 = max(0, center[1] - 6)
        x2 = min(mw, center[0] + 7)
        y2 = min(mh, center[1] + 6)
        crop = mm_bgr[y1:y2, x1:x2]
        self._templates_path.mkdir(parents=True, exist_ok=True)
        path = self._templates_path / ("minimap_p1.png" if is_p1 else "minimap_p2.png")
        cv_imwrite(path, crop)
        self.reload_templates()
        return path
