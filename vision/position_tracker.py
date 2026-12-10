"""位置追蹤器：EMA、跳變過濾、遮擋記憶。"""
from __future__ import annotations

import math
from typing import Optional, Tuple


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
        self._rejected_jump: bool = False

    # ── 公開 API ─────────────────────────────────────────────────

    @property
    def rejected_jump(self) -> bool:
        """本幀是否因位移過大而暫時忽略原始偵測。"""
        return self._rejected_jump

    def update(self, raw: Optional[Tuple[int, int]]) -> Optional[Tuple[int, int]]:
        """
        輸入本幀原始偵測位置，輸出平滑後的最佳估計。

        Args:
            raw: 本幀偵測到的 (x, y)；None 表示本幀未偵測到。

        Returns:
            平滑後的位置（int 像素），或 None（長時間遺失後）。
        """
        self._rejected_jump = False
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
                    self._rejected_jump = True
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
                        self._rejected_jump = False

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
