"""
vision/follow_types.py
Auto-Follow v2 共用資料結構與 1080p 原版 POE2 常數。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

import cv2
import numpy as np

from core.paths import app_base_dir

Point = Tuple[int, int]


def cv_imread(path: str | Path, flags: int = cv2.IMREAD_COLOR) -> Optional[np.ndarray]:
    """
    支援 Unicode / 中文路徑的 OpenCV 讀圖封裝。
    Windows 上 cv2.imread() 遇到非 ASCII 路徑會靜默回傳 None，改以 np.fromfile + imdecode 避開。
    """
    p = Path(path)
    if not p.is_file():
        return None
    try:
        buf = np.fromfile(str(p), dtype=np.uint8)
        if buf.size == 0:
            return None
        return cv2.imdecode(buf, flags)
    except OSError:
        return None


def cv_imwrite(path: str | Path, img: np.ndarray) -> bool:
    """
    支援 Unicode / 中文路徑的 OpenCV 存圖封裝（取代不支援中文路徑的 cv2.imwrite）。
    """
    p = Path(path)
    ext = p.suffix or ".png"
    try:
        ok, encoded = cv2.imencode(ext, img)
        if not ok:
            return False
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(encoded.tobytes())
        return True
    except OSError:
        return False

# 1080p（1920x1080）預設主畫面與原版右上角小地圖擷取區域
DEFAULT_SCREEN_REGION: dict[str, int] = {
    "left": 0,
    "top": 0,
    "width": 1920,
    "height": 1080,
}

DEFAULT_MINIMAP_REGION: dict[str, int] = {
    "left": 1548,
    "top": 5,
    "width": 362,
    "height": 275,
}

# 1080p 原版實測換算比例：1 小地圖像素 ≈ 8.5 主畫面像素
MINIMAP_TO_SCREEN_SCALE: float = 8.5


def template_dir() -> Path:
    """回傳模板目錄（支援開發模式與 PyInstaller onedir 凍結模式）。"""
    bundled = app_base_dir() / "vision" / "templates"
    if bundled.is_dir():
        return bundled
    return Path(__file__).resolve().parent / "templates"


def regions_equal(a: dict | None, b: dict | None) -> bool:
    """比較兩個擷取區域 dict 是否完全一致。"""
    if a is None or b is None:
        return a is b
    keys = ("left", "top", "width", "height")
    return all(int(a.get(k, 0)) == int(b.get(k, 0)) for k in keys)


@dataclass(frozen=True)
class PlayerDetection:
    """單一來源對單一角色（P1 或 P2）的偵測結果。"""

    pos: Point                 # 座標（主畫面為角色腳底，小地圖為 X 中心）
    confidence: float          # 0.0 ~ 1.0
    method: str = "template"   # "template" | "color" | "memory" | "none"
    tag_pos: Optional[Point] = None  # 主畫面專用：頭頂 P1/P2 標籤中心


@dataclass
class FollowObservation:
    """
    單一幀雙訊號混合視覺分析結果（同時包含 P1 與 P2，供兩跟隨槽共用）。

    source:
      - "hybrid"       : 主畫面與小地圖皆有有效雙人定位
      - "screen_only"  : 僅主畫面定位有效（小地圖被遮擋或失追）
      - "minimap_only" : 僅小地圖定位有效（主畫面特效遮擋頭頂標籤）
      - "lost"         : 雙源皆無法湊齊雙人位置
    """

    p1_screen: Optional[PlayerDetection] = None
    p2_screen: Optional[PlayerDetection] = None
    p1_minimap: Optional[PlayerDetection] = None
    p2_minimap: Optional[PlayerDetection] = None
    wall_mask: Optional[np.ndarray] = None
    wall_path_pixel_step: int = 1
    minimap_region: Optional[dict[str, int]] = None
    screen_size: Tuple[int, int] = (1920, 1080)
    source: str = "lost"
    p1_jump_rejected: bool = False
    p2_jump_rejected: bool = False
    timestamp: float = 0.0

    def get_role_positions(
        self, role: str
    ) -> tuple[
        Optional[PlayerDetection],
        Optional[PlayerDetection],
        Optional[PlayerDetection],
        Optional[PlayerDetection],
        bool,
    ]:
        """
        依跟隨角色取出 (self_screen, target_screen, self_mm, target_mm, self_jump_rejected)。

        role:
          - "p2_follows_p1": 自身=P2, 目標=P1
          - "p1_follows_p2": 自身=P1, 目標=P2
        """
        if role == "p1_follows_p2":
            return (
                self.p1_screen,
                self.p2_screen,
                self.p1_minimap,
                self.p2_minimap,
                self.p1_jump_rejected,
            )
        return (
            self.p2_screen,
            self.p1_screen,
            self.p2_minimap,
            self.p1_minimap,
            self.p2_jump_rejected,
        )


@dataclass
class CalibrationResult:
    """一鍵校準分析結果（供校準視窗即時預覽與存檔）。"""

    p1_screen_tag: Optional[Point] = None
    p2_screen_tag: Optional[Point] = None
    p1_screen_conf: float = 0.0
    p2_screen_conf: float = 0.0
    p1_minimap: Optional[Point] = None
    p2_minimap: Optional[Point] = None
    p1_minimap_conf: float = 0.0
    p2_minimap_conf: float = 0.0
    wall_pixels: int = 0
    preview_screen_bgr: Optional[np.ndarray] = None
    preview_minimap_bgr: Optional[np.ndarray] = None
    saved_files: list[str] | None = None
