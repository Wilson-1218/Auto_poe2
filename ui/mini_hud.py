"""
ui/mini_hud.py
遊戲內置頂無邊框迷你戰情條（PySide6 Qt6）。

特性：
  - 無邊框、真圓角半透明黑曜石暗金外框、永遠置頂（不搶遊戲焦點）
  - 支援滑鼠穿透模式（click-through），實戰點擊不會誤觸視窗
  - 未鎖定時可用滑鼠左鍵自由拖曳至螢幕任意角落
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget


class MiniHudOverlay(QWidget):
    """遊戲內懸浮迷你戰情 HUD 條。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._click_through = False
        self._drag_pos: QPoint | None = None

        self._apply_window_flags()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 7, 14, 7)
        layout.setSpacing(10)

        self._sim_lbl = QLabel("● 模擬 OFF")
        self._sim_lbl.setStyleSheet(
            "color: #F87171; font-weight: 700; font-size: 12px;"
        )
        layout.addWidget(self._sim_lbl)

        layout.addWidget(self._sep())

        self._route_lbl = QLabel("主控 P1")
        self._route_lbl.setStyleSheet(
            "background: rgba(245,158,11,45); color: #FBBF24; border: 1px solid rgba(245,158,11,110);"
            "border-radius: 4px; padding: 1px 7px; font-weight: 700; font-size: 12px;"
        )
        layout.addWidget(self._route_lbl)

        layout.addWidget(self._sep())

        self._follow_lbl = QLabel("跟隨: 待命")
        self._follow_lbl.setStyleSheet(
            "color: #94A0B8; font-size: 12px; font-family: Consolas, monospace;"
        )
        layout.addWidget(self._follow_lbl)

        layout.addWidget(self._sep())

        self._macro_lbl = QLabel("巨集: 待命")
        self._macro_lbl.setStyleSheet("color: #94A0B8; font-size: 12px;")
        layout.addWidget(self._macro_lbl)

        layout.addWidget(self._sep())

        self._hint_lbl = QLabel("F6跟隨 · F9切主控 · F12急停")
        self._hint_lbl.setStyleSheet(
            "color: #6B7489; font-size: 11px; font-family: Consolas, monospace;"
        )
        layout.addWidget(self._hint_lbl)

        self.move(28, 22)
        self.adjustSize()

    @staticmethod
    def _sep() -> QLabel:
        s = QLabel("|")
        s.setStyleSheet("color: #363E4F; font-size: 12px;")
        return s

    def _apply_window_flags(self) -> None:
        flags = (
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if self._click_through:
            flags |= Qt.WindowType.WindowTransparentForInput
        was_visible = self.isVisible()
        self.setWindowFlags(flags)
        if was_visible:
            self.show()

    def set_click_through(self, enabled: bool) -> None:
        self._click_through = bool(enabled)
        self._apply_window_flags()

    def reset_position(self) -> None:
        self.move(28, 22)

    def update_state(
        self,
        *,
        sim_running: bool,
        active_player: int,
        follow_summary: str,
        follow_active: bool,
        macro_summary: str,
        macro_active: bool,
        hotkey_hint: str | None = None,
    ) -> None:
        if sim_running:
            self._sim_lbl.setText("● 模擬 ON")
            self._sim_lbl.setStyleSheet(
                "color: #4ADE80; font-weight: 700; font-size: 12px;"
            )
        else:
            self._sim_lbl.setText("● 模擬 OFF")
            self._sim_lbl.setStyleSheet(
                "color: #F87171; font-weight: 700; font-size: 12px;"
            )

        if active_player == 1:
            self._route_lbl.setText("主控 P2")
            self._route_lbl.setStyleSheet(
                "background: rgba(56,189,248,45); color: #7DD3FC; border: 1px solid rgba(56,189,248,120);"
                "border-radius: 4px; padding: 1px 7px; font-weight: 700; font-size: 12px;"
            )
        else:
            self._route_lbl.setText("主控 P1")
            self._route_lbl.setStyleSheet(
                "background: rgba(245,158,11,45); color: #FBBF24; border: 1px solid rgba(245,158,11,110);"
                "border-radius: 4px; padding: 1px 7px; font-weight: 700; font-size: 12px;"
            )

        self._follow_lbl.setText(follow_summary)
        if follow_active:
            self._follow_lbl.setStyleSheet(
                "background: rgba(34,197,94,35); color: #4ADE80; border: 1px solid rgba(34,197,94,100);"
                "border-radius: 4px; padding: 1px 7px; font-weight: 700; font-size: 12px;"
                "font-family: Consolas, monospace;"
            )
        else:
            self._follow_lbl.setStyleSheet(
                "color: #8B96AD; font-size: 12px; font-family: Consolas, monospace;"
            )

        self._macro_lbl.setText(macro_summary)
        if macro_active:
            self._macro_lbl.setStyleSheet(
                "color: #FBBF24; font-weight: 700; font-size: 12px;"
            )
        else:
            self._macro_lbl.setStyleSheet("color: #8B96AD; font-size: 12px;")

        if hotkey_hint:
            self._hint_lbl.setText(hotkey_hint)

        self.adjustSize()

    # ── 繪製半透明暗金圓角玻璃底 ────────────────────────────────────

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, 10.0, 10.0)
        painter.fillPath(path, QColor(13, 15, 20, 224))
        painter.setPen(QPen(QColor(216, 169, 86, 125), 1.2))
        painter.drawPath(path)

    # ── 拖曳移動（非穿透時）────────────────────────────────────────

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._click_through:
            self._drag_pos = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._drag_pos = None
