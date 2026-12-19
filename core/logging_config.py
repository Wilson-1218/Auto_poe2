"""應用程式 logging 初始化、輪替檔案日誌與全域閃退攔截（sys / threading / faulthandler）。"""

from __future__ import annotations

import faulthandler
import logging
import os
import platform
import sys
import threading
import traceback
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable, TextIO

from core.paths import app_base_dir

_LOG_MAX_BYTES = 2 * 1024 * 1024  # 單檔上限 2 MB
_LOG_BACKUP_COUNT = 3             # 最多保留 3 份歷史輪替日誌

_fault_file_handle: TextIO | None = None
_crash_callback: Callable[[Path, str], None] | None = None
_crash_hooks_installed: bool = False
_orig_sys_excepthook = sys.excepthook
_orig_threading_excepthook = getattr(threading, "excepthook", None)


def logs_dir() -> Path:
    """回傳應用程式日誌目錄（<app_base_dir>/logs）。"""
    return app_base_dir() / "logs"


def current_log_file() -> Path:
    """回傳主輪替日誌檔路徑（<app_base_dir>/logs/app.log）。"""
    return logs_dir() / "app.log"


def setup_logging(
    level: int | None = None,
    *,
    log_dir: Path | None = None,
) -> Path | None:
    """設定根 logger（同時輸出 stdout 與自動輪替檔 logs/app.log）；重複呼叫為 no-op。

    環境變數 ``AUTO_POE2_LOG_LEVEL``：DEBUG / INFO / WARNING / ERROR。
    """
    root = logging.getLogger()
    if root.handlers:
        return current_log_file()

    if level is None:
        name = os.environ.get("AUTO_POE2_LOG_LEVEL", "INFO").strip().upper()
        level = getattr(logging, name, logging.INFO)

    # 1. 主控台輸出（pythonw / PyInstaller console=False 時 sys.stdout 可能為 None）
    if sys.stdout is not None:
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(
            logging.Formatter("[%(name)s] %(levelname)s: %(message)s")
        )
        root.addHandler(stream_handler)

    # 2. 自動輪替檔案日誌（確保無黑窗模式與 .exe 仍完整留存除錯軌跡）
    log_file: Path | None = None
    try:
        target_dir = log_dir if log_dir is not None else logs_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        log_file = target_dir / "app.log"
        file_handler = RotatingFileHandler(
            str(log_file),
            maxBytes=_LOG_MAX_BYTES,
            backupCount=_LOG_BACKUP_COUNT,
            encoding="utf-8",
            delay=True,
        )
        file_handler.setFormatter(
            logging.Formatter(
                "%(asctime)s [%(levelname)s] [%(threadName)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        root.addHandler(file_handler)
    except Exception:
        log_file = None

    root.setLevel(level)
    return log_file


def write_crash_report(
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_tb,
    *,
    thread_name: str = "MainThread",
    log_dir: Path | None = None,
) -> tuple[Path | None, str]:
    """將未捕捉例外寫入獨立崩潰紀錄檔 logs/crash_YYYYMMDD_HHMMSS.log，回傳 (路徑, 完整文字)。"""
    now = datetime.now()
    tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    header = (
        f"=== Auto_POE2 Unhandled Exception ===\n"
        f"Timestamp : {now.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"Thread    : {thread_name}\n"
        f"Platform  : {platform.platform()}\n"
        f"Python    : {sys.version.splitlines()[0]}\n"
        f"Exception : {exc_type.__name__}: {exc_value}\n"
        f"=====================================\n\n"
    )
    full_text = header + tb_text

    target_dir = log_dir if log_dir is not None else logs_dir()
    crash_path: Path | None = None
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y%m%d_%H%M%S_%f")[:19]
        crash_path = target_dir / f"crash_{stamp}.log"
        crash_path.write_text(full_text, encoding="utf-8")
    except Exception:
        crash_path = None

    logging.getLogger("crash").critical(
        "未捕捉例外 (%s): %s\n%s", thread_name, exc_value, tb_text
    )
    return crash_path, full_text


def set_crash_callback(callback: Callable[[Path, str], None] | None) -> None:
    """註冊／更新未捕捉例外發生時的 UI 通知回呼（於主視窗建立後掛載）。"""
    global _crash_callback
    _crash_callback = callback


def install_crash_handlers(
    on_crash: Callable[[Path, str], None] | None = None,
    *,
    log_dir: Path | None = None,
) -> None:
    """安裝全域崩潰攔截器（sys.excepthook、threading.excepthook 與 faulthandler）。"""
    global _crash_callback, _crash_hooks_installed, _fault_file_handle

    if on_crash is not None:
        _crash_callback = on_crash
    if _crash_hooks_installed:
        return

    target_dir = log_dir if log_dir is not None else logs_dir()

    # 啟用原生 C/DLL 區段錯誤追蹤（例如 ctypes / 驅動層崩潰）
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        _fault_file_handle = (target_dir / "native_fault.log").open(
            "a", encoding="utf-8"
        )
        faulthandler.enable(file=_fault_file_handle, all_threads=True)
    except Exception:
        _fault_file_handle = None

    def _sys_hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            _orig_sys_excepthook(exc_type, exc_value, exc_tb)
            return
        crash_path, full_text = write_crash_report(
            exc_type,
            exc_value,
            exc_tb,
            thread_name=threading.current_thread().name,
            log_dir=target_dir,
        )
        if _crash_callback is not None and crash_path is not None:
            try:
                _crash_callback(crash_path, full_text)
            except Exception:
                pass
        _orig_sys_excepthook(exc_type, exc_value, exc_tb)

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit or args.exc_value is None:
            return
        t_name = args.thread.name if args.thread is not None else "UnknownThread"
        crash_path, full_text = write_crash_report(
            args.exc_type,
            args.exc_value,
            args.exc_traceback,
            thread_name=t_name,
            log_dir=target_dir,
        )
        if _crash_callback is not None and crash_path is not None:
            try:
                _crash_callback(crash_path, full_text)
            except Exception:
                pass
        if _orig_threading_excepthook is not None:
            _orig_threading_excepthook(args)

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook
    _crash_hooks_installed = True
