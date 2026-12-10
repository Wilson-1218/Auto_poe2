"""應用程式 logging 初始化。"""

from __future__ import annotations

import logging
import os
import sys


def setup_logging(level: int | None = None) -> None:
    """設定根 logger；重複呼叫為 no-op。

    環境變數 ``AUTO_POE2_LOG_LEVEL``：DEBUG / INFO / WARNING / ERROR。
    """
    root = logging.getLogger()
    if root.handlers:
        return
    if level is None:
        name = os.environ.get("AUTO_POE2_LOG_LEVEL", "INFO").strip().upper()
        level = getattr(logging, name, logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter("[%(name)s] %(levelname)s: %(message)s")
    )
    root.addHandler(handler)
    root.setLevel(level)
