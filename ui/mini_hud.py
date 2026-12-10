"""
ui/mini_hud.py
遊戲內置頂無邊框迷你戰情條（PySide6 Qt6）。

特性：
  - 無邊框、真圓角半透明黑曜石暗金外框、永遠置頂（不搶遊戲焦點）
  - 支援滑鼠穿透模式（click-through），實戰點擊不會誤觸視窗
  - 未鎖定時可用滑鼠左鍵自由拖曳至螢幕任意角落
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget


def clamp_point_to_rects(
    x: int,
    y: int,
    width: int,
    height: int,
    screen_rects: list[tuple[int, int, int, int]],
) -> tuple[int, int]:
    """
    確保懸浮 HUD 位置落在現有任一顯示器的可視區域內：
      - 若目標座標已位於某個顯示器範圍內，僅安全夾限使其不超出該螢幕邊緣（支援副螢幕負座標）。
      - 若原先記憶的副螢幕已拔除或跨電腦匯入導致完全失落在螢幕外，自動歸位至主螢幕左上角。
    """
    if not screen_rects:
        return (max(0, int(x)), max(0, int(y)))

    ix, iy = int(x), int(y)
    w = max(40, int(width))
    h = max(24, int(height))

    # 檢查是否有任一顯示器包含中心點或左上角（允許 12px 邊界容差）
    cx = ix + w // 2
    cy = iy + h // 2
    for rx, ry, rw, rh in screen_rects:
        if (rx - 12 <= cx <= rx + rw + 12 and ry - 12 <= cy <= ry + rh + 12) or (
            rx <= ix < rx + rw and ry <= iy < ry + rh
        ):
            clamped_x = max(rx, min(ix, rx + max(0, rw - w)))
            clamped_y = max(ry, min(iy, ry + max(0, rh - h)))
            return (clamped_x, clamped_y)

    # 找不到所在顯示器（例如拔除副螢幕／換小螢幕筆電）：回到第一螢幕左上角安全區
    rx, ry, rw, rh = screen_rects[0]
    return (
        rx + min(28, max(0, rw - w)),
        ry + min(22, max(0, rh - h)),
    )


class MiniHudOverlay(QWidget):
    """遊戲內懸浮迷你戰情 HUD 條（支援極簡膠囊模式與位置自動記憶）。"""

    def __init__(
        self,
        *,
        on_position_changed: Callable[[int, int], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_position_changed = on_position_changed
        self._click_through = False
        self._compact = False
        self._drag_pos: QPoint | None = None
        self._dragged: bool = False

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

        self._sim_sep = self._sep()
        layout.addWidget(self._sim_sep)

        self._route_lbl = QLabel("主控 P1")
        self._route_lbl.setStyleSheet(
            "background: rgba(245,158,11,45); color: #FBBF24; border: 1px solid rgba(245,158,11,110);"
            "border-radius: 4px; padding: 1px 7px; font-weight: 700; font-size: 12px;"
        )
        layout.addWidget(self._route_lbl)

        self._follow_sep = self._sep()
        layout.addWidget(self._follow_sep)

        self._follow_lbl = QLabel("跟隨: 待命")
        self._follow_lbl.setStyleSheet(
            "color: #94A0B8; font-size: 12px; font-family: Consolas, monospace;"
        )
        layout.addWidget(self._follow_lbl)

        self._macro_sep = self._sep()
        layout.addWidget(self._macro_sep)

        self._macro_lbl = QLabel("巨集: 待命")
        self._macro_lbl.setStyleSheet("color: #94A0B8; font-size: 12px;")
        layout.addWidget(self._macro_lbl)

        self._surv_sep = self._sep()
        self._surv_sep.setVisible(False)
        layout.addWidget(self._surv_sep)

        self._surv_lbl = QLabel("")
        self._surv_lbl.setVisible(False)
        layout.addWidget(self._surv_lbl)

        self._hint_sep = self._sep()
        layout.addWidget(self._hint_sep)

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

    def set_compact_mode(self, enabled: bool) -> None:
        self._compact = bool(enabled)
        self._sim_lbl.setVisible(not self._compact)
        self._sim_sep.setVisible(not self._compact)
        self._hint_sep.setVisible(not self._compact)
        self._hint_lbl.setVisible(not self._compact)
        self.adjustSize()

    def restore_position(self, x: int, y: int) -> None:
        self.adjustSize()
        screens = QGuiApplication.screens()
        rects = [
            (
                s.availableGeometry().x(),
                s.availableGeometry().y(),
                s.availableGeometry().width(),
                s.availableGeometry().height(),
            )
            for s in screens
        ]
        cx, cy = clamp_point_to_rects(
            int(x), int(y), max(120, self.width()), max(32, self.height()), rects
        )
        self.move(cx, cy)

    def reset_position(self) -> None:
        self.move(28, 22)
        if self._on_position_changed is not None:
            self._on_position_changed(28, 22)

    def update_state(
        self,
        *,
        sim_running: bool,
        active_player: int,
        follow_summary: str,
        follow_active: bool,
        macro_summary: str,
        macro_active: bool,
        survival_summary: str = "",
        survival_alert: bool = False,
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
            self._route_lbl.setText("● P2" if self._compact else "主控 P2")
            self._route_lbl.setStyleSheet(
                "background: rgba(56,189,248,45); color: #7DD3FC; border: 1px solid rgba(56,189,248,120);"
                "border-radius: 4px; padding: 1px 7px; font-weight: 700; font-size: 12px;"
            )
        else:
            self._route_lbl.setText("● P1" if self._compact else "主控 P1")
            self._route_lbl.setStyleSheet(
                "background: rgba(245,158,11,45); color: #FBBF24; border: 1px solid rgba(245,158,11,110);"
                "border-radius: 4px; padding: 1px 7px; font-weight: 700; font-size: 12px;"
            )

        if self._compact:
            self._follow_lbl.setText("● 跟隨" if follow_active else "○ 跟隨")
        else:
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

        show_macro = (not self._compact) or macro_active
        self._macro_sep.setVisible(show_macro)
        self._macro_lbl.setVisible(show_macro)
        self._macro_lbl.setText(
            macro_summary.replace("巨集: ", "") if self._compact else macro_summary
        )
        if macro_active:
            self._macro_lbl.setStyleSheet(
                "color: #FBBF24; font-weight: 700; font-size: 12px;"
            )
        else:
            self._macro_lbl.setStyleSheet("color: #8B96AD; font-size: 12px;")

        if survival_summary:
            self._surv_sep.setVisible(True)
            self._surv_lbl.setVisible(True)
            self._surv_lbl.setText(survival_summary)
            if survival_alert:
                self._surv_lbl.setStyleSheet(
                    "background: rgba(220,38,38,75); color: #FCA5A5; border: 1px solid rgba(248,113,113,150);"
                    "border-radius: 4px; padding: 1px 7px; font-weight: 700; font-size: 12px;"
                    "font-family: Consolas, monospace;"
                )
            else:
                self._surv_lbl.setStyleSheet(
                    "color: #4ADE80; font-weight: 700; font-size: 12px; font-family: Consolas, monospace;"
                )
        else:
            self._surv_sep.setVisible(False)
            self._surv_lbl.setVisible(False)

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
            self._dragged = False
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            self._dragged = True
            event.accept()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        if self._dragged and self._on_position_changed is not None:
            pos = self.pos()
            self._on_position_changed(pos.x(), pos.y())
        self._drag_pos = None
        self._dragged = False
