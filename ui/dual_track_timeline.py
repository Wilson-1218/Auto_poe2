"""
ui/dual_track_timeline.py
PySide6 Qt6 P1 / P2 雙軌並行巨集時間軸畫布元件。

特性：
  - 上軌：P1 / 目前主控（暖橘色系 #F59E0B）
  - 下軌：P2 / 目前副手（青藍色系 #38BDF8）
  - 雙人同時（both）：跨兩軌顯示暗金高亮（#D8A956）
  - 支援點擊選取動作區塊，並可直接滑鼠左右拖曳調整 start_ms（以 10ms 對齊）
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QWidget

from automation.macro_engine import MacroAction, compute_action_spans

_LABEL_COL_W = 86.0
_RULER_H = 26.0
_LANE_H = 44.0
_LANE_GAP = 8.0
_PAD_R = 18.0


class DualTrackTimelineWidget(QWidget):
    """互動式 P1 / P2 雙軌並行時間軸畫布。"""

    action_selected = Signal(int)
    action_moved = Signal(int, int)   # (action_index, new_start_ms)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(int(_RULER_H + _LANE_H * 2 + _LANE_GAP + 20))
        self.setMaximumHeight(152)
        self.setMouseTracking(True)

        self._actions: list[MacroAction] = []
        self._default_target: str = "p1"
        self._selected_idx: int = -1
        self._block_rects: list[tuple[int, QRectF]] = []

        self._drag_idx: int | None = None
        self._drag_offset_x: float = 0.0
        self._drag_last_ms: int | None = None
        self._drag_locked_scale: float | None = None
        self._scale_ms: float = 1000.0

    def set_timeline(
        self,
        actions: list[MacroAction],
        *,
        default_target: str = "p1",
        selected_index: int = -1,
    ) -> None:
        self._actions = list(actions)
        self._default_target = default_target
        self._selected_idx = selected_index
        self.update()

    def _timeline_width(self) -> float:
        return max(120.0, float(self.width()) - _LABEL_COL_W - _PAD_R)

    def _ms_to_x(self, ms: float) -> float:
        return _LABEL_COL_W + (ms / max(self._scale_ms, 1.0)) * self._timeline_width()

    def _x_to_ms(self, x: float) -> int:
        frac = (x - _LABEL_COL_W) / max(self._timeline_width(), 1.0)
        raw = max(0.0, frac * self._scale_ms)
        return int(round(raw / 10.0) * 10)

    def _effective_target(self, act: MacroAction) -> str:
        if act.target:
            return act.target
        if act.controller is not None:
            return "p2" if act.controller == 1 else "p1"
        return self._default_target

    def _lane_rect(self, target: str, x0: float, x1: float) -> tuple[QRectF, QColor]:
        y_p1 = _RULER_H + 6.0
        y_p2 = y_p1 + _LANE_H + _LANE_GAP
        w = max(24.0, x1 - x0)
        if target == "both":
            return (
                QRectF(x0, y_p1 + 3.0, w, _LANE_H * 2 + _LANE_GAP - 6.0),
                QColor("#D8A956"),
            )
        if target in ("p2", "companion"):
            return QRectF(x0, y_p2 + 4.0, w, _LANE_H - 8.0), QColor("#38BDF8")
        return QRectF(x0, y_p1 + 4.0, w, _LANE_H - 8.0), QColor("#F59E0B")

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w, h = float(self.width()), float(self.height())
        painter.fillRect(QRectF(0, 0, w, h), QColor("#0E1117"))

        spans = compute_action_spans(self._actions)
        max_end = max((e for _, e in spans), default=0)
        auto_scale = float(max(600, int(((max_end + 250) // 250 + 1) * 250)))
        if self._drag_idx is not None and self._drag_locked_scale is not None:
            # 拖曳期間鎖定時間軸比例避免色塊在游標下跳動；僅在接近右界時平滑擴展、不回縮
            if max_end > self._drag_locked_scale * 0.92:
                self._drag_locked_scale = max(self._drag_locked_scale, auto_scale)
            self._scale_ms = self._drag_locked_scale
        else:
            self._scale_ms = auto_scale

        # 繪製刻度尺與垂直網格線
        step_ms = 250 if self._scale_ms <= 2500 else (500 if self._scale_ms <= 6000 else 1000)
        painter.setFont(QFont("Consolas", 8))
        t = 0
        while t <= int(self._scale_ms):
            gx = self._ms_to_x(t)
            painter.setPen(QPen(QColor("#1D2330"), 1.0))
            painter.drawLine(int(gx), int(_RULER_H), int(gx), int(h - 6))
            painter.setPen(QColor("#6E7A91"))
            lbl = f"{t}ms" if t < 1000 else f"{t/1000:.1f}s"
            painter.drawText(QRectF(gx - 22, 4, 46, _RULER_H - 6), Qt.AlignmentFlag.AlignCenter, lbl)
            t += step_ms

        # 繪製兩條軌道背景與左側軌道標籤
        y_p1 = _RULER_H + 6.0
        y_p2 = y_p1 + _LANE_H + _LANE_GAP
        lanes = [
            (y_p1, "P1 / 主控", "#F59E0B", QColor(245, 158, 11, 20)),
            (y_p2, "P2 / 副手", "#38BDF8", QColor(56, 189, 248, 20)),
        ]
        for ly, name, accent, tint in lanes:
            lane_bg = QRectF(_LABEL_COL_W, ly, self._timeline_width(), _LANE_H)
            painter.setPen(QPen(QColor("#222836"), 1.0))
            painter.setBrush(QBrush(QColor("#131721")))
            painter.drawRoundedRect(lane_bg, 6.0, 6.0)

            lbl_box = QRectF(6, ly + 4, _LABEL_COL_W - 14, _LANE_H - 8)
            painter.setPen(QPen(QColor(accent), 1.2))
            painter.setBrush(QBrush(tint))
            painter.drawRoundedRect(lbl_box, 5.0, 5.0)
            painter.setPen(QColor(accent))
            painter.setFont(QFont("Microsoft JhengHei", 8, QFont.Weight.Bold))
            painter.drawText(lbl_box, Qt.AlignmentFlag.AlignCenter, name)

        # 繪製各動作區塊
        self._block_rects = []
        for idx, (act, (s_ms, e_ms)) in enumerate(zip(self._actions, spans)):
            if act.type == "wait":
                continue
            target = self._effective_target(act)
            x0 = self._ms_to_x(s_ms)
            x1 = self._ms_to_x(max(e_ms, s_ms + 30))
            rect, col = self._lane_rect(target, x0, x1)
            self._block_rects.append((idx, rect))

            selected = idx == self._selected_idx
            fill = QColor(col.red(), col.green(), col.blue(), 220 if selected else 135)
            border = QColor("#FFFFFF") if selected else col
            painter.setPen(QPen(border, 2.0 if selected else 1.2))
            painter.setBrush(QBrush(fill))
            painter.drawRoundedRect(rect, 5.0, 5.0)

            txt = act.button or act.type
            if target == "both":
                txt = f"雙人 {txt}"
            if self._drag_idx == idx:
                txt = f"{txt} @{s_ms}ms"
            painter.setPen(QColor("#0B0E14") if selected else QColor("#F8FAFC"))
            painter.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            painter.drawText(rect.adjusted(4, 0, -4, 0), Qt.AlignmentFlag.AlignCenter, txt)

        if not self._block_rects:
            painter.setPen(QColor("#5C667B"))
            painter.setFont(QFont("Microsoft JhengHei", 9))
            painter.drawText(
                QRectF(_LABEL_COL_W, _RULER_H, self._timeline_width(), h - _RULER_H),
                Qt.AlignmentFlag.AlignCenter,
                "尚無動作 — 可按上方「🔴 開始錄製手把」或從下方加入動作至 P1 / P2 軌道",
            )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pt = event.position()
        for idx, rect in reversed(self._block_rects):
            if rect.contains(pt):
                self._selected_idx = idx
                self._drag_idx = idx
                self._drag_offset_x = pt.x() - rect.left()
                self._drag_last_ms = None
                self._drag_locked_scale = self._scale_ms
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.action_selected.emit(idx)
                self.update()
                return

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pt = event.position()
        if self._drag_idx is not None and event.buttons() & Qt.MouseButton.LeftButton:
            new_ms = self._x_to_ms(pt.x() - self._drag_offset_x)
            if new_ms != self._drag_last_ms:
                self._drag_last_ms = new_ms
                self.action_moved.emit(self._drag_idx, new_ms)
            return
        hovered = any(rect.contains(pt) for _, rect in self._block_rects)
        self.setCursor(
            Qt.CursorShape.OpenHandCursor if hovered else Qt.CursorShape.ArrowCursor
        )

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        if self._drag_idx is not None:
            self._drag_idx = None
            self._drag_last_ms = None
            self._drag_locked_scale = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
