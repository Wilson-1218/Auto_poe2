"""
ui/stash_calib_dialog.py
PySide6 Qt6 倉庫頁點位快速校準視窗（1080p 基準座標，支援多解析度自動反算）。
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core.display_utils import REF_SCREEN_H, resolve_capture_rect
from core.grid_layout import STASH_DROPDOWN_TABS_1080
from core.mk_automation import get_cursor_pos
from ui.qt_utils import make_label, set_button_variant

_TAB_META: tuple[tuple[str, str], ...] = (
    ("waystone_map", "🗺 地圖倉（取 RAW T15 換界石）"),
    ("currency", "💰 通貨倉（點金／崇高／混沌／瓦爾）"),
    ("ritual", "🕯 祭祀倉（取混沌預兆與歸還）"),
    ("waystone_folder", "📂 WayStones 資料夾（1～6 頁分類歸位）"),
)


class StashTabCalibDialog(QDialog):
    """一鍵倒數抓取 4 個倉庫頁座標，換算為 1080p 通用基準座標並儲存。"""

    def __init__(
        self,
        *,
        tabs_1080: dict[str, tuple[int, int]],
        capture_target: str = "auto",
        game_window_keyword: str = "Path of Exile",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._capture_target = capture_target
        self._game_keyword = game_window_keyword
        self._spins: dict[str, tuple[QSpinBox, QSpinBox]] = {}
        self._capturing_key: Optional[str] = None
        self._countdown_rem: int = 0

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_tick)

        self.setWindowTitle("📍 校準倉庫頁切換點位（相容任意解析度）")
        self.resize(620, 320)
        self.setModal(True)

        self._build_ui(tabs_1080)

    def result_tabs_1080(self) -> dict[str, tuple[int, int]]:
        return {
            key: (int(sx.value()), int(sy.value()))
            for key, (sx, sy) in self._spins.items()
        }

    def _build_ui(self, tabs_1080: dict[str, tuple[int, int]]) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        lay.addWidget(make_label("請先在 POE2 倉庫介面把右側「倉庫頁清單」釘選鎖定（🔒）", "h2"))
        lay.addWidget(
            make_label(
                "點擊任一列右側的「🎯 3秒抓點」後，把滑鼠移到該倉庫頁名稱上即可自動換算並記錄座標。",
                "muted",
            )
        )

        grid = QGridLayout()
        grid.setSpacing(8)
        grid.addWidget(make_label("倉庫頁用途", "muted"), 0, 0)
        grid.addWidget(make_label("1080p X", "muted"), 0, 1)
        grid.addWidget(make_label("1080p Y", "muted"), 0, 2)
        grid.addWidget(make_label("一鍵錄製", "muted"), 0, 3)

        for row_idx, (key, title) in enumerate(_TAB_META, start=1):
            dx, dy = tabs_1080.get(key) or STASH_DROPDOWN_TABS_1080[key]
            grid.addWidget(make_label(title), row_idx, 0)
            sx = QSpinBox()
            sx.setRange(0, 1920)
            sx.setValue(int(dx))
            sx.setMaximumWidth(82)
            sy = QSpinBox()
            sy.setRange(0, 1080)
            sy.setValue(int(dy))
            sy.setMaximumWidth(82)
            self._spins[key] = (sx, sy)
            grid.addWidget(sx, row_idx, 1)
            grid.addWidget(sy, row_idx, 2)

            cap_btn = QPushButton("🎯 3秒抓點")
            set_button_variant(cap_btn, "ghost")
            cap_btn.clicked.connect(lambda _c=False, k=key: self._start_capture(k))
            grid.addWidget(cap_btn, row_idx, 3)
        lay.addLayout(grid)

        self._status_lbl = make_label("待命：預設已套用你截圖的 1080p 座標，若順序變動再重新抓點即可。", "muted")
        self._status_lbl.setWordWrap(True)
        lay.addWidget(self._status_lbl)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        rst = QPushButton("↺ 還原預設座標")
        set_button_variant(rst, "ghost")
        rst.clicked.connect(self._reset_defaults)
        foot.addWidget(rst)
        foot.addStretch()

        cancel_btn = QPushButton("取消")
        set_button_variant(cancel_btn, "ghost")
        cancel_btn.clicked.connect(self.reject)
        foot.addWidget(cancel_btn)

        ok_btn = QPushButton("💾 套用點位")
        set_button_variant(ok_btn, "gold")
        ok_btn.clicked.connect(self.accept)
        foot.addWidget(ok_btn)
        lay.addLayout(foot)

    def _start_capture(self, key: str) -> None:
        self._capturing_key = key
        self._countdown_rem = 3
        self._status_lbl.setText(f"⏱ 請立即把滑鼠停在對應倉庫頁上… {self._countdown_rem} 秒後抓取！")
        self._timer.start()

    def _on_tick(self) -> None:
        self._countdown_rem -= 1
        if self._countdown_rem > 0:
            self._status_lbl.setText(f"⏱ 請保持滑鼠不動… {self._countdown_rem} 秒後抓取！")
            return
        self._timer.stop()
        key = self._capturing_key
        self._capturing_key = None
        if not key or key not in self._spins:
            return
        mx, my = get_cursor_pos()
        rect = resolve_capture_rect(self._capture_target, game_keyword=self._game_keyword)
        sl = float(rect.get("left", 0))
        st = float(rect.get("top", 0))
        sy = max(0.2, float(rect.get("height", REF_SCREEN_H)) / float(REF_SCREEN_H))
        rx = max(0, min(1920, int(round((mx - sl) / sy))))
        ry = max(0, min(1080, int(round((my - st) / sy))))
        sx, sy_sp = self._spins[key]
        sx.setValue(rx)
        sy_sp.setValue(ry)
        self._status_lbl.setText(f"✓ 已抓取螢幕 ({mx}, {my}) → 換算 1080p 基準 ({rx}, {ry})！")

    def _reset_defaults(self) -> None:
        for key, (dx, dy) in STASH_DROPDOWN_TABS_1080.items():
            if key in self._spins:
                self._spins[key][0].setValue(int(dx))
                self._spins[key][1].setValue(int(dy))
        self._status_lbl.setText("已還原預設截圖座標。")

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)
