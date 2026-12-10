"""
ui/capture_region_picker.py
PySide6 Qt6 全桌面截圖與滑鼠拖曳框選對話框（取得小地圖 minimap_region）。
"""

from __future__ import annotations

import cv2
import mss
import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.qt_utils import bgr_to_qpixmap, make_label, set_button_variant

_MAX_CANVAS_W = 940
_MAX_CANVAS_H = 580


def grab_virtual_desktop_bgr() -> tuple[np.ndarray, int, int, int, int]:
    """以 mss 擷取 monitors[0]（整個虛擬桌面）。"""
    with mss.mss() as sct:
        mon = sct.monitors[0]
        raw = sct.grab(mon)
        bgra = np.asarray(raw, dtype=np.uint8)
    bgr = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
    h, w = bgr.shape[:2]
    return bgr, int(mon["left"]), int(mon["top"]), int(w), int(h)


class _DragCanvas(QLabel):
    def __init__(self, pixmap: QPixmap, on_changed) -> None:
        super().__init__()
        self.setPixmap(pixmap)
        self.setFixedSize(pixmap.size())
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._p0: QPoint | None = None
        self._p1: QPoint | None = None
        self._on_changed = on_changed

    @property
    def selection_rect(self) -> QRect | None:
        if self._p0 is None or self._p1 is None:
            return None
        r = QRect(self._p0, self._p1).normalized()
        if r.width() < 4 or r.height() < 4:
            return None
        return r

    def clear_selection(self) -> None:
        self._p0 = None
        self._p1 = None
        self._on_changed(False)
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._p0 = event.position().toPoint()
            self._p1 = self._p0
            self._on_changed(False)
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._p0 is not None and event.buttons() & Qt.MouseButton.LeftButton:
            pt = event.position().toPoint()
            self._p1 = QPoint(
                max(0, min(self.width() - 1, pt.x())),
                max(0, min(self.height() - 1, pt.y())),
            )
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._p0 is not None:
            pt = event.position().toPoint()
            self._p1 = QPoint(
                max(0, min(self.width() - 1, pt.x())),
                max(0, min(self.height() - 1, pt.y())),
            )
            self._on_changed(self.selection_rect is not None)
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        rect = self.selection_rect
        if rect is None:
            return
        painter = QPainter(self)
        painter.setPen(QPen(QColor("#D8A956"), 2))
        painter.fillRect(rect, QColor(216, 169, 86, 40))
        painter.drawRect(rect)


class CaptureRegionPickerDialog(QDialog):
    """拖曳框選小地圖區域的 Qt6 對話框。"""

    def __init__(
        self,
        parent: QWidget | None,
        bgr_full: np.ndarray,
        monitor_left: int,
        monitor_top: int,
        title: str = "框選原版右上角小地圖區域",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        self._mon_left = monitor_left
        self._mon_top = monitor_top
        self._h0, self._w0 = bgr_full.shape[:2]
        scale = min(_MAX_CANVAS_W / max(self._w0, 1), _MAX_CANVAS_H / max(self._h0, 1), 1.0)
        self._dw = max(1, int(round(self._w0 * scale)))
        self._dh = max(1, int(round(self._h0 * scale)))
        self.selected_region: dict[str, int] | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)
        lay.addWidget(make_label("拖曳滑鼠框選右上角小地圖範圍，完成後按「套用」。Esc 取消。", "muted"))

        pm = bgr_to_qpixmap(bgr_full, self._dw, self._dh)
        self._canvas = _DragCanvas(pm, self._on_sel_changed)
        lay.addWidget(self._canvas, alignment=Qt.AlignmentFlag.AlignCenter)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._apply_btn = QPushButton("✓ 套用框選")
        set_button_variant(self._apply_btn, "gold")
        self._apply_btn.setEnabled(False)
        self._apply_btn.clicked.connect(self._on_apply)
        btn_row.addWidget(self._apply_btn)

        reset_btn = QPushButton("重選")
        set_button_variant(reset_btn, "ghost")
        reset_btn.clicked.connect(self._canvas.clear_selection)
        btn_row.addWidget(reset_btn)

        cancel_btn = QPushButton("取消")
        set_button_variant(cancel_btn, "ghost")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)

    def _on_sel_changed(self, valid: bool) -> None:
        self._apply_btn.setEnabled(valid)

    def _on_apply(self) -> None:
        r = self._canvas.selection_rect
        if r is None:
            return
        ox0 = max(0, min(self._w0 - 1, int(r.left() * self._w0 / self._dw)))
        oy0 = max(0, min(self._h0 - 1, int(r.top() * self._h0 / self._dh)))
        ox1 = max(ox0 + 1, min(self._w0, int((r.right() + 1) * self._w0 / self._dw)))
        oy1 = max(oy0 + 1, min(self._h0, int((r.bottom() + 1) * self._h0 / self._dh)))
        self.selected_region = {
            "left": self._mon_left + ox0,
            "top": self._mon_top + oy0,
            "width": ox1 - ox0,
            "height": oy1 - oy0,
        }
        self.accept()
