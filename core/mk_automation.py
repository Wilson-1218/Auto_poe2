"""
core/mk_automation.py
安全 Windows 滑鼠＋鍵盤自動操作底層（純 64 位元安全 ctypes SendInput + 剪貼簿讀取）。

三重防失控安全閥：
  1. 緊急停止旗標（stop_event，可綁定全域 F12）：任何延遲與點擊前即時中止
  2. 前景視窗保護（foreground_guard）：切出 POE2 視窗立即安全中止
  3. 滑鼠移動緊急接管（Fail-Safe）：若偵測到玩家手動移動滑鼠超過門檻，立即拋出 SafetyAbortError

支援多螢幕負座標（MOUSEEVENTF_VIRTUALDESK），可直接配合 core/grid_layout.py 與 core/item_parser.py。
"""

from __future__ import annotations

import logging
import math
import random
import sys
import threading
import time
from typing import Callable, Optional

from core.foreground_guard import is_game_window_foreground

logger = logging.getLogger(__name__)

# Windows SendInput 常數
_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1

_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_VIRTUALDESK = 0x4000
_MOUSEEVENTF_ABSOLUTE = 0x8000

_KEYEVENTF_KEYUP = 0x0002

_VK_CONTROL = 0x11
_VK_SHIFT = 0x10
_VK_MENU = 0x12      # Alt
_VK_C = 0x43

_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002

_CLIPBOARD_SENTINEL = "__AUTO_POE2_CLIP_EMPTY__"


class SafetyAbortError(RuntimeError):
    """觸發安全閥（F12 急停、切離遊戲視窗或玩家手動移動滑鼠）時拋出。"""


def get_cursor_pos() -> tuple[int, int]:
    """讀取目前 Windows 滑鼠物理座標（非 Windows 回傳 (0, 0)）。"""
    if sys.platform != "win32":
        return (0, 0)
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    pt = wintypes.POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return (0, 0)


def get_clipboard_text(*, retries: int = 4) -> str:
    """安全讀取 Windows 剪貼簿純文字（支援 Unicode 繁中，64 位元指標安全）。"""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    for _ in range(max(1, retries)):
        if user32.OpenClipboard(None):
            try:
                if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
                    return ""
                handle = user32.GetClipboardData(_CF_UNICODETEXT)
                if not handle:
                    return ""
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    return ""
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    kernel32.GlobalUnlock(handle)
            finally:
                user32.CloseClipboard()
        time.sleep(0.01)
    return ""


def set_clipboard_text(text: str, *, retries: int = 4) -> bool:
    """安全寫入 Windows 剪貼簿純文字（Unicode UTF-16LE）。"""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    raw = (text + "\0").encode("utf-16-le")
    for _ in range(max(1, retries)):
        if user32.OpenClipboard(None):
            hmem = None
            try:
                user32.EmptyClipboard()
                hmem = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(raw))
                if not hmem:
                    return False
                ptr = kernel32.GlobalLock(hmem)
                if not ptr:
                    kernel32.GlobalFree(hmem)
                    return False
                try:
                    ctypes.memmove(ptr, raw, len(raw))
                finally:
                    kernel32.GlobalUnlock(hmem)
                if not user32.SetClipboardData(_CF_UNICODETEXT, hmem):
                    kernel32.GlobalFree(hmem)
                    return False
                hmem = None  # 系統已接管記憶體所有權
                return True
            finally:
                user32.CloseClipboard()
        time.sleep(0.01)
    return False


def _send_win_inputs(inputs: list) -> None:
    if sys.platform != "win32" or not inputs:
        return
    import ctypes

    user32 = ctypes.windll.user32
    arr_t = inputs[0].__class__ * len(inputs)
    arr = arr_t(*inputs)
    user32.SendInput(len(inputs), ctypes.byref(arr), ctypes.sizeof(inputs[0]))


def _make_win_input_structs():
    """延遲建構 Win32 INPUT ctypes 結構（確保 64 位元 union 大小精確）。"""
    import ctypes
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

    return _INPUT, _MOUSEINPUT, _KEYBDINPUT


class MKAutomationController:
    """
    帶三重安全閥的滑鼠＋鍵盤自動操作控制器。

    供未來自動祭祀、半自動做裝與換界石自動洗詞分類共用；
    測試環境可注入自訂 get_cursor_fn / focus_check_fn / clipboard 函式免觸碰真實桌面。
    """

    def __init__(
        self,
        *,
        stop_event: Optional[threading.Event] = None,
        require_game_focus: bool = True,
        game_window_keyword: str = "Path of Exile",
        failsafe_move_px: float = 35.0,
        get_cursor_fn: Optional[Callable[[], tuple[int, int]]] = None,
        focus_check_fn: Optional[Callable[[str], bool]] = None,
    ) -> None:
        self.stop_event = stop_event or threading.Event()
        self.require_game_focus = bool(require_game_focus)
        self.game_window_keyword = str(game_window_keyword or "Path of Exile")
        self.failsafe_move_px = max(0.0, float(failsafe_move_px))
        self._get_cursor = get_cursor_fn or get_cursor_pos
        self._focus_check = focus_check_fn or is_game_window_foreground
        self._expected_pos: Optional[tuple[int, int]] = None

    def reset_session(self) -> None:
        """開始新一輪自動任務前重置預期滑鼠位置。"""
        self._expected_pos = None

    def check_safety(self) -> None:
        """
        檢查三重安全閥：F12 急停、前景視窗、玩家手動移動滑鼠。
        任一違規即拋出 SafetyAbortError。
        """
        if self.stop_event.is_set():
            raise SafetyAbortError("收到緊急停止訊號，已中止鍵鼠自動化。")

        if self.require_game_focus and not self._focus_check(self.game_window_keyword):
            raise SafetyAbortError("POE2 視窗已離開前景，已自動中止操作。")

        if self.failsafe_move_px > 0.0 and self._expected_pos is not None:
            cur_x, cur_y = self._get_cursor()
            exp_x, exp_y = self._expected_pos
            if math.hypot(cur_x - exp_x, cur_y - exp_y) > self.failsafe_move_px:
                raise SafetyAbortError("偵測到手動移動滑鼠，已立即交還控制權並中止操作。")

    def sleep_jitter(self, base_sec: float, *, jitter_ratio: float = 0.18) -> None:
        """帶微小隨機抖動的可中斷等待（每 10ms 檢查停止事件）。"""
        if base_sec <= 0:
            self.check_safety()
            return
        delta = base_sec * max(0.0, jitter_ratio)
        dur = max(0.005, base_sec + random.uniform(-delta, delta))
        deadline = time.perf_counter() + dur
        while True:
            self.check_safety()
            rem = deadline - time.perf_counter()
            if rem <= 0:
                break
            self.stop_event.wait(min(0.015, rem))

    def move_to(self, x: int, y: int, *, jitter_px: int = 2) -> tuple[int, int]:
        """將游標移動至指定物理像素（支援多螢幕負座標），並記錄 Fail-Safe 基準點。"""
        self.check_safety()
        tx = int(x) + (random.randint(-jitter_px, jitter_px) if jitter_px > 0 else 0)
        ty = int(y) + (random.randint(-jitter_px, jitter_px) if jitter_px > 0 else 0)

        if sys.platform == "win32":
            import ctypes

            user32 = ctypes.windll.user32
            vx = int(user32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
            vy = int(user32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
            vw = max(1, int(user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)))
            vh = max(1, int(user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)))

            # 正規化至 [0, 65535] 虛擬桌面座標
            nx = int(round((tx - vx) * 65535.0 / max(1, vw - 1)))
            ny = int(round((ty - vy) * 65535.0 / max(1, vh - 1)))
            nx = max(0, min(65535, nx))
            ny = max(0, min(65535, ny))

            INPUT, MOUSEINPUT, _ = _make_win_input_structs()
            inp = INPUT(
                type=_INPUT_MOUSE,
                mi=MOUSEINPUT(
                    dx=nx,
                    dy=ny,
                    mouseData=0,
                    dwFlags=_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK,
                    time=0,
                    dwExtraInfo=0,
                ),
            )
            _send_win_inputs([inp])

        self._expected_pos = (tx, ty)
        return (tx, ty)

    def _send_key_vk(self, vk: int, *, key_up: bool = False) -> None:
        if sys.platform != "win32":
            return
        INPUT, _, KEYBDINPUT = _make_win_input_structs()
        flags = _KEYEVENTF_KEYUP if key_up else 0
        inp = INPUT(
            type=_INPUT_KEYBOARD,
            ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0),
        )
        _send_win_inputs([inp])

    def click(
        self,
        x: int,
        y: int,
        *,
        button: str = "left",
        ctrl: bool = False,
        shift: bool = False,
        jitter_px: int = 2,
    ) -> None:
        """安全移動並點擊指定座標（支援左／右鍵與 Ctrl / Shift 修飾鍵）。"""
        self.move_to(x, y, jitter_px=jitter_px)
        self.sleep_jitter(0.025)

        if ctrl:
            self._send_key_vk(_VK_CONTROL, key_up=False)
        if shift:
            self._send_key_vk(_VK_SHIFT, key_up=False)
        if ctrl or shift:
            self.sleep_jitter(0.015)

        try:
            self.check_safety()
            if sys.platform == "win32":
                INPUT, MOUSEINPUT, _ = _make_win_input_structs()
                down_flag = _MOUSEEVENTF_RIGHTDOWN if button == "right" else _MOUSEEVENTF_LEFTDOWN
                up_flag = _MOUSEEVENTF_RIGHTUP if button == "right" else _MOUSEEVENTF_LEFTUP
                _send_win_inputs(
                    [INPUT(type=_INPUT_MOUSE, mi=MOUSEINPUT(0, 0, 0, down_flag, 0, 0))]
                )
                self.sleep_jitter(0.022)
                _send_win_inputs(
                    [INPUT(type=_INPUT_MOUSE, mi=MOUSEINPUT(0, 0, 0, up_flag, 0, 0))]
                )
        finally:
            if shift:
                self._send_key_vk(_VK_SHIFT, key_up=True)
            if ctrl:
                self._send_key_vk(_VK_CONTROL, key_up=True)

    def shift_click_sequence(
        self,
        orb_pos: tuple[int, int],
        targets: list[tuple[int, int]],
        *,
        delay_sec: float = 0.085,
        jitter_px: int = 2,
    ) -> int:
        """
        右鍵拿起通貨後按住 Shift 依序左鍵連點所有目標格（大幅加速批次製作換界石）。
        無論中途是否觸發急停或安全閥，finally 皆保證立即放開 Shift 鍵。
        """
        if not targets:
            return 0
        self.click(orb_pos[0], orb_pos[1], button="right", jitter_px=jitter_px)
        self.sleep_jitter(max(0.06, delay_sec))

        clicked = 0
        self._send_key_vk(_VK_SHIFT, key_up=False)
        try:
            self.sleep_jitter(0.02)
            for tx, ty in targets:
                self.move_to(tx, ty, jitter_px=jitter_px)
                self.sleep_jitter(0.022)
                self.check_safety()
                if sys.platform == "win32":
                    INPUT, MOUSEINPUT, _ = _make_win_input_structs()
                    _send_win_inputs(
                        [INPUT(type=_INPUT_MOUSE, mi=MOUSEINPUT(0, 0, 0, _MOUSEEVENTF_LEFTDOWN, 0, 0))]
                    )
                    self.sleep_jitter(0.02)
                    _send_win_inputs(
                        [INPUT(type=_INPUT_MOUSE, mi=MOUSEINPUT(0, 0, 0, _MOUSEEVENTF_LEFTUP, 0, 0))]
                    )
                clicked += 1
                self.sleep_jitter(delay_sec)
        finally:
            self._send_key_vk(_VK_SHIFT, key_up=True)
        return clicked

    def copy_item_at(
        self,
        x: int,
        y: int,
        *,
        detailed: bool = True,
        retries: int = 2,
        wait_timeout_sec: float = 0.16,
    ) -> Optional[str]:
        """
        移至指定格並送出 Ctrl+Alt+C（detailed=True，含前後綴與階層）或 Ctrl+C，
        安全讀取回傳的 POE2 物品文字（內建清空哨兵避免誤讀上一格舊資料）。
        """
        self.move_to(x, y, jitter_px=2)
        self.sleep_jitter(0.03)

        for _ in range(max(1, retries)):
            self.check_safety()
            set_clipboard_text(_CLIPBOARD_SENTINEL)
            self._send_key_vk(_VK_CONTROL, key_up=False)
            if detailed:
                self._send_key_vk(_VK_MENU, key_up=False)
            try:
                time.sleep(0.012)
                self._send_key_vk(_VK_C, key_up=False)
                time.sleep(0.015)
                self._send_key_vk(_VK_C, key_up=True)
            finally:
                if detailed:
                    self._send_key_vk(_VK_MENU, key_up=True)
                self._send_key_vk(_VK_CONTROL, key_up=True)

            deadline = time.perf_counter() + wait_timeout_sec
            while time.perf_counter() < deadline:
                self.check_safety()
                txt = get_clipboard_text()
                if txt and txt != _CLIPBOARD_SENTINEL:
                    return txt
                time.sleep(0.012)

        return None
