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


@dataclass(frozen=True)
class StickBinding:
    """
    描述一個搖桿方向綁定：鍵盤按鍵 -> 左搖桿軸方向。

    按下時將對應軸推向 direction（±1.0），釋放後歸零。
    多鍵同時按下時累加（但 clamp 在 ±1.0）。

    Attributes:
        controller_index: 目標手把索引 (0-based)。
        axis:      "LS_X"（左右）或 "LS_Y"（上下，+1.0 = 上）。
        direction: +1.0 或 -1.0。
    """
    controller_index: int
    axis: str       # "LS_X" | "LS_Y"
    direction: float  # +1.0 | -1.0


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

        # 搖桿方向鍵映射（鍵盤按鍵 → StickBinding）
        self._stick_bindings: dict[str, StickBinding] = {}
        self._held_stick: set[str] = set()   # 目前按住的搖桿鍵

        # 實體手把：獨立的映射表與按壓追蹤
        self._physical_bindings: dict[str, ButtonBinding] = {}
        self._held_physical: set[str] = set()
        self._physical_listener: PhysicalGamepadListener | None = None
        # 類比軸直通目標（預設 Controller 1，index=0）
        self._physical_analog_target: int = 0
        # 實體手把輸出強制導向虛擬槽（None=依綁定；1=強制虛擬控制器 2）
        self._physical_output_override: int | None = None
        # 實體手把雙槽同步：True 時數位與類比同時寫入所有虛擬手把
        self._physical_dual_sync: bool = False

    # ------------------------------------------------------------------
    # 公開 API
    # ------------------------------------------------------------------

    @property
    def physical_output_override(self) -> int | None:
        return self._physical_output_override

    @property
    def physical_dual_sync(self) -> bool:
        return self._physical_dual_sync

    def set_physical_output_override(self, index: int | None) -> None:
        """執行期覆寫實體手把的虛擬目標槽。僅允許 None 或 1（虛擬控制器 2）。"""
        if index is not None and index != 1:
            raise ValueError("physical_output_override 僅能為 None 或 1")
        self._physical_output_override = index

    def set_physical_dual_sync(self, enabled: bool) -> None:
        """執行期開關實體手把雙槽同步（同時映射至所有虛擬手把）。"""
        self._physical_dual_sync = enabled

    def flush_physical_held_state(self) -> None:
        """
        釋放所有實體側仍視為按住的按鈕（在兩支虛擬手把上各 release 一次），
        並將兩槽類比歸零；避免切換導向槽後殘留輸入。
        """
        if self._manager is None:
            self._held_physical.clear()
            return
        n = self._manager.count
        for code in list(self._held_physical):
            binding = self._physical_bindings.get(code)
            if binding is None:
                continue
            for ci in range(n):
                try:
                    self._manager.release_button(ci, binding.button)
                except Exception:
                    pass
        self._held_physical.clear()
        for ci in range(n):
            try:
                self._manager.set_analog_state(ci, 0, 0, 0, 0, 0, 0)
            except Exception:
                pass

    def _effective_physical_digital_target(self, binding: ButtonBinding) -> int:
        if self._physical_output_override is not None:
            return self._physical_output_override
        return binding.controller_index

    def _effective_physical_analog_target(self) -> int:
        if self._physical_output_override is not None:
            return self._physical_output_override
        return self._physical_analog_target

    def _physical_digital_targets(self, binding: ButtonBinding) -> list[int]:
        if self._physical_dual_sync and self._manager is not None:
            return list(range(self._manager.count))
        return [self._effective_physical_digital_target(binding)]

    def _physical_analog_targets(self) -> list[int]:
        if self._physical_dual_sync and self._manager is not None:
            return list(range(self._manager.count))
        return [self._effective_physical_analog_target()]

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

        # 搖桿方向鍵歸零
        affected_ctrls = {
            sb.controller_index for sb in self._stick_bindings.values()
        }
        self._held_stick.clear()
        for ci in affected_ctrls:
            self._apply_stick(ci)

        # 釋放實體手把殘留輸入（兩槽皆嘗試 release，並雙槽類比歸零）
        self.flush_physical_held_state()
        self._physical_output_override = None
        self._physical_dual_sync = False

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

    def reload_stick_bindings(self, bindings: dict[str, "StickBinding"]) -> None:
        """
        以新的搖桿方向映射字典完整取代目前規則。

        會先釋放所有搖桿軸（歸零），再套用新規則。
        可在監聽運行中安全呼叫。
        """
        # 歸零受影響的控制器
        affected = {sb.controller_index for sb in self._stick_bindings.values()}
        self._held_stick.clear()
        self._stick_bindings = dict(bindings)
        for ci in affected:
            self._apply_stick(ci)
        print(f"[InputMapper] 搖桿方向映射已更新（共 {len(self._stick_bindings)} 條）。")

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
            # 搖桿方向鍵也全部歸零
            affected = {sb.controller_index for sb in self._stick_bindings.values()}
            self._held_stick.clear()
            for ci in affected:
                self._apply_stick(ci)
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

        # 只處理已有綁定的按鍵（按鈕或搖桿）
        if key not in self._bindings and key not in self._stick_bindings:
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
        搖桿方向鍵同理：已按住則不重複觸發。
        """
        # 一般按鈕綁定
        if key in self._bindings:
            if key not in self._held_keys:
                self._held_keys.add(key)
                self._do_press(key)
            return

        # 搖桿方向鍵綁定
        if key in self._stick_bindings:
            if key not in self._held_stick:
                self._held_stick.add(key)
                self._apply_stick(self._stick_bindings[key].controller_index)

    def _handle_key_up(self, key: str) -> None:
        """
        處理 Key Up 事件：從 held set 中移除，並通知手把釋放按鈕。
        搖桿方向鍵釋放後重算軸值。
        """
        if key in self._bindings:
            self._held_keys.discard(key)
            self._do_release(key)
            return

        if key in self._stick_bindings:
            self._held_stick.discard(key)
            self._apply_stick(self._stick_bindings[key].controller_index)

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
    # 搖桿方向鍵輔助
    # ------------------------------------------------------------------

    def _compute_ls(self, controller_index: int) -> tuple[float, float]:
        """
        根據目前按住的搖桿鍵，計算指定控制器左搖桿的 (x, y) 值。

        多鍵疊加（例如同時按上+右 → x=+1, y=+1），
        相反方向互相抵消（上+下 → y=0）。
        """
        x = y = 0.0
        for key, sb in self._stick_bindings.items():
            if sb.controller_index != controller_index:
                continue
            if key not in self._held_stick:
                continue
            if sb.axis == "LS_X":
                x += sb.direction
            elif sb.axis == "LS_Y":
                y += sb.direction
        return max(-1.0, min(1.0, x)), max(-1.0, min(1.0, y))

    def _apply_stick(self, controller_index: int) -> None:
        """重新計算並套用左搖桿位置至指定控制器。"""
        if self._manager is None:
            return
        x, y = self._compute_ls(controller_index)
        try:
            self._manager.joystick_move(controller_index, x=x, y=y, stick="left")
        except Exception as e:
            print(f"[InputMapper] 搖桿更新失敗 (ctrl={controller_index})：{e}")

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
        for ci in self._physical_digital_targets(binding):
            try:
                self._manager.press_button(
                    controller_index=ci,
                    button=binding.button,
                )
            except Exception as e:
                print(f"[InputMapper] 實體 press 失敗 (code='{code}', ctrl={ci})：{e}")

    def _do_physical_release(self, code: str) -> None:
        """透過 GamepadManager 釋放實體手把映射的虛擬按鈕。"""
        binding = self._physical_bindings.get(code)
        if binding is None:
            return
        for ci in self._physical_digital_targets(binding):
            try:
                self._manager.release_button(
                    controller_index=ci,
                    button=binding.button,
                )
            except Exception as e:
                print(f"[InputMapper] 實體 release 失敗 (code='{code}', ctrl={ci})：{e}")

    def _on_physical_analog(self, state: AnalogState) -> None:
        """
        PhysicalGamepadListener 的類比軸 callback（在輪詢執行緒中呼叫）。

        將實體手把的搖桿與板機數值直通寫入虛擬手把，
        目標由 _effective_physical_analog_target() 決定（含執行期覆寫）。
        暫停模式下靜默忽略。
        """
        if self._paused:
            return
        if self._manager is None:
            return
        for ci in self._physical_analog_targets():
            try:
                self._manager.set_analog_state(
                    controller_index=ci,
                    left_x=state.left_x,
                    left_y=state.left_y,
                    right_x=state.right_x,
                    right_y=state.right_y,
                    left_trigger=state.left_trigger,
                    right_trigger=state.right_trigger,
                )
            except Exception as e:
                print(f"[InputMapper] analog passthrough 失敗 (ctrl={ci})：{e}")
