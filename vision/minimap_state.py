"""小地圖分析結果資料結構。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Tuple

import numpy as np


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
    self_jump_rejected: bool = field(default=False)  # 追蹤器本幀拒絕了大位移
    # wall_mask 若經 path 用下採樣，每格對應之螢幕像素邊長（1=與截圖 1:1）
    wall_path_pixel_step: int = field(default=1)
