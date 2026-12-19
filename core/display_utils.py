"""
core/display_utils.py
跨解析度、多螢幕與視窗定位輔助工具（支援 720p / 1080p / 1440p / 4K / 21:9 超寬螢幕）。

核心設計：
  - 自動偵測 POE2 遊戲視窗實際客戶區（支援無邊框全螢幕、副螢幕、視窗化與負座標多螢幕）
  - 依 POE2 HUD 高度比例縮放規律（scale_y = H / 1080.0）將任意解析度畫面正規化至高度 1080px，
    使內建 1080p 原版字形與小地圖模板免重校即可直接於 720p/1440p/4K/21:9 上穩定運作
  - 支援右緣對齊（右上小地圖、右下 P2 血球）與左緣對齊（左下 P1 血球），完美相容 21:9 超寬螢幕
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from typing import Optional

import cv2
import mss
import numpy as np

from vision.follow_types import (
    DEFAULT_MINIMAP_REGION,
    DEFAULT_SCREEN_REGION,
    regions_equal,
)

logger = logging.getLogger(__name__)

# 1080p 基準尺寸與右上角小地圖右緣距離
REF_SCREEN_W = 1920
REF_SCREEN_H = 1080
_REF_MINIMAP_RIGHT_OFFSET = REF_SCREEN_W - DEFAULT_MINIMAP_REGION["left"]  # 372
_REF_MINIMAP_TOP = DEFAULT_MINIMAP_REGION["top"]                           # 5
_REF_MINIMAP_W = DEFAULT_MINIMAP_REGION["width"]                           # 362
_REF_MINIMAP_H = DEFAULT_MINIMAP_REGION["height"]                          # 275
_REF_GLOBE_BOX = 260


@dataclass(frozen=True)
class MonitorInfo:
    """實體顯示器幾何資訊（物理像素座標）。"""

    index: int          # mss 1-based 索引（1 = 主螢幕，2 = 副螢幕…）
    left: int
    top: int
    width: int
    height: int
    is_primary: bool

    @property
    def target_key(self) -> str:
        return f"monitor:{self.index}"

    @property
    def label(self) -> str:
        tag = "主螢幕" if self.is_primary else f"螢幕 {self.index}"
        return f"{tag}（{self.width}×{self.height} @ {self.left},{self.top}）"

    def as_rect(self) -> dict[str, int]:
        return {
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
        }


def list_monitors() -> list[MonitorInfo]:
    """列舉目前系統所有實體顯示器（1-based，對應 mss.monitors[1:]）。"""
    out: list[MonitorInfo] = []
    try:
        with mss.mss() as sct:
            # sct.monitors[0] 為整個虛擬桌面；1..N 為各實體顯示器
            for idx, m in enumerate(sct.monitors[1:], start=1):
                left = int(m.get("left", 0))
                top = int(m.get("top", 0))
                width = int(m.get("width", REF_SCREEN_W))
                height = int(m.get("height", REF_SCREEN_H))
                is_primary = (left == 0 and top == 0) or idx == 1
                out.append(
                    MonitorInfo(
                        index=idx,
                        left=left,
                        top=top,
                        width=width,
                        height=height,
                        is_primary=is_primary,
                    )
                )
    except Exception as exc:
        logger.debug("列舉顯示器失敗，退回預設 1080p：%s", exc)
    return out


def find_game_window_rect(keyword: str = "Path of Exile") -> Optional[dict[str, int]]:
    """
    在 Windows 上尋找標題符合關鍵字的可見遊戲視窗，回傳其客戶區物理像素矩形。
    若視窗已最小化或找不到，回傳 None。
    """
    if sys.platform != "win32":
        return None
    tokens = [t.strip().lower() for t in (keyword or "").split(",") if t.strip()]
    if not tokens:
        return None

    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [
            wintypes.HWND,
            wintypes.LPWSTR,
            ctypes.c_int,
        ]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetClientRect.restype = wintypes.BOOL
        user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user32.ClientToScreen.restype = wintypes.BOOL
        found: list[tuple[int, dict[str, int]]] = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
        )
        user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL

        def _cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title_l = buf.value.lower()
            if not any(tok in title_l for tok in tokens):
                return True

            crect = wintypes.RECT()
            if not user32.GetClientRect(hwnd, ctypes.byref(crect)):
                return True
            w = int(crect.right - crect.left)
            h = int(crect.bottom - crect.top)
            if w < 640 or h < 360:
                return True

            pt = wintypes.POINT(0, 0)
            if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
                return True
            found.append(
                (
                    w * h,
                    {
                        "left": int(pt.x),
                        "top": int(pt.y),
                        "width": w,
                        "height": h,
                    },
                )
            )
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        if not found:
            return None
        # 若有多个視窗匹配（例如瀏覽器分頁含 Path of Exile），優先取面積最大者（遊戲主視窗）
        found.sort(key=lambda item: item[0], reverse=True)
        return found[0][1]
    except Exception as exc:
        logger.debug("偵測遊戲視窗矩形失敗：%s", exc)
        return None


def resolve_capture_rect(
    target: str = "auto",
    *,
    game_keyword: str = "Path of Exile",
    monitors: Optional[list[MonitorInfo]] = None,
) -> dict[str, int]:
    """
    依使用者設定解析實際 mss 擷取矩形：
      - "auto"        : 優先追蹤 POE2 遊戲視窗客戶區（支援副螢幕與視窗化），找不到則用主螢幕
      - "monitor:<N>" : 鎖定指定實體螢幕（1-based）
    """
    tgt = (target or "auto").strip().lower()
    mons = monitors if monitors is not None else list_monitors()
    if tgt == "auto":
        win_rect = find_game_window_rect(game_keyword)
        if win_rect is not None:
            # 夾限在實際實體螢幕邊界內：避免視窗最大化時 Windows 回報 1936×1119 等超界矩形導致 mss 截出全黑幀
            if mons:
                wx1 = win_rect["left"]
                wy1 = win_rect["top"]
                wx2 = wx1 + win_rect["width"]
                wy2 = wy1 + win_rect["height"]
                best_inter: Optional[tuple[int, dict[str, int]]] = None
                for m in mons:
                    ix1 = max(wx1, m.left)
                    iy1 = max(wy1, m.top)
                    ix2 = min(wx2, m.left + m.width)
                    iy2 = min(wy2, m.top + m.height)
                    iw, ih = ix2 - ix1, iy2 - iy1
                    if iw >= 640 and ih >= 360:
                        area = iw * ih
                        if best_inter is None or area > best_inter[0]:
                            best_inter = (
                                area,
                                {"left": ix1, "top": iy1, "width": iw, "height": ih},
                            )
                if best_inter is not None:
                    return best_inter[1]
            return win_rect

    if tgt.startswith("monitor:"):
        try:
            idx = int(tgt.split(":", 1)[1])
            for m in mons:
                if m.index == idx:
                    return m.as_rect()
        except ValueError:
            pass

    if mons:
        for m in mons:
            if m.is_primary:
                return m.as_rect()
        return mons[0].as_rect()

    return dict(DEFAULT_SCREEN_REGION)


def normalize_frame_to_1080p_height(
    frame_bgr: np.ndarray,
) -> tuple[np.ndarray, float]:
    """
    將任意解析度（720p / 1080p / 1440p / 4K / 21:9）的 BGR 畫面依高度等比例正規化至 1080px 高。
    - 1080p（高度已為 1080）零拷貝直接返回，額外開銷 0 ms。
    - 保留原始長寬比，確保 1080p 內建字形／小地圖模板與 21:9 超寬比例皆不變形。

    Returns:
        (normalized_bgr, scale_factor)，其中 scale_factor = 1080.0 / orig_h。
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return frame_bgr, 1.0
    fh, fw = frame_bgr.shape[:2]
    if fh == REF_SCREEN_H or fh <= 0:
        return frame_bgr, 1.0

    scale = REF_SCREEN_H / float(fh)
    new_w = max(1, int(round(fw * scale)))
    interp = cv2.INTER_AREA if fh > REF_SCREEN_H else cv2.INTER_LINEAR
    resized = cv2.resize(frame_bgr, (new_w, REF_SCREEN_H), interpolation=interp)
    return np.ascontiguousarray(resized), scale


def adapt_minimap_region_for_frame(
    minimap_region: dict[str, int],
    frame_width: int,
    frame_height: int,
) -> dict[str, int]:
    """
    依實際（或已正規化至 1080 高的）畫面尺寸調整右上角小地圖裁切區域：
      - 若為預設 1080p 區域，自動以「右緣對齊 + 高度比例縮放」定位，
        相容 16:9（720p/1080p/1440p/4K）與 21:9 超寬螢幕（如 2560×1080 / 3440×1440）。
      - 若為使用者手動框選區域，安全裁切在畫面邊界內。
    """
    fw = max(1, int(frame_width))
    fh = max(1, int(frame_height))
    sy = fh / float(REF_SCREEN_H)

    if regions_equal(minimap_region, DEFAULT_MINIMAP_REGION):
        w = max(16, int(round(_REF_MINIMAP_W * sy)))
        h = max(16, int(round(_REF_MINIMAP_H * sy)))
        right_off = int(round(_REF_MINIMAP_RIGHT_OFFSET * sy))
        left = max(0, min(fw - w, fw - right_off))
        top = max(0, min(fh - h, int(round(_REF_MINIMAP_TOP * sy))))
        return {
            "left": left,
            "top": top,
            "width": min(w, fw - left),
            "height": min(h, fh - top),
        }

    # 使用者自訂區域：若座標超出畫面則安全夾限
    left = max(0, min(fw - 16, int(minimap_region.get("left", 0))))
    top = max(0, min(fh - 16, int(minimap_region.get("top", 0))))
    w = max(16, min(fw - left, int(minimap_region.get("width", _REF_MINIMAP_W))))
    h = max(16, min(fh - top, int(minimap_region.get("height", _REF_MINIMAP_H))))
    return {"left": left, "top": top, "width": w, "height": h}


def compute_globe_capture_regions(
    screen_rect: dict[str, int],
) -> tuple[dict[str, int], dict[str, int]]:
    """
    依據任意螢幕／遊戲視窗矩形計算 P1（左下）與 P2（右下）血魔球局部擷取盒（物理像素）。
    1920×1080 @ (0,0) 時精確回傳 {0,820,260,260} 與 {1660,820,260,260}。
    """
    sl = int(screen_rect.get("left", 0))
    st = int(screen_rect.get("top", 0))
    sw = max(320, int(screen_rect.get("width", REF_SCREEN_W)))
    sh = max(240, int(screen_rect.get("height", REF_SCREEN_H)))

    sy = sh / float(REF_SCREEN_H)
    box = max(64, min(sw // 2, sh, int(round(_REF_GLOBE_BOX * sy))))
    top = st + sh - box
    p1 = {"left": sl, "top": top, "width": box, "height": box}
    p2 = {"left": sl + sw - box, "top": top, "width": box, "height": box}
    return p1, p2


def desktop_region_to_normalized_1080(
    desktop_region: dict[str, int],
    screen_rect: dict[str, int],
) -> dict[str, int]:
    """
    將使用者在虛擬桌面框選的絕對像素區域，轉換為相對於目標螢幕／遊戲視窗正規化（高 1080）座標系。
    """
    sl = int(screen_rect.get("left", 0))
    st = int(screen_rect.get("top", 0))
    sh = max(1, int(screen_rect.get("height", REF_SCREEN_H)))
    sw = max(1, int(screen_rect.get("width", REF_SCREEN_W)))
    scale = REF_SCREEN_H / float(sh)
    norm_w = max(1, int(round(sw * scale)))

    rel_l = int(desktop_region.get("left", 0)) - sl
    rel_t = int(desktop_region.get("top", 0)) - st
    w = int(desktop_region.get("width", _REF_MINIMAP_W))
    h = int(desktop_region.get("height", _REF_MINIMAP_H))

    nl = max(0, min(norm_w - 16, int(round(rel_l * scale))))
    nt = max(0, min(REF_SCREEN_H - 16, int(round(rel_t * scale))))
    nw = max(16, min(norm_w - nl, int(round(w * scale))))
    nh = max(16, min(REF_SCREEN_H - nt, int(round(h * scale))))
    return {"left": nl, "top": nt, "width": nw, "height": nh}
