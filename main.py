"""
Auto_POE2 2.0 — 虛擬手把模擬器 (Virtual Gamepad & Co-op Companion)
程式入口點（PySide6 Qt6）。

執行方式：
  python main.py          # 建議以系統管理員身分執行，確保 keyboard 全局 hook 正常運作
"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from core.logging_config import setup_logging
from ui.app_window import AppWindow
from ui.theme import APP_STYLESHEET


def main() -> None:
    setup_logging()
    app = QApplication(sys.argv)
    app.setApplicationName("Auto_POE2 2.0")
    app.setStyleSheet(APP_STYLESHEET)

    window = AppWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
