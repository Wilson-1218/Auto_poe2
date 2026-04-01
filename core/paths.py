"""
執行檔與專案根目錄解析。

開發時：專案根 = 含 main.py 的目錄。
PyInstaller onedir：專案根 = 含 Auto_POE2.exe 的資料夾（與 _internal 同層）。
"""

from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def app_base_dir() -> Path:
    """可寫入設定、使用者資源所屬的「應用程式根目錄」。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent
