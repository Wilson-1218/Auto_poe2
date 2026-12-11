"""
ui/qt_utils.py
PySide6 Qt6 共用輔助工具：跨執行緒主執行緒派發（取代 Tkinter widget.after）、
OpenCV BGR → QPixmap 轉換、動態屬性樣式刷新與元件工廠。
"""

from __future__ import annotations

from typing import Callable

import cv2
import numpy as np
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QWidget

from core.paths import app_base_dir


class MainThreadDispatcher(QObject):
    """
    執行緒安全派發器：讓 keyboard / XInput / SDL / FollowController / MacroEngine
    等背景執行緒透過 Qt QueuedConnection 安全在 GUI 主執行緒執行回呼。
    """

    _invoke = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._invoke.connect(self._run, Qt.ConnectionType.QueuedConnection)

    def post(self, fn: Callable[[], None]) -> None:
        try:
            self._invoke.emit(fn)
        except RuntimeError:
            # Qt 視窗關閉／物件已釋放後，背景執行緒的收尾通知直接忽略
            pass

    @staticmethod
    def _run(fn: object) -> None:
        if callable(fn):
            fn()


def bgr_to_qpixmap(
    bgr: np.ndarray,
    target_w: int | None = None,
    target_h: int | None = None,
) -> QPixmap:
    """將 OpenCV BGR numpy 陣列快速轉為 QPixmap（免經 PIL 轉換）。"""
    if bgr is None or bgr.size == 0:
        return QPixmap()
    img = bgr
    if target_w is not None and target_h is not None and target_w > 0 and target_h > 0:
        if img.shape[1] != target_w or img.shape[0] != target_h:
            img = cv2.resize(img, (target_w, target_h), interpolation=cv2.INTER_AREA)
    rgb = np.ascontiguousarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    h, w, ch = rgb.shape
    qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg.copy())


def repolish(widget: QWidget) -> None:
    """修改動態 QSS property（如 active/variant）後立刻刷新元件外觀。"""
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def make_card(kind: str = "true") -> QFrame:
    """建立統一風格卡片容器（kind: 'true' | 'elev' | 'p1' | 'p2'）。"""
    frame = QFrame()
    frame.setProperty("card", kind)
    return frame


def make_divider() -> QFrame:
    line = QFrame()
    line.setProperty("divider", "true")
    return line


def make_label(text: str, role: str | None = None) -> QLabel:
    lbl = QLabel(text)
    if role:
        lbl.setProperty("role", role)
    return lbl


def set_button_variant(btn: QPushButton, variant: str) -> None:
    if btn.property("variant") == variant:
        return
    btn.setProperty("variant", variant)
    repolish(btn)


def load_app_icon() -> QIcon:
    """載入應用程式暗金徽章圖標（優先多解析度 .ico，退回 .png）。"""
    assets = app_base_dir() / "assets"
    for name in ("app_icon.ico", "app_icon.png"):
        p = assets / name
        if p.is_file():
            ico = QIcon(str(p))
            if not ico.isNull():
                return ico
    return QIcon()


def load_app_icon_pixmap(size: int = 38) -> QPixmap | None:
    """載入指定邊長之平滑縮放品牌徽章 QPixmap。"""
    p = app_base_dir() / "assets" / "app_icon.png"
    if not p.is_file():
        return None
    pm = QPixmap(str(p))
    if pm.isNull():
        return None
    return pm.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
