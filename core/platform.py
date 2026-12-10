"""Windows 平台工具（權限檢查等）。"""

from __future__ import annotations

import ctypes
import sys


def is_admin() -> bool:
    """目前行程是否以系統管理員身分執行（僅 Windows 有意義）。"""
    if sys.platform != "win32":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False
