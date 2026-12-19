"""
Auto_POE2 2.0 — 虛擬手把模擬器 (Virtual Gamepad & Co-op Companion)
程式入口點（PySide6 Qt6）。

執行方式：
  python main.py          # 建議以系統管理員身分執行，確保 keyboard 全局 hook 正常運作
"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from core.logging_config import install_crash_handlers, set_crash_callback, setup_logging
from ui.app_window import AppWindow
from ui.qt_utils import load_app_icon
from ui.theme import APP_STYLESHEET


def _enable_windows_dpi_awareness() -> None:
    """
    啟用 Per-Monitor DPI Awareness v2，確保高 DPI（125%/150%/200%）筆電與 2K/4K 螢幕下
    Win32 視窗座標與 mss 物理像素擷取完全一致。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        user32 = ctypes.windll.user32
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        # Windows 8.1 / 舊版備援
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def _set_windows_app_id() -> None:
    """設定 Windows AppUserModelID，確保工作列顯示專屬圖標而非預設 Python 圖標。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "AutoPOE2.VirtualGamepad.2.0"
        )
    except Exception:
        pass


def _parse_initial_page(argv: list[str]) -> str | None:
    """解析選配的 --page <key> 參數（供「一鍵重啟程式」自動回到原分頁）。"""
    for i, arg in enumerate(argv[1:], start=1):
        if arg == "--page" and i + 1 < len(argv):
            return argv[i + 1].strip()
        if arg.startswith("--page="):
            return arg.split("=", 1)[1].strip()
    return None


def main() -> None:
    setup_logging()
    install_crash_handlers()
    _enable_windows_dpi_awareness()
    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName("Auto_POE2 2.0")
    app.setStyleSheet(APP_STYLESHEET)

    icon = load_app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    window = AppWindow(initial_page=_parse_initial_page(sys.argv))
    set_crash_callback(window.notify_unhandled_crash)
    window.show()
    try:
        sys.exit(app.exec())
    finally:
        set_crash_callback(None)


if __name__ == "__main__":
    main()
