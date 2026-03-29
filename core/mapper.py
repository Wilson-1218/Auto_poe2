"""
輸入映射器 (Input Mapper)
Phase 2 & 4 - 鍵盤攔截與映射 + 實體手把整合

同時支援兩種輸入來源：
  1. 鍵盤 (keyboard 庫 hook)
  2. 實體手把 (PhysicalGamepadListener callback)

依賴：keyboard (pip install keyboard)
注意：在 Windows 上執行需要系統管理員權限。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import keyboard
import vgamepad as vg

from core.physical_gamepad import AnalogState, PhysicalEvent, PhysicalGamepadListener

if TYPE_CHECKING:
    from core.gamepad_manager import GamepadManager


@dataclass(frozen=True)
class ButtonBinding:
    """
    描述一個按鍵綁定：鍵盤按鍵 -> 虛擬手把按鈕。

    Attributes:
        controller_index: 目標手把索引 (0-based)。
        button: vgamepad 按鈕常數 (XUSB_BUTTON)。
    """
    controller_index: int
    button: int


# 預設映射表：鍵盤名稱（小寫）-> ButtonBinding
# keyboard 庫使用的按鍵名稱參考：https://github.com/boppreh/keyboard#api
DEFAULT_BINDINGS: dict[str, ButtonBinding] = {
    "w":     ButtonBinding(controller_index=0, button=vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_UP),
    "s":     ButtonBinding(controller_index=0, button=vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_DOWN),
    "space": ButtonBinding(controller_index=0, button=vg.XUSB_BUTTON.XUSB_GAMEPAD_A),
}


class InputMapper:
    """
    鍵盤輸入映射器。

    透過 keyboard 庫全域監聽按鍵事件，依照映射表將 Key Down / Key Up
    事件轉發給 GamepadManager，驅動對應的虛擬手把按鈕。

    長按防重複機制：
        OS 在按鍵長按時會持續發送 key_down 事件（key repeat）。
        本類別使用 `_held_keys` set 追蹤「已傳送 press 訊號」的按鍵，
        確保每次物理按下只送出一次 press，直到真正釋放後才重置。
    """

    def __init__(
        self,
        gamepad_manager: GamepadManager,
        bindings: dict[str, ButtonBinding] | None = None,
    ) -> None:
        """
        初始化映射器。

        Args:
            gamepad_manager: 已初始化的 GamepadManager 實例（依賴注入）。
            bindings: 自訂映射表；若為 None 則套用 DEFAULT_BINDINGS。
        """
        self._manager = gamepad_manager
        self._bindings: dict[str, ButtonBinding] = (
            dict(bindings) if bindings is not None else dict(DEFAULT_BINDINGS)
        )
        # 鍵盤：追蹤已送出 press 訊號的按鍵（過濾 OS key repeat）
        self._held_keys: set[str] = set()
        self._listening = False
        # 暫停旗標：設為 True 時忽略所有鍵盤事件（用於 GUI 按鍵捕獲期間）
        self._paused: bool = False

        # 實體手把：獨立的映射表與按壓追蹤
        self._physical_bindings: dict[str, ButtonBinding] = {}
        self._held_physical: set[str] = set()
        self._physical_listener: PhysicalGamepadListener | None = None
        # 類比軸直通目標（預設 Controller 1，index=0）
        self._physical_analog_target: int = 0

    # ------------------------------------------------------------------
    # 公開 API
    # ------------------------------------------------------------------

    def add_binding(self, key: str, binding: ButtonBinding) -> None:
        """
        新增或覆蓋一條映射規則（可在監聽啟動後動態變更）。

        Args:
            key: 鍵盤按鍵名稱（小寫），例如 "a", "space", "left shift"。
            binding: 對應的 ButtonBinding。
        """
        self._bindings[key.lower()] = binding
        print(f"[InputMapper] 綁定已更新：'{key}' -> Controller {binding.controller_index + 1} 按鈕 {binding.button}")

    def remove_binding(self, key: str) -> None:
        """
        移除一條映射規則。

        Args:
            key: 要移除的鍵盤按鍵名稱。
        """
        removed = self._bindings.pop(key.lower(), None)
        if removed:
            print(f"[InputMapper] 已移除綁定：'{key}'")

    def start(self) -> None:
        """
        開始全域監聽鍵盤事件，並（若已設定）啟動實體手把監聽。

        使用 keyboard.hook() 以非阻塞方式掛載事件回呼，
        呼叫後立即返回，程式需另行阻塞（例如 GUI mainloop）。
        """
        if self._listening:
            print("[InputMapper] 已在監聽中，忽略重複呼叫。")
            return

        keyboard.hook(self._on_keyboard_event)
        self._listening = True

        # 啟動實體手把監聽（若已設定）
        if self._physical_listener is not None:
            self._physical_listener.start()

        print("[InputMapper] 鍵盤監聽已啟動。")
        print("[InputMapper] 目前映射規則：")
        for key, binding in self._bindings.items():
            print(f"  '{key}' -> Controller {binding.controller_index + 1} | 按鈕代碼 {binding.button}")
        if self._physical_bindings:
            print("[InputMapper] 實體手把映射規則：")
            for code, binding in self._physical_bindings.items():
                print(f"  [{code}] -> Controller {binding.controller_index + 1} | 按鈕代碼 {binding.button}")
        print()

    def stop(self) -> None:
        """
        停止所有監聽並重置虛擬手把殘留輸入。
        """
        if not self._listening:
            return

        keyboard.unhook_all()
        self._listening = False

        # 停止實體手把監聽
        if self._physical_listener is not None:
            self._physical_listener.stop()

        # 釋放鍵盤殘留輸入
        for key in list(self._held_keys):
            self._do_release(key)
        self._held_keys.clear()

        # 釋放實體手把殘留輸入
        for code in list(self._held_physical):
            self._do_physical_release(code)
        self._held_physical.clear()

        # 類比軸歸零，避免虛擬手把搖桿/板機殘留在最後位置
        try:
            if self._manager is not None:
                self._manager.set_analog_state(
                    self._physical_analog_target, 0, 0, 0, 0, 0, 0
                )
        except Exception:
            pass

        print("[InputMapper] 鍵盤監聽已停止。")

    def reload_bindings(self, bindings: dict[str, ButtonBinding]) -> None:
        """
        以新的鍵盤映射字典完整取代目前的所有規則。

        會先釋放所有仍處於按下狀態的按鈕，再套用新規則，
        避免舊按鈕殘留輸入。可在監聽運行中安全呼叫。
        """
        for key in list(self._held_keys):
            self._do_release(key)
        self._held_keys.clear()
        self._bindings = dict(bindings)
        print(f"[InputMapper] 鍵盤映射已更新（共 {len(self._bindings)} 條）。")

    def reload_physical_bindings(
        self, bindings: dict[str, ButtonBinding]
    ) -> None:
        """
        以新的實體手把映射字典完整取代目前規則。
        key 為 PhysicalEvent.code（例如 "BTN_SOUTH", "DPAD_UP"）。
        """
        for code in list(self._held_physical):
            self._do_physical_release(code)
        self._held_physical.clear()
        self._physical_bindings = dict(bindings)
        print(f"[InputMapper] 實體映射已更新（共 {len(self._physical_bindings)} 條）。")

    def set_physical_listener(
        self, listener: PhysicalGamepadListener | None
    ) -> None:
        """
        設定實體手把監聽器。

        若模擬已在運行中，新監聽器會立即啟動；
        舊監聽器會先被停止。
        """
        if self._physical_listener is not None and self._listening:
            self._physical_listener.stop()
        self._physical_listener = listener
        if listener is not None and self._listening:
            listener.start()

    @property
    def paused(self) -> bool:
        """是否處於暫停狀態（暫停時忽略所有鍵盤事件）。"""
        return self._paused

    @paused.setter
    def paused(self, value: bool) -> None:
        """
        設定暫停狀態。

        暫停時若有按鍵正在被按住，會先釋放所有手把輸入，
        避免在 GUI 按鍵捕獲期間遺留輸入訊號。
        """
        if value and not self._paused:
            # 進入暫停：釋放所有已按下的虛擬按鈕
            for key in list(self._held_keys):
                self._do_release(key)
            self._held_keys.clear()
        self._paused = value

    # ------------------------------------------------------------------
    # 內部事件處理
    # ------------------------------------------------------------------

    def _on_keyboard_event(self, event: keyboard.KeyboardEvent) -> None:
        """
        keyboard.hook() 的統一回呼，依事件類型分派至 press / release。

        Args:
            event: keyboard 庫提供的 KeyboardEvent 物件。
        """
        # 暫停模式（如 GUI 按鍵捕獲期間）：忽略所有事件
        if self._paused:
            return

        key = event.name.lower() if event.name else ""

        if key not in self._bindings:
            return

        if event.event_type == keyboard.KEY_DOWN:
            self._handle_key_down(key)
        elif event.event_type == keyboard.KEY_UP:
            self._handle_key_up(key)

    def _handle_key_down(self, key: str) -> None:
        """
        處理 Key Down 事件。

        若該按鍵已在 `_held_keys` 中，代表這是 OS 的 key repeat 事件，
        直接忽略，避免重複向手把發送 press 訊號。
        """
        if key in self._held_keys:
            # OS key repeat，靜默忽略
            return

        self._held_keys.add(key)
        self._do_press(key)

    def _handle_key_up(self, key: str) -> None:
        """
        處理 Key Up 事件：從 held set 中移除，並通知手把釋放按鈕。
        """
        self._held_keys.discard(key)
        self._do_release(key)

    def _do_press(self, key: str) -> None:
        """實際呼叫 GamepadManager 執行 press 動作。"""
        binding = self._bindings.get(key)
        if binding is None:
            return
        try:
            self._manager.press_button(
                controller_index=binding.controller_index,
                button=binding.button,
            )
        except Exception as e:
            print(f"[InputMapper] press 失敗 (key='{key}')：{e}")

    def _do_release(self, key: str) -> None:
        """實際呼叫 GamepadManager 執行 release 動作。"""
        binding = self._bindings.get(key)
        if binding is None:
            return
        try:
            self._manager.release_button(
                controller_index=binding.controller_index,
                button=binding.button,
            )
        except Exception as e:
            print(f"[InputMapper] release 失敗 (key='{key}')：{e}")

    # ------------------------------------------------------------------
    # 實體手把事件處理
    # ------------------------------------------------------------------

    def _on_physical_event(self, event: PhysicalEvent) -> None:
        """
        PhysicalGamepadListener 的 callback（在 inputs 內部執行緒呼叫）。

        與鍵盤事件處理邏輯相同：
          - value=1 且非重複 -> 記錄 + press
          - value=0          -> 移除記錄 + release
        暫停模式下靜默忽略。
        """
        if self._paused:
            return

        code = event.code
        if code not in self._physical_bindings:
            return

        if event.value == 1:
            if code not in self._held_physical:
                self._held_physical.add(code)
                self._do_physical_press(code)
        elif event.value == 0:
            self._held_physical.discard(code)
            self._do_physical_release(code)

    def _do_physical_press(self, code: str) -> None:
        """透過 GamepadManager 按下實體手把映射的虛擬按鈕。"""
        binding = self._physical_bindings.get(code)
        if binding is None:
            return
        try:
            self._manager.press_button(
                controller_index=binding.controller_index,
                button=binding.button,
            )
        except Exception as e:
            print(f"[InputMapper] 實體 press 失敗 (code='{code}')：{e}")

    def _do_physical_release(self, code: str) -> None:
        """透過 GamepadManager 釋放實體手把映射的虛擬按鈕。"""
        binding = self._physical_bindings.get(code)
        if binding is None:
            return
        try:
            self._manager.release_button(
                controller_index=binding.controller_index,
                button=binding.button,
            )
        except Exception as e:
            print(f"[InputMapper] 實體 release 失敗 (code='{code}')：{e}")

    def _on_physical_analog(self, state: AnalogState) -> None:
        """
        PhysicalGamepadListener 的類比軸 callback（在輪詢執行緒中呼叫）。

        將實體手把的搖桿與板機數值直通寫入虛擬手把，
        目標控制器由 _physical_analog_target 決定（預設 index=0）。
        暫停模式下靜默忽略。
        """
        if self._paused:
            return
        if self._manager is None:
            return
        try:
            self._manager.set_analog_state(
                controller_index=self._physical_analog_target,
                left_x=state.left_x,
                left_y=state.left_y,
                right_x=state.right_x,
                right_y=state.right_y,
                left_trigger=state.left_trigger,
                right_trigger=state.right_trigger,
            )
        except Exception as e:
            print(f"[InputMapper] analog passthrough 失敗：{e}")
