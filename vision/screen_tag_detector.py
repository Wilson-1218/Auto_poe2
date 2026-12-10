"""
vision/screen_tag_detector.py
1080p 原版 POE2 主畫面 P1 / P2 頭頂標籤偵測器。

設計重點：
  1. 透過帶背景遮罩的 cv2.matchTemplate（TM_CCOEFF_NORMED + mask），
     僅比對 P1/P2 不透明字形與黑色陰影邊緣，對任何地表／光效背景具備高度不變性。
  2. 優先在上一幀偵測位置 ±ROI_RADIUS 內做局部搜尋（約 1~2ms），
     失追時才退回快速 BGR 預篩選之全可視區搜尋（排除底部 HUD 與右上小地圖）。
  3. 偵測到頭頂標籤中心後，向下偏移 foot_offset_y 換算為角色腳底中心座標。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from vision.follow_types import (
    DEFAULT_MINIMAP_REGION,
    PlayerDetection,
    Point,
    template_dir,
)

logger = logging.getLogger(__name__)


def build_tag_glyph_mask(crop_bgr: np.ndarray, *, is_p1: bool) -> np.ndarray:
    """從頭頂標籤小圖抽出前景文字 + 1px 黑色陰影輪廓遮罩（背景=0）。"""
    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    if is_p1:
        fg = cv2.inRange(hsv, (18, 55, 140), (40, 255, 255))
    else:
        fg = cv2.inRange(hsv, (80, 65, 140), (106, 255, 255))
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    ring = cv2.subtract(cv2.dilate(fg, k), fg)
    dark_ring = cv2.bitwise_and(ring, ((hsv[:, :, 2] < 80).astype(np.uint8) * 255))
    mask = cv2.bitwise_or(fg, dark_ring)
    if int(np.count_nonzero(mask)) < 20:
        # 退化保護：若色彩遮罩過少則改用亮度高/低對比
        mask = np.full(crop_bgr.shape[:2], 255, dtype=np.uint8)
    return mask


class ScreenTagDetector:
    """
    偵測 1080p 原版 POE2 本機雙人同屏中的主畫面 `P1`（暖黃）與 `P2`（青藍）頭頂標籤。
    """

    MATCH_THRESHOLD: float = 0.62
    ROI_RADIUS_PX: int = 180
    # 1080p 下頭頂標籤中心到角色腳底的垂直位移（px）
    DEFAULT_FOOT_OFFSET_Y: int = 55

    def __init__(
        self,
        *,
        templates_path: Optional[Path] = None,
        match_threshold: float = MATCH_THRESHOLD,
        roi_radius_px: int = ROI_RADIUS_PX,
        foot_offset_y: int = DEFAULT_FOOT_OFFSET_Y,
    ) -> None:
        self._templates_path = templates_path or template_dir()
        self.match_threshold = float(match_threshold)
        self.roi_radius_px = int(roi_radius_px)
        self.foot_offset_y = int(foot_offset_y)

        self._p1_tmpl: Optional[np.ndarray] = None
        self._p1_mask: Optional[np.ndarray] = None
        self._p2_tmpl: Optional[np.ndarray] = None
        self._p2_mask: Optional[np.ndarray] = None

        # 上一幀頭頂標籤中心（用於 ROI 快速追蹤）
        self._last_p1_tag: Optional[Point] = None
        self._last_p2_tag: Optional[Point] = None

        self._dilate_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 5))
        self.reload_templates()

    def reload_templates(self) -> None:
        """重新載入 P1/P2 主畫面字樣模板與前景遮罩。"""
        td = self._templates_path
        self._p1_tmpl = self._read_img(td / "screen_p1.png", cv2.IMREAD_COLOR)
        self._p1_mask = self._read_img(td / "screen_p1_mask.png", cv2.IMREAD_GRAYSCALE)
        self._p2_tmpl = self._read_img(td / "screen_p2.png", cv2.IMREAD_COLOR)
        self._p2_mask = self._read_img(td / "screen_p2_mask.png", cv2.IMREAD_GRAYSCALE)

        if self._p1_tmpl is not None and self._p1_mask is None:
            self._p1_mask = build_tag_glyph_mask(self._p1_tmpl, is_p1=True)
        if self._p2_tmpl is not None and self._p2_mask is None:
            self._p2_mask = build_tag_glyph_mask(self._p2_tmpl, is_p1=False)

    @staticmethod
    def _read_img(path: Path, flags: int) -> Optional[np.ndarray]:
        if not path.is_file():
            return None
        return cv2.imread(str(path), flags)

    @property
    def templates_ready(self) -> dict[str, bool]:
        return {
            "p1": self._p1_tmpl is not None,
            "p2": self._p2_tmpl is not None,
        }

    def reset(self) -> None:
        self._last_p1_tag = None
        self._last_p2_tag = None

    def detect(
        self,
        frame_bgr: np.ndarray,
        *,
        minimap_region: Optional[dict[str, int]] = None,
        force_full_scan: bool = False,
    ) -> tuple[Optional[PlayerDetection], Optional[PlayerDetection]]:
        """
        在完整遊戲畫面中偵測 P1 與 P2。

        Returns:
            (p1_detection, p2_detection)，各為 PlayerDetection 或 None。
        """
        if frame_bgr is None or frame_bgr.size == 0:
            return None, None

        mm_reg = minimap_region or DEFAULT_MINIMAP_REGION
        p1 = self._detect_one(
            frame_bgr,
            is_p1=True,
            tmpl=self._p1_tmpl,
            mask=self._p1_mask,
            last_tag=None if force_full_scan else self._last_p1_tag,
            minimap_region=mm_reg,
        )
        p2 = self._detect_one(
            frame_bgr,
            is_p1=False,
            tmpl=self._p2_tmpl,
            mask=self._p2_mask,
            last_tag=None if force_full_scan else self._last_p2_tag,
            minimap_region=mm_reg,
        )

        self._last_p1_tag = p1.tag_pos if p1 is not None else None
        self._last_p2_tag = p2.tag_pos if p2 is not None else None
        return p1, p2

    def _detect_one(
        self,
        frame_bgr: np.ndarray,
        *,
        is_p1: bool,
        tmpl: Optional[np.ndarray],
        mask: Optional[np.ndarray],
        last_tag: Optional[Point],
        minimap_region: dict[str, int],
    ) -> Optional[PlayerDetection]:
        h, w = frame_bgr.shape[:2]
        # 依解析度微調腳底偏移（1080p 為基準）
        foot_dy = int(round(self.foot_offset_y * (h / 1080.0)))

        # 1. ROI 局部追蹤（毫秒級）
        if tmpl is not None and last_tag is not None:
            r = self.roi_radius_px
            x1 = max(0, last_tag[0] - r)
            y1 = max(0, last_tag[1] - r)
            x2 = min(w, last_tag[0] + r)
            y2 = min(h, last_tag[1] + r)
            hit = self._search_region(
                frame_bgr, x1, y1, x2, y2, is_p1=is_p1, tmpl=tmpl, mask=mask
            )
            if hit is not None:
                tag_pos, conf, method = hit
                foot = (tag_pos[0], min(h - 1, tag_pos[1] + foot_dy))
                return PlayerDetection(
                    pos=foot, confidence=conf, method=method, tag_pos=tag_pos
                )

        # 2. 全可視畫面搜尋（排除底部血球技能列與邊框）
        vx1 = int(w * 0.03)
        vy1 = int(h * 0.03)
        vx2 = int(w * 0.97)
        vy2 = int(h * 0.78)
        hit = self._search_region(
            frame_bgr,
            vx1,
            vy1,
            vx2,
            vy2,
            is_p1=is_p1,
            tmpl=tmpl,
            mask=mask,
            exclude_rect=minimap_region,
        )
        if hit is None:
            return None
        tag_pos, conf, method = hit
        foot = (tag_pos[0], min(h - 1, tag_pos[1] + foot_dy))
        return PlayerDetection(
            pos=foot, confidence=conf, method=method, tag_pos=tag_pos
        )

    @staticmethod
    def _bgr_prefilter(roi_bgr: np.ndarray, *, is_p1: bool) -> np.ndarray:
        """
        純 BGR 向量化快速篩選候選字像素（避開百萬像素 cvtColor 開銷）。
          - P1 暖黃字（H≈29, S≈108, V≈207）：R/G 高且顯著高於 B
          - P2 青藍字（H≈91, S≈134, V≈205）：B/G 高且顯著高於 R
        """
        b = roi_bgr[:, :, 0].astype(np.int16)
        g = roi_bgr[:, :, 1].astype(np.int16)
        r = roi_bgr[:, :, 2].astype(np.int16)
        if is_p1:
            cond = (
                (r >= 135)
                & (g >= 135)
                & (b <= 155)
                & ((r - b) >= 35)
                & ((g - b) >= 35)
                & (np.abs(r - g) <= 45)
            )
        else:
            cond = (
                (b >= 135)
                & (g >= 140)
                & (r <= 140)
                & ((b - r) >= 40)
                & ((g - r) >= 40)
                & (np.abs(b - g) <= 45)
            )
        return (cond.astype(np.uint8)) * 255

    @staticmethod
    def _verify_patch_hue(
        patch_bgr: np.ndarray, mask: Optional[np.ndarray], *, is_p1: bool
    ) -> bool:
        """確認匹配區域前景字像素的真實色相，避免灰白文字被正規化誤判。"""
        hsv = cv2.cvtColor(patch_bgr, cv2.COLOR_BGR2HSV)
        if is_p1:
            fg = cv2.inRange(hsv, (16, 45, 130), (42, 255, 255))
        else:
            fg = cv2.inRange(hsv, (78, 55, 130), (108, 255, 255))
        if mask is not None and mask.shape == fg.shape:
            fg = cv2.bitwise_and(fg, mask)
        return int(np.count_nonzero(fg)) >= 25

    def _search_region(
        self,
        frame_bgr: np.ndarray,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        *,
        is_p1: bool,
        tmpl: Optional[np.ndarray],
        mask: Optional[np.ndarray],
        exclude_rect: Optional[dict[str, int]] = None,
    ) -> Optional[tuple[Point, float, str]]:
        roi = frame_bgr[y1:y2, x1:x2]
        if roi.size == 0:
            return None

        cmask = self._bgr_prefilter(roi, is_p1=is_p1)
        if exclude_rect is not None:
            ex1 = max(0, int(exclude_rect.get("left", 0)) - x1 - 4)
            ey1 = max(0, int(exclude_rect.get("top", 0)) - y1 - 4)
            ex2 = min(
                roi.shape[1],
                int(exclude_rect.get("left", 0)) + int(exclude_rect.get("width", 0)) - x1 + 4,
            )
            ey2 = min(
                roi.shape[0],
                int(exclude_rect.get("top", 0)) + int(exclude_rect.get("height", 0)) - y1 + 4,
            )
            if ex2 > ex1 and ey2 > ey1:
                cmask[ey1:ey2, ex1:ex2] = 0

        if not np.any(cmask):
            return None

        merged = cv2.dilate(cmask, self._dilate_kernel)
        cnts, _ = cv2.findContours(merged, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        rh, rw = roi.shape[:2]
        if tmpl is not None:
            th, tw = tmpl.shape[:2]
            best_score = -1.0
            best_pos: Optional[Point] = None
            for c in cnts:
                bx, by, bw, bh = cv2.boundingRect(c)
                if bw < 10 or bh < 8 or bw > 180 or bh > 120:
                    continue
                px1 = max(0, bx - 6)
                py1 = max(0, by - 6)
                px2 = min(rw, bx + bw + 6)
                py2 = min(rh, by + bh + 6)
                if px2 - px1 < tw or py2 - py1 < th:
                    continue
                sub = roi[py1:py2, px1:px2]
                res = cv2.matchTemplate(
                    sub, tmpl, cv2.TM_CCOEFF_NORMED, mask=mask
                )
                _, mv, _, ml = cv2.minMaxLoc(res)
                if not np.isfinite(mv) or mv < self.match_threshold:
                    continue
                if mv > best_score:
                    matched_patch = sub[ml[1] : ml[1] + th, ml[0] : ml[0] + tw]
                    if self._verify_patch_hue(matched_patch, mask, is_p1=is_p1):
                        best_score = float(mv)
                        best_pos = (
                            x1 + px1 + int(ml[0]) + tw // 2,
                            y1 + py1 + int(ml[1]) + th // 2,
                        )
            if best_pos is not None:
                return best_pos, min(1.0, best_score), "template"
            return None

        # 無模板備援：找最符合頭頂標籤尺寸比例（~22x16 px）的文字塊
        best_c: Optional[tuple[float, Point]] = None
        for c in cnts:
            bx, by, bw, bh = cv2.boundingRect(c)
            if not (14 <= bw <= 42 and 10 <= bh <= 28):
                continue
            px_cnt = int(np.count_nonzero(cmask[by : by + bh, bx : bx + bw]))
            if px_cnt < 35:
                continue
            aspect_err = abs((bw / max(bh, 1)) - 1.45)
            score = px_cnt / (1.0 + aspect_err * 2.0)
            if best_c is None or score > best_c[0]:
                best_c = (score, (x1 + bx + bw // 2, y1 + by + bh // 2))
        if best_c is not None:
            return best_c[1], 0.55, "color"
        return None

    def save_template_from_center(
        self, frame_bgr: np.ndarray, center: Point, *, is_p1: bool
    ) -> tuple[Path, Path]:
        """從真實畫面以 center 為中心裁切並存下 P1/P2 字樣模板與遮罩。"""
        half_w, half_h = 13, 10
        h, w = frame_bgr.shape[:2]
        x1 = max(0, center[0] - half_w)
        y1 = max(0, center[1] - half_h)
        x2 = min(w, center[0] + half_w)
        y2 = min(h, center[1] + half_h)
        crop = frame_bgr[y1:y2, x1:x2]
        mask = build_tag_glyph_mask(crop, is_p1=is_p1)

        self._templates_path.mkdir(parents=True, exist_ok=True)
        name = "screen_p1" if is_p1 else "screen_p2"
        p_img = self._templates_path / f"{name}.png"
        p_msk = self._templates_path / f"{name}_mask.png"
        cv2.imwrite(str(p_img), crop)
        cv2.imwrite(str(p_msk), mask)
        self.reload_templates()
        return p_img, p_msk
