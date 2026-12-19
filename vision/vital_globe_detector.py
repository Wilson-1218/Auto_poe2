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

# 預計算外圈護盾弧線 43 個角度 × 3 條半徑（共 129 點）的單位圓偏移量（單次向量化 cvtColor 加速 ~20×）
_ES_ARC_ANGLES_RAD = np.deg2rad(np.arange(178, 92, -2, dtype=np.float32))
_ES_ARC_RADII = np.array([104.0, 107.0, 110.0], dtype=np.float32)
_ES_ARC_DX = np.outer(np.cos(_ES_ARC_ANGLES_RAD), _ES_ARC_RADII)  # shape (43, 3)
_ES_ARC_DY = np.outer(np.sin(_ES_ARC_ANGLES_RAD), _ES_ARC_RADII)  # shape (43, 3)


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
    hud_conf_threshold: float = 0.32,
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

    # 4. 外圈左下護盾青藍弧線（180° → 92°，單次 NumPy 向量化索引 + 1 次 cvtColor）
    px_mat = np.rint(cx + _ES_ARC_DX * sx).astype(np.int32)
    py_mat = np.rint(cy + _ES_ARC_DY * sx).astype(np.int32)
    valid = (px_mat >= 0) & (px_mat < w) & (py_mat >= 0) & (py_mat < h)
    angle_has_valid = np.any(valid, axis=1)
    valid_angles = int(np.count_nonzero(angle_has_valid))
    if valid_angles > 0:
        px_clamped = np.clip(px_mat, 0, w - 1)
        py_clamped = np.clip(py_mat, 0, h - 1)
        bgr_samples = frame_bgr[py_clamped, px_clamped]  # shape (43, 3, 3)
        hsv_samples = cv2.cvtColor(bgr_samples, cv2.COLOR_BGR2HSV)
        eH, eS, eV = hsv_samples[:, :, 0], hsv_samples[:, :, 1], hsv_samples[:, :, 2]
        hit_mat = valid & (eH >= 80) & (eH <= 122) & (eS >= 55) & (eV >= 80)
        es_arc_pct = float(np.count_nonzero(np.any(hit_mat, axis=1))) / valid_angles * 100.0
    else:
        es_arc_pct = 0.0

    # 若左半圓呈青色護盾（CI 流派）則以左半圓作為護盾比例，否則使用外圈弧線
    is_ci_globe = ci_es_pct >= 5.0 and life_pct < 12.0
    es_pct = ci_es_pct if is_ci_globe else es_arc_pct
    has_es = is_ci_globe or es_arc_pct >= 3.0

    # 防過場／棕黃選單誤判：血、盾、魔同時全空且金線信心未達極高門檻（0.55）時，視為非戰鬥 HUD
    if life_pct < 0.5 and es_pct < 0.5 and mana_pct < 0.5 and hud_conf < 0.55:
        return PlayerVitals(100.0, 0.0, 100.0, False, False, False, round(hud_conf, 3))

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
    frame_bgr: np.ndarray, *, hud_conf_threshold: float = 0.32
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
