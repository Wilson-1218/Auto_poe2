"""
vision/vital_globe_detector.py
1080p 原版 POE2 本機雙人同屏（P1 左下 / P2 右下）生命、護盾（含 CI）與魔力球像素偵測器。

核心設計：
  - 免修改遊戲檔案、免 OCR：直接掃描球體中央金色分隔線兩側的純淨液面條帶
    （避開球體左側玻璃高光反光區），每幀耗時 < 0.5 ms。
  - 自動支援兩種護盾顯示：
      1. 一般血盾混合流：左半圓紅血 + 外圈左下青藍弧線（ES Arc）
      2. CI（1 血純護盾流）：整個左半圓轉為亮青色護盾（is_ci_globe=True）
  - 內建 HUD 存在信心值（中央金色分隔線比例 hud_conf），過場黑屏／選單／桌面自動靜默。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

# 1920x1080 原版 POE2 雙人同屏預設球體幾何（實機截圖校準）
DEFAULT_SCREEN_W = 1920
DEFAULT_SCREEN_H = 1080
P1_GLOBE_CX = 132
P2_GLOBE_CX = 1787
GLOBE_CY = 956
GLOBE_Y_TOP = 866
GLOBE_Y_BOT = 1047

# 局部擷取盒（未啟動跟隨時，僅需擷取左右各 260×260 區域，極省 CPU）
P1_GLOBE_REGION: dict[str, int] = {"left": 0, "top": 820, "width": 260, "height": 260}
P2_GLOBE_REGION: dict[str, int] = {"left": 1660, "top": 820, "width": 260, "height": 260}


@dataclass(frozen=True)
class PlayerVitals:
    """單一玩家球體的即時血量／護盾／魔力百分比（0~100）。"""

    life_pct: float
    es_pct: float
    mana_pct: float
    is_ci_globe: bool
    has_es: bool
    hud_visible: bool
    hud_conf: float


def analyze_globe_in_frame(
    frame_bgr: np.ndarray,
    *,
    player_index: int,
    origin_x: int = 0,
    origin_y: int = 0,
    hud_conf_threshold: float = 0.25,
) -> PlayerVitals:
    """
    從完整 1080p BGR 幀（或局部裁切幀，透過 origin_x/origin_y 指定左上角座標）
    量測指定玩家（0=P1 左下, 1=P2 右下）的生命、護盾與魔力百分比。
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return PlayerVitals(100.0, 0.0, 100.0, False, False, False, 0.0)

    h, w = frame_bgr.shape[:2]
    # 若為完整畫面（任何解析度：720p/1080p/1440p/4K/21:9 超寬螢幕）：
    # POE2 血魔球依視窗高度等比例縮放，且 P1 貼齊左緣、P2 貼齊右緣
    if origin_x == 0 and origin_y == 0 and w >= 800 and h >= 600:
        sy = h / float(DEFAULT_SCREEN_H)
        sx = sy
        if player_index == 0:
            cx = int(round(P1_GLOBE_CX * sy))
        else:
            cx = w - int(round((DEFAULT_SCREEN_W - P2_GLOBE_CX) * sy))
    else:
        sx = 1.0
        sy = 1.0
        cx_ref = P1_GLOBE_CX if player_index == 0 else P2_GLOBE_CX
        cx = int(round(cx_ref * sx)) - origin_x

    cy = int(round(GLOBE_CY * sy)) - origin_y
    y_top = max(0, int(round(GLOBE_Y_TOP * sy)) - origin_y)
    y_bot = min(h - 1, int(round(GLOBE_Y_BOT * sy)) - origin_y)

    if y_bot - y_top < 20 or cx < 28 or cx + 28 >= w:
        return PlayerVitals(100.0, 0.0, 100.0, False, False, False, 0.0)

    # 1. 中央金色分隔線偵測（HUD 是否顯示在畫面中，防過場誤觸）
    dx_div = max(1, int(round(2 * sx)))
    div_strip = frame_bgr[y_top:y_bot + 1, max(0, cx - dx_div):min(w, cx + dx_div + 1)]
    div_hsv = cv2.cvtColor(div_strip, cv2.COLOR_BGR2HSV)
    dh, ds, dv = div_hsv[:, :, 0], div_hsv[:, :, 1], div_hsv[:, :, 2]
    hud_conf = float(np.mean((dh >= 10) & (dh <= 38) & (ds >= 35) & (dv >= 40)))
    hud_visible = hud_conf >= hud_conf_threshold

    if not hud_visible:
        return PlayerVitals(100.0, 0.0, 100.0, False, False, False, round(hud_conf, 3))

    # 2. 左半圓（生命紅 / CI 護盾青）：緊靠分隔線左側避開高光反光
    lx0 = max(0, cx - int(round(26 * sx)))
    lx1 = max(lx0 + 2, cx - int(round(8 * sx)))
    left_strip = frame_bgr[y_top:y_bot + 1, lx0:lx1]
    lhsv = cv2.cvtColor(left_strip, cv2.COLOR_BGR2HSV)
    lH, lS, lV = lhsv[:, :, 0], lhsv[:, :, 1], lhsv[:, :, 2]

    red_mask = ((lH <= 15) | (lH >= 165)) & (lS >= 45) & (lV >= 30)
    cyan_mask = (lH >= 80) & (lH <= 118) & (lS >= 45) & (lV >= 40)

    red_rows = np.mean(red_mask, axis=1) >= 0.30
    cyan_rows = np.mean(cyan_mask, axis=1) >= 0.30
    life_pct = float(np.mean(red_rows)) * 100.0
    ci_es_pct = float(np.mean(cyan_rows)) * 100.0

    # 3. 右半圓（魔力藍）
    rx0 = min(w - 2, cx + int(round(8 * sx)))
    rx1 = min(w, cx + int(round(26 * sx)))
    right_strip = frame_bgr[y_top:y_bot + 1, rx0:rx1]
    rhsv = cv2.cvtColor(right_strip, cv2.COLOR_BGR2HSV)
    rH, rS, rV = rhsv[:, :, 0], rhsv[:, :, 1], rhsv[:, :, 2]
    mana_rows = np.mean((rH >= 95) & (rH <= 134) & (rS >= 65) & (rV >= 40), axis=1) >= 0.30
    mana_pct = float(np.mean(mana_rows)) * 100.0

    # 4. 外圈左下護盾青藍弧線（180° → 92°，半徑 ~104..110px）
    es_arc_hits: list[bool] = []
    radii = (104.0 * sx, 107.0 * sx, 110.0 * sx)
    for deg in range(178, 92, -2):
        rad = math.radians(deg)
        cos_a = math.cos(rad)
        sin_a = math.sin(rad)
        samples = []
        for rr in radii:
            px = int(round(cx + rr * cos_a))
            py = int(round(cy + rr * sin_a))
            if 0 <= py < h and 0 <= px < w:
                samples.append(frame_bgr[py, px])
        if samples:
            phsv = cv2.cvtColor(
                np.array(samples, dtype=np.uint8).reshape(-1, 1, 3),
                cv2.COLOR_BGR2HSV,
            ).reshape(-1, 3)
            hit = any(
                80 <= int(hv) <= 122 and int(sv) >= 55 and int(vv) >= 80
                for hv, sv, vv in phsv
            )
            es_arc_hits.append(hit)
    es_arc_pct = (
        (sum(es_arc_hits) / len(es_arc_hits) * 100.0) if es_arc_hits else 0.0
    )

    # 若左半圓呈青色護盾（CI 流派）則以左半圓作為護盾比例，否則使用外圈弧線
    is_ci_globe = ci_es_pct >= 5.0 and life_pct < 12.0
    es_pct = ci_es_pct if is_ci_globe else es_arc_pct
    has_es = is_ci_globe or es_arc_pct >= 3.0

    return PlayerVitals(
        life_pct=round(life_pct, 1),
        es_pct=round(es_pct, 1),
        mana_pct=round(mana_pct, 1),
        is_ci_globe=is_ci_globe,
        has_es=has_es,
        hud_visible=True,
        hud_conf=round(hud_conf, 3),
    )


def is_game_hud_visible(
    frame_bgr: np.ndarray, *, hud_conf_threshold: float = 0.25
) -> bool:
    """
    極速檢查 1080p 畫面是否顯示 POE2 戰鬥 HUD（檢查左下／右下球體中央金線）。
    耗時 < 0.1ms，供自動跟隨「開啟全螢幕介面（倉庫／天賦／輿圖）自動暫停」使用。
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    h, w = frame_bgr.shape[:2]
    if w < 800 or h < 600:
        return True
    sy = h / float(DEFAULT_SCREEN_H)
    y_top = max(0, int(round(GLOBE_Y_TOP * sy)))
    y_bot = min(h - 1, int(round(GLOBE_Y_BOT * sy)))
    dx = max(1, int(round(2 * sy)))
    if y_bot - y_top < 20:
        return True

    cx_candidates = (
        int(round(P1_GLOBE_CX * sy)),
        w - int(round((DEFAULT_SCREEN_W - P2_GLOBE_CX) * sy)),
    )
    for cx in cx_candidates:
        if cx < dx or cx + dx >= w:
            continue
        strip = frame_bgr[y_top:y_bot + 1, cx - dx:cx + dx + 1]
        hsv = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)
        dh, ds, dv = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        conf = float(np.mean((dh >= 10) & (dh <= 38) & (ds >= 35) & (dv >= 40)))
        if conf >= hud_conf_threshold:
            return True
    return False
