"""
ui/follow_debug_window.py
PySide6 Qt6 置頂小地圖路徑偵錯視窗。
"""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from automation.follow_controller import STATUS_COLOR, STATUS_TEXT, FollowState
from ui.qt_utils import bgr_to_qpixmap, make_label, set_button_variant


class FollowDebugWindow(QWidget):
    """置頂顯示單一跟隨槽的即時小地圖疊圖、路徑與座標。"""

    _IMG_W = 320
    _IMG_H = 236

    def __init__(
        self,
        slot_index: int,
        *,
        on_stop_requested: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__()
        self._slot_index = slot_index
        self._on_stop_requested = on_stop_requested
        self.setWindowTitle(f"自動跟隨（跟隨 {slot_index + 1}）— 路徑預覽")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setStyleSheet("background-color: #0D0F13; color: #E8ECF4;")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        top = QHBoxLayout()
        self._status_lbl = QLabel(" 跟隨中 ")
        self._status_lbl.setStyleSheet(
            "background: #1A5A20; color: #FFFFFF; border-radius: 4px; padding: 2px 8px; font-weight: 700;"
        )
        top.addWidget(self._status_lbl)
        self._meta_lbl = make_label("FPS: — | 距離: — px | 訊號: —", "mono")
        top.addWidget(self._meta_lbl, 1)
        lay.addLayout(top)

        self._img_lbl = QLabel("等待第一幀畫面…")
        self._img_lbl.setFixedSize(self._IMG_W, self._IMG_H)
        self._img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_lbl.setStyleSheet(
            "background: #080A0E; border: 1px solid #252B37; border-radius: 6px; color: #64748B;"
        )
        lay.addWidget(self._img_lbl)

        bot = QHBoxLayout()
        self._pos_lbl = make_label("自身：—  目標：—", "mono")
        bot.addWidget(self._pos_lbl, 1)
        stop_btn = QPushButton("⏹ 停止跟隨")
        set_button_variant(stop_btn, "danger")
        stop_btn.clicked.connect(self._request_stop)
        bot.addWidget(stop_btn)
        lay.addLayout(bot)

    def _request_stop(self) -> None:
        if self._on_stop_requested is not None:
            self._on_stop_requested()
        self.hide()

    def update_state(self, state: FollowState) -> None:
        txt = STATUS_TEXT.get(state.status, state.status)
        bg = STATUS_COLOR.get(state.status, STATUS_COLOR["stopped"])[0]
        self._status_lbl.setText(f" {txt} ")
        self._status_lbl.setStyleSheet(
            f"background: {bg}; color: #FFFFFF; border-radius: 4px; padding: 2px 8px; font-weight: 700;"
        )
        self._meta_lbl.setText(
            f"FPS: {state.fps:.1f} | 距離: {state.distance:.0f}px | {state.source.upper()}"
        )
        self._pos_lbl.setText(
            f"自身:{state.self_screen_pos or state.self_pos or '—'}  "
            f"目標:{state.target_screen_pos or state.target_pos or '—'}"
        )
        if state.frame_bgr is not None:
            self._img_lbl.setPixmap(
                bgr_to_qpixmap(state.frame_bgr, self._IMG_W, self._IMG_H)
            )
