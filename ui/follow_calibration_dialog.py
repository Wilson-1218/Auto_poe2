"""
ui/follow_calibration_dialog.py
PySide6 Qt6 一鍵校準對話框（1080p 原版 POE2）。
"""

from __future__ import annotations

from typing import Callable, Optional

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.qt_utils import bgr_to_qpixmap, make_card, make_label, set_button_variant
from vision.follow_types import DEFAULT_MINIMAP_REGION
from vision.hybrid_tracker import HybridFollowVision
from vision.shared_follow_vision import capture_screen_once


class FollowCalibrationDialog(QDialog):
    """1080p 原版 POE2 一鍵校準對話框（主畫面 P1/P2 + 小地圖 × 與牆壁預覽）。"""

    _SCR_W = 540
    _SCR_H = 304
    _MM_W = 300
    _MM_H = 228

    def __init__(
        self,
        parent: QWidget | None,
        *,
        minimap_region: Optional[dict[str, int]] = None,
        minimap_palette: str = "vanilla",
        capture_target: str = "auto",
        game_window_keyword: str = "Path of Exile",
        on_saved: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🎯 一鍵校準（支援 720p–4K / 多螢幕自動適配）")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        self._on_saved = on_saved
        self._capture_target = str(capture_target or "auto")
        self._game_window_keyword = str(game_window_keyword or "Path of Exile")
        self._vision = HybridFollowVision(
            minimap_region=dict(minimap_region or DEFAULT_MINIMAP_REGION),
            minimap_palette=minimap_palette,
        )
        self._last_frame: Optional[np.ndarray] = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        lay.addWidget(make_label("一鍵校準主畫面 P1/P2 標籤與原版小地圖", "h2"))
        lay.addWidget(
            make_label(
                "請讓 POE2 畫面同時看得到 P1、P2 與右上角小地圖，按「2 秒後擷取」切回遊戲即可自動縮放並辨識（免改遊戲檔）。",
                "muted",
            )
        )

        bar = QHBoxLayout()
        self._delay_btn = QPushButton("⏱ 2 秒後擷取遊戲畫面")
        set_button_variant(self._delay_btn, "gold")
        self._delay_btn.clicked.connect(self._capture_delayed)
        bar.addWidget(self._delay_btn)

        now_btn = QPushButton("📷 立即擷取")
        now_btn.clicked.connect(self._capture_now)
        bar.addWidget(now_btn)

        bar.addStretch()

        self._save_btn = QPushButton("💾 儲存模板並套用")
        set_button_variant(self._save_btn, "success")
        self._save_btn.setEnabled(False)
        self._save_btn.clicked.connect(self._save_templates)
        bar.addWidget(self._save_btn)
        lay.addLayout(bar)

        prev_row = QHBoxLayout()
        prev_row.setSpacing(10)

        scr_card = make_card("true")
        sl = QVBoxLayout(scr_card)
        sl.setContentsMargins(10, 8, 10, 10)
        sl.addWidget(make_label("主畫面 P1 / P2 偵測預覽", "muted"))
        self._scr_lbl = QLabel("尚未擷取畫面")
        self._scr_lbl.setFixedSize(self._SCR_W, self._SCR_H)
        self._scr_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scr_lbl.setStyleSheet("background: #0A0C10; border-radius: 6px; color: #64748B;")
        sl.addWidget(self._scr_lbl)
        prev_row.addWidget(scr_card)

        mm_card = make_card("true")
        ml = QVBoxLayout(mm_card)
        ml.setContentsMargins(10, 8, 10, 10)
        ml.addWidget(make_label("原版小地圖 × 與牆壁預覽（黃線＝牆壁）", "muted"))
        self._mm_lbl = QLabel("尚未擷取")
        self._mm_lbl.setFixedSize(self._MM_W, self._MM_H)
        self._mm_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._mm_lbl.setStyleSheet("background: #0A0C10; border-radius: 6px; color: #64748B;")
        ml.addWidget(self._mm_lbl)
        ml.addStretch()
        prev_row.addWidget(mm_card)
        lay.addLayout(prev_row)

        self._summary_lbl = make_label(
            "狀態：等待擷取（內建已附 1080p 預設模板，可直接測試或覆寫更新）", "mono"
        )
        lay.addWidget(self._summary_lbl)

    def _capture_delayed(self) -> None:
        self._delay_btn.setEnabled(False)
        self._delay_btn.setText("⏱ 2 秒後擷取…")
        QTimer.singleShot(2000, self._finish_delayed)

    def _finish_delayed(self) -> None:
        self._delay_btn.setEnabled(True)
        self._delay_btn.setText("⏱ 2 秒後擷取遊戲畫面")
        self._capture_now()

    def _capture_now(self) -> None:
        try:
            frame = capture_screen_once(
                capture_target=self._capture_target,
                game_window_keyword=self._game_window_keyword,
            )
        except Exception as exc:
            QMessageBox.critical(self, "擷取失敗", str(exc))
            return

        res = self._vision.calibrate_from_frame(frame, save_templates=False)
        self._last_frame = frame

        if res.preview_screen_bgr is not None:
            self._scr_lbl.setPixmap(
                bgr_to_qpixmap(res.preview_screen_bgr, self._SCR_W, self._SCR_H)
            )
        if res.preview_minimap_bgr is not None:
            self._mm_lbl.setPixmap(
                bgr_to_qpixmap(res.preview_minimap_bgr, self._MM_W, self._MM_H)
            )

        p1s = f"✓({res.p1_screen_conf:.2f})" if res.p1_screen_tag else "✗"
        p2s = f"✓({res.p2_screen_conf:.2f})" if res.p2_screen_tag else "✗"
        p1m = f"✓({res.p1_minimap_conf:.2f})" if res.p1_minimap else "✗"
        p2m = f"✓({res.p2_minimap_conf:.2f})" if res.p2_minimap else "✗"
        self._summary_lbl.setText(
            f"主畫面 P1:{p1s} P2:{p2s}  |  小地圖 P1:{p1m} P2:{p2m}  |  牆壁像素:{res.wall_pixels}"
        )
        any_hit = any(
            x is not None
            for x in (res.p1_screen_tag, res.p2_screen_tag, res.p1_minimap, res.p2_minimap)
        )
        self._save_btn.setEnabled(any_hit)

    def _save_templates(self) -> None:
        if self._last_frame is None:
            return
        res = self._vision.calibrate_from_frame(self._last_frame, save_templates=True)
        files = res.saved_files or []
        if not files:
            QMessageBox.warning(self, "未儲存", "沒有偵測到可儲存的 P1/P2 標記。")
            return
        if self._on_saved is not None:
            self._on_saved()
        QMessageBox.information(
            self,
            "校準完成",
            "已更新原生模板：\n" + "\n".join(f"• {name}" for name in files),
        )
