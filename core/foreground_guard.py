"""
core/foreground_guard.py
Windows 前景視窗標題偵測（純 ctypes，零額外依賴）。
用於「僅在 POE2 視窗為前景時運作」保護：Alt+Tab 切去查市集／PoB 時自動暫停跟隨、保命與連動巨集。
"""

from __future__ import annotations

import sys


def get_foreground_window_title() -> str:
    """取得目前 Windows 前景視窗標題（非 Windows 平台回傳空字串）。"""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [
            wintypes.HWND,
            wintypes.LPWSTR,
            ctypes.c_int,
        ]
        user32.GetWindowTextW.restype = ctypes.c_int
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value
    except Exception:
        return ""


def is_game_window_foreground(
    keyword: str = "Path of Exile",
    *,
    title: str | None = None,
) -> bool:
    """
    判斷前景視窗標題是否包含指定遊戲關鍵字（不區分大小寫）。
    支援以逗號分隔多個關鍵字（例如 "Path of Exile 2, Path of Exile"）。
    """
    kw_raw = (keyword or "").strip()
    if not kw_raw:
        return True
    cur_title = (
        get_foreground_window_title() if title is None else str(title)
    ).lower()
    if not cur_title:
        return False
    tokens = [t.strip().lower() for t in kw_raw.split(",") if t.strip()]
    return any(tok in cur_title for tok in tokens)
