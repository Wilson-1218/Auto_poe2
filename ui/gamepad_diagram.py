"""
ui/gamepad_diagram.py
PySide6 Qt6 互動式向量手把圖元件（支援直接點選按鍵綁定 + 實體手把即時按壓發光）。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QWidget


@dataclass(frozen=True)
class _BtnShape:
    code: str
    label: str
    rect: QRectF
    shape: str = "round"   # "round" | "circle" | "paddle"
    accent: str = "#64748B"


# 邏輯座標系：480 x 290
_LOGICAL_W = 480.0
_LOGICAL_H = 290.0

_BUTTON_SHAPES: tuple[_BtnShape, ...] = (
    # 肩鍵 LB / RB
    _BtnShape("BTN_TL", "LB", QRectF(72, 42, 86, 24), "round", "#64748B"),
    _BtnShape("BTN_TR", "RB", QRectF(322, 42, 86, 24), "round", "#64748B"),
    # 中央 BACK / START
    _BtnShape("BTN_SELECT", "BACK", QRectF(186, 108, 42, 20), "round", "#64748B"),
    _BtnShape("BTN_START", "START", QRectF(252, 108, 42, 20), "round", "#64748B"),
    # 左搖桿 L3 / 右搖桿 R3
    _BtnShape("BTN_THUMBL", "L3", QRectF(104, 102, 48, 48), "circle", "#64748B"),
    _BtnShape("BTN_THUMBR", "R3", QRectF(272, 146, 46, 46), "circle", "#64748B"),
    # 十字鍵 D-PAD
    _BtnShape("DPAD_UP", "▲", QRectF(168, 142, 24, 22), "round", "#64748B"),
    _BtnShape("DPAD_DOWN", "▼", QRectF(168, 182, 24, 22), "round", "#64748B"),
    _BtnShape("DPAD_LEFT", "◀", QRectF(146, 162, 24, 22), "round", "#64748B"),
    _BtnShape("DPAD_RIGHT", "▶", QRectF(190, 162, 24, 22), "round", "#64748B"),
    # 右側四主鍵（位置制：南=A、東=B、西=X、北=Y）
    _BtnShape("BTN_NORTH", "Y", QRectF(342, 84, 34, 34), "circle", "#F59E0B"),
    _BtnShape("BTN_WEST", "X", QRectF(308, 114, 34, 34), "circle", "#38BDF8"),
    _BtnShape("BTN_EAST", "B", QRectF(376, 114, 34, 34), "circle", "#F43F5E"),
    _BtnShape("BTN_SOUTH", "A", QRectF(342, 144, 34, 34), "circle", "#22C55E"),
    # SDL HID 背鍵 P1 / P2
    _BtnShape("BTN_PADDLE1", "背鍵 P1", QRectF(126, 232, 92, 30), "paddle", "#38BDF8"),
    _BtnShape("BTN_PADDLE2", "背鍵 P2", QRectF(262, 232, 92, 30), "paddle", "#F59E0B"),
)


class InteractiveGamepadWidget(QWidget):
    """可點擊互動手把圖：選取實體按鍵、顯示已綁定虛擬輸出、實體按壓即時發光。"""

    button_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(420, 260)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._selected_code: str = "BTN_SOUTH"
        self._hovered_code: str | None = None
        self._bindings: dict[str, str] = {}   # physical_code -> virtual button name
        self._live_pressed: set[str] = set()

    def set_bindings(self, bindings: dict[str, str]) -> None:
        self._bindings = dict(bindings)
        self.update()

    def set_selected_code(self, code: str) -> None:
        self._selected_code = code
        self.update()

    def set_live_pressed(self, code: str, pressed: bool) -> None:
        changed = False
        if pressed and code not in self._live_pressed:
            self._live_pressed.add(code)
            changed = True
        elif not pressed and code in self._live_pressed:
            self._live_pressed.discard(code)
            changed = True
        if changed:
            self.update()

    # ── 座標轉換 ──────────────────────────────────────────────────────

    def _transform_params(self) -> tuple[float, float, float]:
        scale = min(self.width() / _LOGICAL_W, self.height() / _LOGICAL_H)
        ox = (self.width() - _LOGICAL_W * scale) * 0.5
        oy = (self.height() - _LOGICAL_H * scale) * 0.5
        return scale, ox, oy

    def _hit_test(self, pos: QPointF) -> str | None:
        scale, ox, oy = self._transform_params()
        if scale <= 1e-4:
            return None
        lx = (pos.x() - ox) / scale
        ly = (pos.y() - oy) / scale
        pt = QPointF(lx, ly)
        for btn in _BUTTON_SHAPES:
            if btn.rect.contains(pt):
                return btn.code
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        hit = self._hit_test(event.position())
        if hit != self._hovered_code:
            self._hovered_code = hit
            self.update()

    def leaveEvent(self, _event) -> None:
        if self._hovered_code is not None:
            self._hovered_code = None
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit_test(event.position())
            if hit is not None:
                self._selected_code = hit
                self.update()
                self.button_selected.emit(hit)

    # ── 向量手把繪製 ──────────────────────────────────────────────────

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        scale, ox, oy = self._transform_params()
        painter.translate(ox, oy)
        painter.scale(scale, scale)

        # 類比板機標示（直通不可重綁，僅作位置參考）
        for x, txt in ((82, "LT 類比直通"), (320, "RT 類比直通")):
            r = QRectF(x, 12, 78, 22)
            painter.setPen(QPen(QColor("#2F384A"), 1.2))
            painter.setBrush(QBrush(QColor("#141923")))
            painter.drawRoundedRect(r, 6, 6)
            painter.setPen(QColor("#6E7A91"))
            painter.setFont(QFont("Consolas", 8))
            painter.drawText(r, Qt.AlignmentFlag.AlignCenter, txt)

        # 手把主體外輪廓
        body = QPainterPath()
        body.moveTo(96, 74)
        body.cubicTo(145, 64, 335, 64, 384, 74)
        body.cubicTo(428, 84, 448, 146, 438, 204)
        body.cubicTo(432, 238, 408, 250, 384, 240)
        body.cubicTo(356, 228, 336, 198, 308, 192)
        body.lineTo(172, 192)
        body.cubicTo(144, 198, 124, 228, 96, 240)
        body.cubicTo(72, 250, 48, 238, 42, 204)
        body.cubicTo(32, 146, 52, 84, 96, 74)
        body.closeSubpath()

        painter.setPen(QPen(QColor("#2F384A"), 2.0))
        painter.setBrush(QBrush(QColor("#131720")))
        painter.drawPath(body)

        # 逐一繪製互動按鍵
        for btn in _BUTTON_SHAPES:
            mapped = self._bindings.get(btn.code)
            selected = btn.code == self._selected_code
            hovered = btn.code == self._hovered_code
            live = btn.code in self._live_pressed

            base_col = QColor(btn.accent)
            if live:
                fill = QColor("#22C55E")
                border = QColor("#86EFAC")
                bw = 2.6
            elif selected:
                fill = QColor(base_col.red(), base_col.green(), base_col.blue(), 85)
                border = QColor("#F3D18E")
                bw = 2.6
            elif mapped:
                fill = QColor(base_col.red(), base_col.green(), base_col.blue(), 48)
                border = base_col
                bw = 1.8 if hovered else 1.5
            else:
                fill = QColor("#1D2330") if not hovered else QColor("#252D3D")
                border = QColor("#4A556C") if hovered else QColor("#353F52")
                bw = 1.4

            pen = QPen(border, bw)
            if btn.shape == "paddle" and not selected and not live:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(QBrush(fill))

            if btn.shape == "circle":
                painter.drawEllipse(btn.rect)
            else:
                painter.drawRoundedRect(btn.rect, 7.0, 7.0)

            # 主文字：若已映射且空間夠，顯示「實體→虛擬」或虛擬名稱
            painter.setPen(QColor("#FFFFFF") if (selected or live) else QColor("#E2E8F0"))
            if btn.shape == "paddle":
                painter.setFont(QFont("Microsoft JhengHei", 8, QFont.Weight.Bold))
                txt = f"{btn.label} → {mapped}" if mapped else btn.label
                painter.drawText(btn.rect, Qt.AlignmentFlag.AlignCenter, txt)
            elif btn.shape == "circle":
                painter.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
                painter.drawText(btn.rect, Qt.AlignmentFlag.AlignCenter, mapped or btn.label)
            else:
                painter.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
                txt = mapped if (mapped and len(mapped) <= 5) else btn.label
                painter.drawText(btn.rect, Qt.AlignmentFlag.AlignCenter, txt)
