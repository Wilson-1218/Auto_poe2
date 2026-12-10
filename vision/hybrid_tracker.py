"""
vision/hybrid_tracker.py
雙訊號融合與時間基準追蹤器（Auto-Follow v2 核心視覺管線）。

結合：
  - ScreenTagDetector（主畫面 P1 / P2 頭頂標籤，高精度、抗地圖雜訊）
  - VanillaMinimapDetector（原版小地圖 × 與藍白牆線，提供 A* 牆壁與主畫面遮擋備援）
  - TimePositionTracker（以秒數為單位的 EMA 平滑、跳變濾波與短暫記憶，不隨 FPS 漂移）
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from core.display_utils import (
    adapt_minimap_region_for_frame,
    normalize_frame_to_1080p_height,
)
from vision.follow_types import (
    CalibrationResult,
    DEFAULT_MINIMAP_REGION,
    FollowObservation,
    PlayerDetection,
    Point,
)
from vision.screen_tag_detector import ScreenTagDetector
from vision.vanilla_minimap_detector import VanillaMinimapDetector


class TimePositionTracker:
    """
    時間一致的位置追蹤器（dt-aware）：
      - EMA 平滑：alpha = 1 - exp(-dt / tau_sec)
      - 單幀大跳變過濾：位移超過 max_jump_px 須連續確認 confirm_sec 才承認
      - 短暫遮擋記憶：最多保留 max_memory_sec 秒（不綁定幀數）
    """

    def __init__(
        self,
        *,
        tau_sec: float = 0.06,
        max_jump_px: float = 280.0,
        confirm_sec: float = 0.25,
        max_memory_sec: float = 0.35,
    ) -> None:
        self.tau_sec = max(0.0, float(tau_sec))
        self.max_jump_px = float(max_jump_px)
        self.confirm_sec = max(0.0, float(confirm_sec))
        self.max_memory_sec = max(0.0, float(max_memory_sec))

        self._pos: Optional[tuple[float, float]] = None
        self._last_seen_at: Optional[float] = None
        self._last_update_at: Optional[float] = None
        self._cand_pos: Optional[Point] = None
        self._cand_since: Optional[float] = None
        self._rejected_jump: bool = False

    @property
    def rejected_jump(self) -> bool:
        return self._rejected_jump

    def reset(self) -> None:
        self._pos = None
        self._last_seen_at = None
        self._last_update_at = None
        self._cand_pos = None
        self._cand_since = None
        self._rejected_jump = False

    def update(
        self, det: Optional[PlayerDetection], now: float
    ) -> Optional[PlayerDetection]:
        self._rejected_jump = False
        dt = (
            max(1e-3, min(0.5, now - self._last_update_at))
            if self._last_update_at is not None
            else 0.05
        )
        self._last_update_at = now

        if det is None:
            self._cand_pos = None
            self._cand_since = None
            if (
                self._pos is not None
                and self._last_seen_at is not None
                and (now - self._last_seen_at) <= self.max_memory_sec
            ):
                return PlayerDetection(
                    pos=(int(round(self._pos[0])), int(round(self._pos[1]))),
                    confidence=0.35,
                    method="memory",
                )
            self._pos = None
            return None

        raw = det.pos
        if self._pos is None:
            self._pos = (float(raw[0]), float(raw[1]))
            self._last_seen_at = now
            self._cand_pos = None
            self._cand_since = None
            return det

        dist = math.hypot(raw[0] - self._pos[0], raw[1] - self._pos[1])
        if dist > self.max_jump_px:
            if (
                self._cand_pos is not None
                and math.hypot(raw[0] - self._cand_pos[0], raw[1] - self._cand_pos[1])
                <= self.max_jump_px * 0.6
            ):
                if (
                    self._cand_since is not None
                    and (now - self._cand_since) >= self.confirm_sec
                ):
                    # 連續確認為真實傳送／閃現大位移
                    self._pos = (float(raw[0]), float(raw[1]))
                    self._last_seen_at = now
                    self._cand_pos = None
                    self._cand_since = None
                    return det
            else:
                self._cand_pos = raw
                self._cand_since = now

            self._rejected_jump = True
            return PlayerDetection(
                pos=(int(round(self._pos[0])), int(round(self._pos[1]))),
                confidence=det.confidence * 0.5,
                method="memory",
                tag_pos=det.tag_pos,
            )

        self._cand_pos = None
        self._cand_since = None
        self._last_seen_at = now

        if self.tau_sec <= 1e-4:
            alpha = 1.0
        else:
            alpha = 1.0 - math.exp(-dt / self.tau_sec)
        nx = self._pos[0] + alpha * (raw[0] - self._pos[0])
        ny = self._pos[1] + alpha * (raw[1] - self._pos[1])
        self._pos = (nx, ny)
        return PlayerDetection(
            pos=(int(round(nx)), int(round(ny))),
            confidence=det.confidence,
            method=det.method,
            tag_pos=det.tag_pos,
        )


class HybridFollowVision:
    """
    Auto-Follow v2 雙訊號混合視覺引擎：
      主畫面 P1/P2 頭頂標籤 + 原版小地圖 × 與牆壁。
    """

    def __init__(
        self,
        *,
        minimap_region: Optional[dict[str, int]] = None,
        templates_path: Optional[Path] = None,
        path_wall_downsample: int = 3,
        minimap_palette: str = "vanilla",
    ) -> None:
        self.minimap_region: dict[str, int] = dict(
            minimap_region or DEFAULT_MINIMAP_REGION
        )
        self.screen_detector = ScreenTagDetector(templates_path=templates_path)
        self.minimap_detector = VanillaMinimapDetector(
            minimap_region=self.minimap_region,
            templates_path=templates_path,
            path_wall_downsample=path_wall_downsample,
            palette=minimap_palette,
        )

        # 主畫面追蹤器（1080p 像素尺度）
        self._p1_scr_trk = TimePositionTracker(
            tau_sec=0.04, max_jump_px=340.0, confirm_sec=0.22, max_memory_sec=0.28
        )
        self._p2_scr_trk = TimePositionTracker(
            tau_sec=0.04, max_jump_px=340.0, confirm_sec=0.22, max_memory_sec=0.28
        )
        # 小地圖追蹤器（小地圖像素尺度，約為主畫面 1/8.5）
        self._p1_mm_trk = TimePositionTracker(
            tau_sec=0.05, max_jump_px=45.0, confirm_sec=0.25, max_memory_sec=0.35
        )
        self._p2_mm_trk = TimePositionTracker(
            tau_sec=0.05, max_jump_px=45.0, confirm_sec=0.25, max_memory_sec=0.35
        )

    def reload_templates(self) -> None:
        self.screen_detector.reload_templates()
        self.minimap_detector.reload_templates()

    def set_minimap_region(self, region: dict[str, int]) -> None:
        self.minimap_region = dict(region)
        self.minimap_detector.minimap_region = dict(region)

    def set_minimap_palette(self, palette_key: str) -> None:
        self.minimap_detector.set_palette(palette_key)

    def reset(self) -> None:
        self.screen_detector.reset()
        self._p1_scr_trk.reset()
        self._p2_scr_trk.reset()
        self._p1_mm_trk.reset()
        self._p2_mm_trk.reset()

    def analyze(
        self,
        frame_bgr: np.ndarray,
        *,
        now: Optional[float] = None,
        path_wall_downsample: Optional[int] = None,
    ) -> FollowObservation:
        """對單張任意解析度 BGR 幀執行高度正規化、雙訊號偵測、交叉驗證與時間平滑。"""
        ts = time.perf_counter() if now is None else float(now)
        work_bgr, _ = normalize_frame_to_1080p_height(frame_bgr)
        fh, fw = work_bgr.shape[:2]
        eff_mm_reg = adapt_minimap_region_for_frame(self.minimap_region, fw, fh)

        # 1. 主畫面 P1 / P2 頭頂標籤偵測
        raw_p1_scr, raw_p2_scr = self.screen_detector.detect(
            work_bgr, minimap_region=eff_mm_reg
        )
        p1_scr = self._p1_scr_trk.update(raw_p1_scr, ts)
        p2_scr = self._p2_scr_trk.update(raw_p2_scr, ts)

        # 計算主畫面 (P1 -> P2) 方向向量，作為小地圖同屏配對先驗
        screen_hint_vec: Optional[tuple[float, float]] = None
        if p1_scr is not None and p2_scr is not None:
            vx = float(p2_scr.pos[0] - p1_scr.pos[0])
            vy = float(p2_scr.pos[1] - p1_scr.pos[1])
            vn = math.hypot(vx, vy)
            if vn > 15.0:
                screen_hint_vec = (vx / vn, vy / vn)

        # 2. 原版小地圖雙人 × 與牆壁提取
        mm_bgr = self.minimap_detector.crop_minimap(work_bgr, region=eff_mm_reg)
        raw_p1_mm, raw_p2_mm, wall_mask, wall_step = (
            self.minimap_detector.analyze_minimap(
                mm_bgr,
                screen_hint_vec=screen_hint_vec,
                downsample_step=path_wall_downsample,
            )
        )
        p1_mm = self._p1_mm_trk.update(raw_p1_mm, ts)
        p2_mm = self._p2_mm_trk.update(raw_p2_mm, ts)

        # 3. 雙訊號交叉驗證：若兩邊都有即時訊號但方向嚴重相反，捨棄低信心端
        has_scr_live = (
            p1_scr is not None
            and p2_scr is not None
            and p1_scr.method != "memory"
            and p2_scr.method != "memory"
        )
        has_mm_live = (
            p1_mm is not None
            and p2_mm is not None
            and p1_mm.method != "memory"
            and p2_mm.method != "memory"
        )
        if has_scr_live and has_mm_live and screen_hint_vec is not None:
            assert p1_mm is not None and p2_mm is not None
            assert p1_scr is not None and p2_scr is not None
            mvx = float(p2_mm.pos[0] - p1_mm.pos[0])
            mvy = float(p2_mm.pos[1] - p1_mm.pos[1])
            mvn = math.hypot(mvx, mvy)
            if mvn > 4.0:
                cos_sim = (
                    mvx * screen_hint_vec[0] + mvy * screen_hint_vec[1]
                ) / mvn
                if cos_sim < 0.2:
                    # 主畫面 P1/P2 字形獨一無二，預設信任高信心端（字形優先）
                    scr_conf = p1_scr.confidence + p2_scr.confidence
                    mm_conf = p1_mm.confidence + p2_mm.confidence
                    if scr_conf >= mm_conf - 0.15:
                        p1_mm = None
                        p2_mm = None
                        has_mm_live = False

        has_scr = p1_scr is not None and p2_scr is not None
        has_mm = p1_mm is not None and p2_mm is not None
        if has_scr and has_mm:
            source = "hybrid"
        elif has_scr:
            source = "screen_only"
        elif has_mm:
            source = "minimap_only"
        else:
            source = "lost"

        return FollowObservation(
            p1_screen=p1_scr,
            p2_screen=p2_scr,
            p1_minimap=p1_mm,
            p2_minimap=p2_mm,
            wall_mask=wall_mask,
            wall_path_pixel_step=wall_step,
            minimap_region=dict(eff_mm_reg),
            screen_size=(fw, fh),
            source=source,
            p1_jump_rejected=self._p1_scr_trk.rejected_jump or self._p1_mm_trk.rejected_jump,
            p2_jump_rejected=self._p2_scr_trk.rejected_jump or self._p2_mm_trk.rejected_jump,
            timestamp=ts,
        )

    def calibrate_from_frame(
        self, frame_bgr: np.ndarray, *, save_templates: bool = False
    ) -> CalibrationResult:
        """
        對單張真實遊戲畫面（自動高度正規化至 1080px）執行一鍵偵測與預覽繪製；save_templates=True 時存下新模板。
        """
        work_bgr, _ = normalize_frame_to_1080p_height(frame_bgr)
        fh, fw = work_bgr.shape[:2]
        eff_mm_reg = adapt_minimap_region_for_frame(self.minimap_region, fw, fh)

        p1_scr, p2_scr = self.screen_detector.detect(
            work_bgr, minimap_region=eff_mm_reg, force_full_scan=True
        )
        hint_vec: Optional[tuple[float, float]] = None
        if p1_scr is not None and p2_scr is not None:
            vx = float(p2_scr.pos[0] - p1_scr.pos[0])
            vy = float(p2_scr.pos[1] - p1_scr.pos[1])
            vn = math.hypot(vx, vy)
            if vn > 15.0:
                hint_vec = (vx / vn, vy / vn)

        mm_bgr = self.minimap_detector.crop_minimap(work_bgr, region=eff_mm_reg)
        p1_mm, p2_mm, wall_full, _ = self.minimap_detector.analyze_minimap(
            mm_bgr, screen_hint_vec=hint_vec, downsample_step=1
        )

        saved: list[str] = []
        if save_templates:
            if p1_scr is not None and p1_scr.tag_pos is not None:
                p_img, _ = self.screen_detector.save_template_from_center(
                    work_bgr, p1_scr.tag_pos, is_p1=True
                )
                saved.append(p_img.name)
            if p2_scr is not None and p2_scr.tag_pos is not None:
                p_img, _ = self.screen_detector.save_template_from_center(
                    work_bgr, p2_scr.tag_pos, is_p1=False
                )
                saved.append(p_img.name)
            if p1_mm is not None:
                p_m = self.minimap_detector.save_template_from_center(
                    mm_bgr, p1_mm.pos, is_p1=True
                )
                saved.append(p_m.name)
            if p2_mm is not None:
                p_m = self.minimap_detector.save_template_from_center(
                    mm_bgr, p2_mm.pos, is_p1=False
                )
                saved.append(p_m.name)

        # 繪製主畫面縮圖預覽 + 小地圖牆線預覽
        vis_scr = work_bgr.copy()
        if p1_scr is not None:
            pt = p1_scr.tag_pos or p1_scr.pos
            cv2.rectangle(
                vis_scr, (pt[0] - 22, pt[1] - 16), (pt[0] + 22, pt[1] + 16), (0, 220, 255), 2
            )
            cv2.circle(vis_scr, p1_scr.pos, 8, (0, 165, 255), 2)
            cv2.putText(
                vis_scr,
                f"P1 ({p1_scr.confidence:.2f})",
                (pt[0] - 24, max(20, pt[1] - 22)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.65,
                (0, 220, 255),
                2,
                cv2.LINE_AA,
            )
        if p2_scr is not None:
            pt = p2_scr.tag_pos or p2_scr.pos
            cv2.rectangle(
                vis_scr, (pt[0] - 22, pt[1] - 16), (pt[0] + 22, pt[1] + 16), (255, 230, 0), 2
            )
            cv2.circle(vis_scr, p2_scr.pos, 8, (255, 220, 0), 2)
            cv2.putText(
                vis_scr,
                f"P2 ({p2_scr.confidence:.2f})",
                (pt[0] - 24, max(20, pt[1] - 22)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.65,
                (255, 230, 0),
                2,
                cv2.LINE_AA,
            )

        vis_mm = mm_bgr.copy()
        if wall_full is not None and wall_full.shape[:2] == vis_mm.shape[:2]:
            vis_mm[wall_full > 0] = (0, 220, 255)
        if p1_mm is not None:
            cv2.circle(vis_mm, p1_mm.pos, 8, (0, 110, 255), 2)
        if p2_mm is not None:
            cv2.circle(vis_mm, p2_mm.pos, 8, (255, 220, 0), 2)

        return CalibrationResult(
            p1_screen_tag=p1_scr.tag_pos if p1_scr else None,
            p2_screen_tag=p2_scr.tag_pos if p2_scr else None,
            p1_screen_conf=p1_scr.confidence if p1_scr else 0.0,
            p2_screen_conf=p2_scr.confidence if p2_scr else 0.0,
            p1_minimap=p1_mm.pos if p1_mm else None,
            p2_minimap=p2_mm.pos if p2_mm else None,
            p1_minimap_conf=p1_mm.confidence if p1_mm else 0.0,
            p2_minimap_conf=p2_mm.confidence if p2_mm else 0.0,
            wall_pixels=int(np.count_nonzero(wall_full)) if wall_full is not None else 0,
            preview_screen_bgr=vis_scr,
            preview_minimap_bgr=vis_mm,
            saved_files=saved,
        )
