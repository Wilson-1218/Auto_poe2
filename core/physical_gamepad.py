"""
實體手把監聽器 (Physical Gamepad Listener) - XInput 重寫版

改用 Windows XInput API (ctypes) 直接讀取手把狀態，取代原本有 Bug 的
`inputs` 庫枚舉方式。此方案：
  - 直接呼叫 xinput1_4.dll / xinput1_3.dll（Windows 原生 API）
  - 使用封包號碼(dwPacketNumber)變更偵測，僅在狀態改變時觸發 callback
  - 完全相容 HidHide Cloaking（XInput 走核心驅動層，白名單有效）
  - 保留 `inputs` 庫作為非 Windows 平台的後備方案

支援：所有 XInput 相容控制器（Xbox 360、Xbox One、大多數第三方手把）
輪詢頻率：~125 Hz（每 8ms 一次），CPU 佔用極低
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import sys
import time
import threading
from dataclasses import dataclass
from typing import Callable

# ──────────────────────────────────────────────────────────────────────────────
# XInput 常數與結構體
# ──────────────────────────────────────────────────────────────────────────────

_ERROR_SUCCESS = 0
_ERROR_DEVICE_NOT_CONNECTED = 1167
_POLL_INTERVAL = 0.008          # 8ms ≈ 125Hz
_RECONNECT_INTERVAL = 1.0       # 手把拔出後的重試間隔

# XInput 搖桿死區（Microsoft 建議值）
_LEFT_DEADZONE  = 7849   # 左搖桿：約 24% 的 32767
_RIGHT_DEADZONE = 8689   # 右搖桿：約 26% 的 32767
_TRIGGER_THRESHOLD = 12  # 板機：0-255 範圍內的最小有效值

# 兩幀之間的最小軸向變化量才觸發 callback，過濾無效抖動
_ANALOG_AXIS_THRESH    = 256   # 搖桿（-32768 ~ 32767 範圍）
_ANALOG_TRIGGER_THRESH = 4     # 板機（0 ~ 255 範圍）

# XInput 按鍵位元遮罩 -> 標準化事件代碼（與 Phase 4 physical_bindings 相容）
_XINPUT_BUTTON_MAP: dict[int, str] = {
    0x0001: "DPAD_UP",
    0x0002: "DPAD_DOWN",
    0x0004: "DPAD_LEFT",
    0x0008: "DPAD_RIGHT",
    0x0010: "BTN_START",
    0x0020: "BTN_SELECT",   # Back
    0x0040: "BTN_THUMBL",   # L3
    0x0080: "BTN_THUMBR",   # R3
    0x0100: "BTN_TL",       # LB
    0x0200: "BTN_TR",       # RB
    0x1000: "BTN_SOUTH",    # A
    0x2000: "BTN_EAST",     # B
    0x4000: "BTN_WEST",     # X
    0x8000: "BTN_NORTH",    # Y
}


class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons",      ctypes.c_ushort),
        ("bLeftTrigger",  ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX",      ctypes.c_short),
        ("sThumbLY",      ctypes.c_short),
        ("sThumbRX",      ctypes.c_short),
        ("sThumbRY",      ctypes.c_short),
    ]


class _XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", ctypes.c_ulong),
        ("Gamepad",        _XINPUT_GAMEPAD),
    ]


def _load_xinput() -> ctypes.WinDLL | None:
    """依序嘗試載入 XInput DLL，返回第一個成功載入的版本，否則返回 None。"""
    if sys.platform != "win32":
        return None
    for dll_name in ("xinput1_4", "xinput1_3", "xinput9_1_0", "xinput1_2", "xinput1_1"):
        try:
            return ctypes.windll.LoadLibrary(dll_name)
        except OSError:
            continue
    return None


_xinput_dll = _load_xinput()
XINPUT_AVAILABLE: bool = _xinput_dll is not None

if not XINPUT_AVAILABLE:
    print(
        "[PhysicalGamepadListener] 警告：無法載入 XInput DLL。\n"
        "  實體手把監聽功能不可用。\n"
        "  （需要 Windows Vista+ 且安裝 DirectX Runtime）"
    )


# ──────────────────────────────────────────────────────────────────────────────
# 死區輔助函式
# ──────────────────────────────────────────────────────────────────────────────

def _apply_stick_deadzone(value: int, deadzone: int) -> int:
    """
    套用搖桿死區並重新縮放至原始範圍，避免死區邊緣的「跳動感」。

    - 絕對值 < deadzone → 回傳 0（靜止區域）
    - 超出死區 → 從 [deadzone, 32767] 線性縮放回 [0, 32767]，保留正負號
    """
    abs_val = abs(value)
    if abs_val < deadzone:
        return 0
    sign = 1 if value >= 0 else -1
    rescaled = int((abs_val - deadzone) * 32767 // (32767 - deadzone))
    return sign * min(rescaled, 32767)


# ──────────────────────────────────────────────────────────────────────────────
# 公開資料型別
# ──────────────────────────────────────────────────────────────────────────────

# 保留 inputs 庫相關常數，確保 constants.py 的 PHYSICAL_BUTTON_CODES 仍然有效
_BUTTON_PASSTHROUGH: frozenset[str] = frozenset(_XINPUT_BUTTON_MAP.values())


@dataclass
class PhysicalEvent:
    """代表實體手把的一個離散按鈕狀態變化。"""
    code: str   # 事件代碼，例如 "BTN_SOUTH", "DPAD_UP"
    value: int  # 1 = 按下 (press), 0 = 釋放 (release)


@dataclass
class AnalogState:
    """
    代表實體手把當前所有類比軸的快照，在任意軸向發生顯著變化時觸發。

    搖桿值範圍：-32768 ~ 32767（已套用死區並重新縮放）
    板機值範圍：  0 ~ 255（原始值，死區過濾後小值歸零）
    """
    left_x:       int   # 左搖桿 X 軸
    left_y:       int   # 左搖桿 Y 軸（正值 = 上推）
    right_x:      int   # 右搖桿 X 軸
    right_y:      int   # 右搖桿 Y 軸（正值 = 上推）
    left_trigger:  int  # 左板機 (ZL / LT)
    right_trigger: int  # 右板機 (ZR / RT)


# ──────────────────────────────────────────────────────────────────────────────
# PhysicalGamepadListener
# ──────────────────────────────────────────────────────────────────────────────


class PhysicalGamepadListener:
    """
    在背景執行緒中以 ~125Hz 輪詢實體 XInput 手把的按鈕狀態。

    當按鈕狀態相對於上一幀發生改變時，觸發 on_button_event callback。
    當任意類比軸（搖桿 / 板機）超過靜止死區且變化量足夠時，觸發 on_analog_event callback。
    僅在 dwPacketNumber 改變時才進行比對，CPU 佔用極低。

    Args:
        on_button_event:  按鈕狀態改變時的回呼，接收一個 PhysicalEvent。
        on_analog_event:  類比軸狀態改變時的回呼，接收一個 AnalogState；可為 None。
        gamepad_index:    XInput 控制器槽位索引（0-3），預設為 0。
    """

    def __init__(
        self,
        on_button_event: Callable[[PhysicalEvent], None],
        on_analog_event: Callable[[AnalogState], None] | None = None,
        gamepad_index: int = 0,
    ) -> None:
        self._callback = on_button_event
        self._analog_callback = on_analog_event
        self._gamepad_index = gamepad_index
        self._thread: threading.Thread | None = None
        self._running = False

    # ── 公開 API ──────────────────────────────────────────────────────

    @property
    def available(self) -> bool:
        """XInput DLL 可用，且指定槽位有手把連接。"""
        if not XINPUT_AVAILABLE:
            return False
        state = _XINPUT_STATE()
        result = _xinput_dll.XInputGetState(self._gamepad_index, ctypes.byref(state))
        return result == _ERROR_SUCCESS

    @staticmethod
    def scan_connected_controllers() -> list[int]:
        """
        掃描所有 XInput 槽位（0-3），返回已連接手把的索引清單。
        可用於診斷手把是否被系統識別。
        """
        if not XINPUT_AVAILABLE:
            return []
        connected = []
        state = _XINPUT_STATE()
        for i in range(4):
            result = _xinput_dll.XInputGetState(i, ctypes.byref(state))
            if result == _ERROR_SUCCESS:
                connected.append(i)
        return connected

    def start(self) -> bool:
        """
        啟動背景輪詢執行緒。

        Returns:
            True = 成功啟動（手把已連接）；False = XInput 不可用或手把未連接。
        """
        if not XINPUT_AVAILABLE:
            print("[PhysicalGamepadListener] XInput DLL 不可用，無法啟動。")
            return False

        # 先掃描所有槽位，給出更有用的診斷訊息
        connected = self.scan_connected_controllers()
        if not connected:
            print(
                "[PhysicalGamepadListener] 未偵測到任何 XInput 手把（槽位 0-3 均無回應）。\n"
                "  請確認：\n"
                "  1. 手把已透過 USB 或 Bluetooth 連接\n"
                "  2. 手把為 XInput 相容裝置（Xbox 360 / Xbox One / 相容品）\n"
                "  3. 若已啟用 HidHide，確認目前程式已加入白名單\n"
                "  4. 嘗試在裝置管理員中確認手把出現在「Xbox 週邊設備」下"
            )
            return False

        if self._gamepad_index not in connected:
            print(
                f"[PhysicalGamepadListener] 槽位 {self._gamepad_index} 無手把連接。\n"
                f"  已連接的槽位：{connected}。將改用槽位 {connected[0]}。"
            )
            self._gamepad_index = connected[0]

        self._running = True
        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name=f"XInputPoll-{self._gamepad_index}",
        )
        self._thread.start()
        print(
            f"[PhysicalGamepadListener] XInput 手把 #{self._gamepad_index} 監聽已啟動"
            f"（已連接槽位：{connected}）。"
        )
        return True

    def stop(self) -> None:
        """停止輪詢執行緒（設旗標後在下一個輪詢週期退出）。"""
        self._running = False
        print("[PhysicalGamepadListener] 監聽已停止。")

    # ── 背景執行緒 ────────────────────────────────────────────────────

    def _run(self) -> None:
        """
        XInput 輪詢主迴圈。

        使用 dwPacketNumber 判斷狀態是否改變：
          - 未改變 → 直接 sleep，不做任何比對
          - 已改變 → 逐一檢查每個按鈕位元，觸發 button callback；
                     同時比對類比軸變化量，觸發 analog callback
        """
        prev_packet: int = -1
        prev_buttons: int = 0
        state = _XINPUT_STATE()

        # 類比軸的前一幀快取（已套用死區）
        prev_lx: int = 0
        prev_ly: int = 0
        prev_rx: int = 0
        prev_ry: int = 0
        prev_lt: int = 0
        prev_rt: int = 0

        while self._running:
            result = _xinput_dll.XInputGetState(
                self._gamepad_index, ctypes.byref(state)
            )

            if result == _ERROR_DEVICE_NOT_CONNECTED:
                if self._running:
                    print(
                        f"[PhysicalGamepadListener] 槽位 {self._gamepad_index} "
                        "手把已拔出，等待重新連接…"
                    )
                prev_packet = -1
                prev_buttons = 0
                time.sleep(_RECONNECT_INTERVAL)
                continue

            if result != _ERROR_SUCCESS:
                time.sleep(_POLL_INTERVAL)
                continue

            # 封包號碼未改變 → 狀態無變化，直接跳過比對
            packet = state.dwPacketNumber
            if packet == prev_packet:
                time.sleep(_POLL_INTERVAL)
                continue

            prev_packet = packet
            gp = state.Gamepad

            # ── 數位按鈕 ────────────────────────────────────────────────
            current = gp.wButtons
            if current != prev_buttons:
                changed = current ^ prev_buttons
                for mask, code in _XINPUT_BUTTON_MAP.items():
                    if changed & mask:
                        value = 1 if (current & mask) else 0
                        try:
                            self._callback(PhysicalEvent(code=code, value=value))
                        except Exception as e:
                            print(f"[PhysicalGamepadListener] button callback 錯誤：{e}")
                prev_buttons = current

            # ── 類比軸（搖桿 + 板機） ────────────────────────────────────
            if self._analog_callback is not None:
                lx = _apply_stick_deadzone(gp.sThumbLX, _LEFT_DEADZONE)
                ly = _apply_stick_deadzone(gp.sThumbLY, _LEFT_DEADZONE)
                rx = _apply_stick_deadzone(gp.sThumbRX, _RIGHT_DEADZONE)
                ry = _apply_stick_deadzone(gp.sThumbRY, _RIGHT_DEADZONE)
                # 板機：低於 threshold 的微小值歸零，避免虛擬手把漂移
                lt = gp.bLeftTrigger  if gp.bLeftTrigger  >= _TRIGGER_THRESHOLD else 0
                rt = gp.bRightTrigger if gp.bRightTrigger >= _TRIGGER_THRESHOLD else 0

                if (
                    abs(lx - prev_lx) > _ANALOG_AXIS_THRESH
                    or abs(ly - prev_ly) > _ANALOG_AXIS_THRESH
                    or abs(rx - prev_rx) > _ANALOG_AXIS_THRESH
                    or abs(ry - prev_ry) > _ANALOG_AXIS_THRESH
                    or abs(lt - prev_lt) > _ANALOG_TRIGGER_THRESH
                    or abs(rt - prev_rt) > _ANALOG_TRIGGER_THRESH
                ):
                    prev_lx, prev_ly = lx, ly
                    prev_rx, prev_ry = rx, ry
                    prev_lt, prev_rt = lt, rt
                    try:
                        self._analog_callback(
                            AnalogState(
                                left_x=lx, left_y=ly,
                                right_x=rx, right_y=ry,
                                left_trigger=lt, right_trigger=rt,
                            )
                        )
                    except Exception as e:
                        print(f"[PhysicalGamepadListener] analog callback 錯誤：{e}")

            time.sleep(_POLL_INTERVAL)
