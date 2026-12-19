"""
vision/minimap_palettes.py
小地圖配色設定檔（MinimapPalette）與擴充載入器。

設計目的：
  - 內建「原版 POE2（vanilla）」與「高對比補丁範本（high_contrast_patch）」配色。
  - 未來若安裝視覺補丁導致小地圖牆線或 P1/P2 標記顏色改變，
    只需在 config/minimap_palettes/ 放入一個 JSON 檔即可無縫切換，無須修改程式碼。

自訂 JSON 格式範例（config/minimap_palettes/my_patch.json）：
{
  "label": "我的黃牆補丁",
  "p1_hsv_lower": [50, 160, 180],
  "p1_hsv_upper": [75, 255, 255],
  "p2_hsv_lower": [140, 200, 180],
  "p2_hsv_upper": [165, 255, 255],
  "wall_hsv_lower": [20, 160, 160],
  "wall_hsv_upper": [40, 255, 255],
  "p1_hue_range": [48, 78],
  "p2_hue_range": [138, 168],
  "wall_min_area": 30
}
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from core.paths import app_base_dir

logger = logging.getLogger(__name__)

DEFAULT_PALETTE_KEY = "vanilla"


@dataclass(frozen=True)
class MinimapPalette:
    """描述一套小地圖（P1、P2、牆壁）的 HSV 色彩辨識參數。"""

    key: str
    label: str
    p1_hsv_lower: tuple[int, int, int]
    p1_hsv_upper: tuple[int, int, int]
    p2_hsv_lower: tuple[int, int, int]
    p2_hsv_upper: tuple[int, int, int]
    wall_hsv_lower: tuple[int, int, int]
    wall_hsv_upper: tuple[int, int, int]
    p1_hue_range: tuple[float, float]
    p2_hue_range: tuple[float, float]
    wall_min_area: int = 35
    is_builtin: bool = True

    def as_arrays(
        self,
    ) -> tuple[
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
    ]:
        return (
            np.array(self.p1_hsv_lower, dtype=np.uint8),
            np.array(self.p1_hsv_upper, dtype=np.uint8),
            np.array(self.p2_hsv_lower, dtype=np.uint8),
            np.array(self.p2_hsv_upper, dtype=np.uint8),
            np.array(self.wall_hsv_lower, dtype=np.uint8),
            np.array(self.wall_hsv_upper, dtype=np.uint8),
        )


BUILTIN_PALETTES: dict[str, MinimapPalette] = {
    "vanilla": MinimapPalette(
        key="vanilla",
        label="原版 POE2（自動兼容黃牆補丁）",
        p1_hsv_lower=(5, 135, 115),
        p1_hsv_upper=(20, 255, 255),
        p2_hsv_lower=(90, 135, 115),
        p2_hsv_upper=(118, 255, 255),
        wall_hsv_lower=(90, 28, 95),
        wall_hsv_upper=(138, 220, 255),
        p1_hue_range=(4.0, 20.5),
        p2_hue_range=(90.0, 118.0),
        wall_min_area=35,
        is_builtin=True,
    ),
    "gold_wall_patch": MinimapPalette(
        key="gold_wall_patch",
        label="黃牆補丁（橘P1／青P2／金黃牆）",
        p1_hsv_lower=(5, 135, 115),
        p1_hsv_upper=(21, 255, 255),
        p2_hsv_lower=(90, 135, 115),
        p2_hsv_upper=(118, 255, 255),
        wall_hsv_lower=(23, 105, 100),
        wall_hsv_upper=(35, 255, 255),
        p1_hue_range=(4.0, 21.5),
        p2_hue_range=(90.0, 118.0),
        wall_min_area=20,
        is_builtin=True,
    ),
    "high_contrast_patch": MinimapPalette(
        key="high_contrast_patch",
        label="高對比補丁（綠P1／洋紅P2／黃牆）",
        p1_hsv_lower=(48, 160, 160),
        p1_hsv_upper=(78, 255, 255),
        p2_hsv_lower=(138, 190, 170),
        p2_hsv_upper=(166, 255, 255),
        wall_hsv_lower=(20, 150, 150),
        wall_hsv_upper=(40, 255, 255),
        p1_hue_range=(46.0, 80.0),
        p2_hue_range=(136.0, 168.0),
        wall_min_area=25,
        is_builtin=True,
    ),
}


def user_palettes_dir() -> Path:
    """使用者自訂小地圖配色 JSON 目錄。"""
    return app_base_dir() / "config" / "minimap_palettes"


def _parse_triplet(raw: object, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        vals = [int(v) for v in raw]
        return (
            max(0, min(179, vals[0])),
            max(0, min(255, vals[1])),
            max(0, min(255, vals[2])),
        )
    return fallback


def _parse_hue_range(
    raw: object, lower: tuple[int, int, int], upper: tuple[int, int, int]
) -> tuple[float, float]:
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        return (float(raw[0]), float(raw[1]))
    return (float(lower[0]), float(upper[0]))


def load_palette_file(path: Path) -> MinimapPalette | None:
    """從單一 JSON 檔載入自訂 MinimapPalette；格式錯誤時回傳 None 並記 log。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        base = BUILTIN_PALETTES[DEFAULT_PALETTE_KEY]
        p1_lo = _parse_triplet(data.get("p1_hsv_lower"), base.p1_hsv_lower)
        p1_hi = _parse_triplet(data.get("p1_hsv_upper"), base.p1_hsv_upper)
        p2_lo = _parse_triplet(data.get("p2_hsv_lower"), base.p2_hsv_lower)
        p2_hi = _parse_triplet(data.get("p2_hsv_upper"), base.p2_hsv_upper)
        w_lo = _parse_triplet(data.get("wall_hsv_lower"), base.wall_hsv_lower)
        w_hi = _parse_triplet(data.get("wall_hsv_upper"), base.wall_hsv_upper)
        key = path.stem.strip()
        label = str(data.get("label") or f"自訂：{key}")
        return MinimapPalette(
            key=key,
            label=label,
            p1_hsv_lower=p1_lo,
            p1_hsv_upper=p1_hi,
            p2_hsv_lower=p2_lo,
            p2_hsv_upper=p2_hi,
            wall_hsv_lower=w_lo,
            wall_hsv_upper=w_hi,
            p1_hue_range=_parse_hue_range(data.get("p1_hue_range"), p1_lo, p1_hi),
            p2_hue_range=_parse_hue_range(data.get("p2_hue_range"), p2_lo, p2_hi),
            wall_min_area=max(5, int(data.get("wall_min_area", base.wall_min_area))),
            is_builtin=False,
        )
    except Exception as exc:
        logger.warning("載入自訂小地圖配色 %s 失敗：%s", path, exc)
        return None


def list_minimap_palettes(
    custom_dir: Path | None = None,
) -> dict[str, MinimapPalette]:
    """回傳所有可用配色（內建 + config/minimap_palettes/*.json）。"""
    out: dict[str, MinimapPalette] = dict(BUILTIN_PALETTES)
    folder = custom_dir if custom_dir is not None else user_palettes_dir()
    if folder.is_dir():
        for path in sorted(folder.glob("*.json")):
            pal = load_palette_file(path)
            if pal is not None:
                out[pal.key] = pal
    return out


def get_minimap_palette(
    key: str | None, *, custom_dir: Path | None = None
) -> MinimapPalette:
    """依 key 取得 MinimapPalette；找不到時安全退回 vanilla。"""
    palettes = list_minimap_palettes(custom_dir=custom_dir)
    if key and key in palettes:
        return palettes[key]
    return palettes[DEFAULT_PALETTE_KEY]
