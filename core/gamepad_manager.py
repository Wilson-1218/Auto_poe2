"""
虛擬手把管理器 (Virtual Gamepad Manager)
Phase 1 - 概念驗證

依賴：vgamepad (需安裝 ViGEm Bus Driver)
安裝：pip install vgamepad
"""

from __future__ import annotations

import logging
import threading

import vgamepad as vg

logger = logging.getLogger(__name__)


class GamepadManager:
    """
    管理多個虛擬 Xbox 360 手把的核心類別。

    負責初始化、操作與釋放虛擬手把資源。
    預設創建 2 個獨立的虛擬控制器 (Controller 1 & Controller 2)。
    所有寫入操作以執行緒鎖保護，供映射/巨集/跟隨並行存取。
    """

    JOYSTICK_MAX = 32767
    JOYSTICK_MIN = -32768

    def __init__(self, count: int = 2):
        self.count = count
        self.gamepads: list[vg.VX360Gamepad] = []
        self._lock = threading.RLock()
        self._closed = False
        self._initialize_gamepads()

    def _initialize_gamepads(self) -> None:
        logger.info("正在初始化 %d 個虛擬手把…", self.count)
        try:
            for i in range(self.count):
                gamepad = vg.VX360Gamepad()
                self.gamepads.append(gamepad)
                logger.info("Controller %d 初始化成功", i + 1)
        except Exception as e:
            raise RuntimeError(
                f"[GamepadManager] 虛擬手把初始化失敗！\n"
                f"  原因：{e}\n\n"
                f"  常見原因與解法：\n"
                f"  1. ViGEm Bus Driver 未安裝\n"
                f"     → 下載安裝：https://github.com/ViGEm/ViGEmBus/releases/latest\n"
                f"  2. ViGEmBus 服務未啟動\n"
                f"     → 以管理員執行：Start-Service -Name ViGEmBus\n"
                f"  3. 程式未以系統管理員身份執行\n"
                f"     → 請用「以系統管理員身份執行」開啟 PowerShell 後再試"
            ) from e
        logger.info("全部 %d 個虛擬手把初始化完成", self.count)

    def shutdown(self) -> None:
        """明確釋放所有虛擬手把狀態。"""
        with self._lock:
            if self._closed:
                return
            for gamepad in self.gamepads:
                try:
                    gamepad.reset()
                    gamepad.update()
                except Exception:
                    pass
            self._closed = True

    def _get_gamepad(self, controller_index: int) -> vg.VX360Gamepad:
        if not 0 <= controller_index < len(self.gamepads):
            raise IndexError(
                f"Controller 索引 {controller_index} 無效，"
                f"有效範圍為 0 ~ {len(self.gamepads) - 1}。"
            )
        return self.gamepads[controller_index]

    def press_button(self, controller_index: int, button: int) -> None:
        with self._lock:
            gamepad = self._get_gamepad(controller_index)
            gamepad.press_button(button=button)
            gamepad.update()
        logger.debug(
            "Controller %d 按下按鈕 %s", controller_index + 1, button
        )

    def release_button(self, controller_index: int, button: int) -> None:
        with self._lock:
            gamepad = self._get_gamepad(controller_index)
            gamepad.release_button(button=button)
            gamepad.update()
        logger.debug(
            "Controller %d 釋放按鈕 %s", controller_index + 1, button
        )

    def joystick_move(
        self,
        controller_index: int,
        x: float,
        y: float,
        stick: str = "left",
    ) -> None:
        if stick not in ("left", "right"):
            raise ValueError(f'stick 參數必須為 "left" 或 "right"，收到：{stick!r}')
        if not (-1.0 <= x <= 1.0 and -1.0 <= y <= 1.0):
            raise ValueError(f"x/y 值必須在 -1.0 ~ 1.0 之間，收到 x={x}, y={y}")

        x_val = int(x * self.JOYSTICK_MAX) if x >= 0 else int(x * abs(self.JOYSTICK_MIN))
        y_val = int(y * self.JOYSTICK_MAX) if y >= 0 else int(y * abs(self.JOYSTICK_MIN))

        with self._lock:
            gamepad = self._get_gamepad(controller_index)
            if stick == "left":
                gamepad.left_joystick(x_value=x_val, y_value=y_val)
            else:
                gamepad.right_joystick(x_value=x_val, y_value=y_val)
            gamepad.update()
        logger.debug(
            "Controller %d %s 搖桿 (x=%.2f, y=%.2f)",
            controller_index + 1, stick, x, y,
        )

    def reset_joystick(self, controller_index: int, stick: str = "left") -> None:
        self.joystick_move(controller_index, x=0.0, y=0.0, stick=stick)

    def set_trigger(self, controller_index: int, side: str, value: int) -> None:
        if side not in ("left", "right"):
            raise ValueError(f'side 參數必須為 "left" 或 "right"，收到：{side!r}')
        if not (0 <= value <= 255):
            raise ValueError(f"板機值必須在 0 ~ 255 之間，收到：{value}")

        with self._lock:
            gamepad = self._get_gamepad(controller_index)
            if side == "right":
                gamepad.right_trigger(value=value)
            else:
                gamepad.left_trigger(value=value)
            gamepad.update()
        logger.debug(
            "Controller %d %s 板機 value=%d",
            controller_index + 1, side, value,
        )

    def set_analog_state(
        self,
        controller_index: int,
        left_x: int,
        left_y: int,
        right_x: int,
        right_y: int,
        left_trigger: int,
        right_trigger: int,
    ) -> None:
        with self._lock:
            gamepad = self._get_gamepad(controller_index)
            gamepad.left_joystick(x_value=left_x, y_value=left_y)
            gamepad.right_joystick(x_value=right_x, y_value=right_y)
            gamepad.left_trigger(value=left_trigger)
            gamepad.right_trigger(value=right_trigger)
            gamepad.update()

    def update(self, controller_index: int) -> None:
        with self._lock:
            gamepad = self._get_gamepad(controller_index)
            gamepad.update()

    def reset_all(self, controller_index: int) -> None:
        with self._lock:
            gamepad = self._get_gamepad(controller_index)
            gamepad.reset()
            gamepad.update()
        logger.info("Controller %d 全部輸入已重置", controller_index + 1)

    def __del__(self):
        try:
            self.shutdown()
        except Exception:
            pass
