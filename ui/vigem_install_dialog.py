"""
ui/vigem_install_dialog.py
PySide6 Qt6 非阻塞 ViGEmBus 一鍵自動安裝進度對話框。
"""

from __future__ import annotations

import threading
import webbrowser
from typing import Optional

from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.vigem_installer import (
    VIGEM_RELEASES_PAGE,
    VIGEM_VERSION,
    InstallResult,
    find_local_installer,
    install_vigembus,
)
from ui.qt_utils import MainThreadDispatcher, make_label, set_button_variant


class VigemInstallDialog(QDialog):
    """背景執行 ViGEmBus 離線／線上校驗安裝並即時顯示進度。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"⚡ 一鍵自動安裝 ViGEmBus v{VIGEM_VERSION}")
        self.setMinimumWidth(480)
        self.setModal(True)

        self._dispatcher = MainThreadDispatcher(self)
        self._running = False
        self.result_info: Optional[InstallResult] = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        lay.addWidget(make_label(f"自動安裝 ViGEmBus v{VIGEM_VERSION} 虛擬手把驅動", "h2"))

        has_local = find_local_installer(require_sha256=True) is not None
        mode_hint = (
            "已偵測到本機隨附的官方簽章安裝檔（離線模式，免下載）。點擊下方開始後，請於 Windows 權限視窗點「是」完成自動安裝。"
            if has_local
            else "將自動從官方 GitHub Release 下載簽章安裝檔並進行 SHA-256 完整性校驗，隨後呼叫 Windows 權限視窗自動靜默安裝。"
        )
        desc = make_label(mode_hint, "muted")
        desc.setWordWrap(True)
        lay.addWidget(desc)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        lay.addWidget(self._progress)

        self._status_lbl = QLabel("準備就緒，點擊「開始安裝」即可自動完成。")
        self._status_lbl.setWordWrap(True)
        self._status_lbl.setStyleSheet("color: #CBD5E1; font-size: 12px;")
        lay.addWidget(self._status_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        manual_btn = QPushButton("🌐 手動開啟下載頁")
        set_button_variant(manual_btn, "ghost")
        manual_btn.clicked.connect(lambda: webbrowser.open(VIGEM_RELEASES_PAGE))
        btn_row.addWidget(manual_btn)

        btn_row.addStretch()

        self._start_btn = QPushButton("⚡ 開始自動安裝")
        set_button_variant(self._start_btn, "gold")
        self._start_btn.clicked.connect(self._begin_install)
        btn_row.addWidget(self._start_btn)

        self._close_btn = QPushButton("關閉")
        self._close_btn.clicked.connect(self.reject)
        btn_row.addWidget(self._close_btn)
        lay.addLayout(btn_row)

    def start_immediately(self) -> None:
        """供外部彈窗確認後直接啟動安裝。"""
        self._begin_install()

    def _begin_install(self) -> None:
        if self._running:
            return
        self._running = True
        self._start_btn.setEnabled(False)
        self._close_btn.setEnabled(False)
        self._progress.setRange(0, 0)  # 脈衝進度條
        self._status_lbl.setStyleSheet("color: #F3D18E; font-size: 12px;")
        self._status_lbl.setText("正在檢查驅動安裝檔…")

        t = threading.Thread(target=self._worker, daemon=True, name="ViGEmInstaller")
        t.start()

    def _worker(self) -> None:
        def _on_status(msg: str) -> None:
            self._dispatcher.post(lambda m=msg: self._update_status(m))

        def _on_progress(done: int, total: int) -> None:
            self._dispatcher.post(lambda d=done, tot=total: self._update_progress(d, tot))

        res = install_vigembus(
            silent=True,
            on_status=_on_status,
            on_progress=_on_progress,
        )
        self._dispatcher.post(lambda r=res: self._finish(r))

    def _update_status(self, msg: str) -> None:
        self._status_lbl.setText(msg)
        if "準備啟動安裝" in msg or "驗證" in msg:
            self._progress.setRange(0, 0)

    def _update_progress(self, done: int, total: int) -> None:
        if total > 0:
            pct = min(100, int(done * 100 / total))
            if self._progress.maximum() == 0:
                self._progress.setRange(0, 100)
            self._progress.setValue(pct)
            mb_done = done / (1024 * 1024)
            mb_tot = total / (1024 * 1024)
            self._status_lbl.setText(
                f"正在下載官方 ViGEmBus v{VIGEM_VERSION}：{mb_done:.1f} / {mb_tot:.1f} MB ({pct}%)"
            )

    def _finish(self, res: InstallResult) -> None:
        self._running = False
        self.result_info = res
        self._progress.setRange(0, 100)
        self._progress.setValue(100 if res.ok else 0)
        self._close_btn.setEnabled(True)

        if res.ok:
            self._status_lbl.setStyleSheet("color: #4ADE80; font-weight: 600; font-size: 12px;")
            self._status_lbl.setText(f"✓ {res.message}")
            self._close_btn.setText("完成")
            set_button_variant(self._close_btn, "success")
            self._close_btn.clicked.disconnect()
            self._close_btn.clicked.connect(self.accept)
        else:
            color = "#FBBF24" if res.cancelled else "#F87171"
            self._status_lbl.setStyleSheet(f"color: {color}; font-size: 12px;")
            self._status_lbl.setText(f"✕ {res.message}")
            self._start_btn.setEnabled(True)
            self._start_btn.setText("↻ 重試安裝")

    def closeEvent(self, event) -> None:
        if self._running:
            event.ignore()
            return
        super().closeEvent(event)
