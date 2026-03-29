"""
虛擬手把管理器 (Virtual Gamepad Manager)
Phase 1 - 概念驗證

依賴：vgamepad (需安裝 ViGEm Bus Driver)
安裝：pip install vgamepad
"""

import time
import vgamepad as vg


class GamepadManager:
    """
    管理多個虛擬 Xbox 360 手把的核心類別。

    負責初始化、操作與釋放虛擬手把資源。
    預設創建 2 個獨立的虛擬控制器 (Controller 1 & Controller 2)。
    """

    # Xbox 360 搖桿軸的最大值 (vgamepad 使用 -32768 ~ 32767)
    JOYSTICK_MAX = 32767
    JOYSTICK_MIN = -32768

    def __init__(self, count: int = 2):
        """
        初始化虛擬手把管理器。

        Args:
            count: 要創建的虛擬手把數量，預設為 2。

        Raises:
            RuntimeError: 若 ViGEm Bus Driver 未安裝或初始化失敗。
        """
        self.count = count
        self.gamepads: list[vg.VX360Gamepad] = []
        self._initialize_gamepads()

    def _initialize_gamepads(self) -> None:
        """初始化指定數量的虛擬 Xbox 360 手把。"""
        print(f"[GamepadManager] 正在初始化 {self.count} 個虛擬手把...")
        try:
            for i in range(self.count):
                gamepad = vg.VX360Gamepad()
                self.gamepads.append(gamepad)
                print(f"  [✓] Controller {i + 1} 初始化成功")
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

        print(f"[GamepadManager] 全部 {self.count} 個虛擬手把初始化完成。\n")

    def _get_gamepad(self, controller_index: int) -> vg.VX360Gamepad:
        """
        取得指定索引的手把實例（索引從 0 開始）。

        Args:
            controller_index: 手把索引 (0 = Controller 1, 1 = Controller 2)。

        Returns:
            對應的 VX360Gamepad 實例。

        Raises:
            IndexError: 若索引超出範圍。
        """
        if not 0 <= controller_index < len(self.gamepads):
            raise IndexError(
                f"Controller 索引 {controller_index} 無效，"
                f"有效範圍為 0 ~ {len(self.gamepads) - 1}。"
            )
        return self.gamepads[controller_index]

    def press_button(self, controller_index: int, button: int) -> None:
        """
        按下指定手把的按鈕（不自動釋放）。

        Args:
            controller_index: 手把索引 (0-based)。
            button: vgamepad 按鈕常數，例如 vg.XUSB_BUTTON.XUSB_GAMEPAD_A。
        """
        gamepad = self._get_gamepad(controller_index)
        gamepad.press_button(button=button)
        gamepad.update()
        print(f"  [Controller {controller_index + 1}] 按下按鈕：{button}")

    def release_button(self, controller_index: int, button: int) -> None:
        """
        釋放指定手把的按鈕。

        Args:
            controller_index: 手把索引 (0-based)。
            button: vgamepad 按鈕常數。
        """
        gamepad = self._get_gamepad(controller_index)
        gamepad.release_button(button=button)
        gamepad.update()
        print(f"  [Controller {controller_index + 1}] 釋放按鈕：{button}")

    def joystick_move(
        self,
        controller_index: int,
        x: float,
        y: float,
        stick: str = "left"
    ) -> None:
        """
        移動指定手把的搖桿。

        Args:
            controller_index: 手把索引 (0-based)。
            x: X 軸位移，範圍 -1.0（最左）~ 1.0（最右）。
            y: Y 軸位移，範圍 -1.0（最下）~ 1.0（最上）。
            stick: 搖桿選擇，"left" 或 "right"，預設為 "left"。

        Raises:
            ValueError: 若 stick 參數不合法，或 x/y 超出 [-1.0, 1.0] 範圍。
        """
        if stick not in ("left", "right"):
            raise ValueError(f'stick 參數必須為 "left" 或 "right"，收到：{stick!r}')

        if not (-1.0 <= x <= 1.0 and -1.0 <= y <= 1.0):
            raise ValueError(f"x/y 值必須在 -1.0 ~ 1.0 之間，收到 x={x}, y={y}")

        # 將 -1.0 ~ 1.0 轉換為 vgamepad 所需的整數範圍
        x_val = int(x * self.JOYSTICK_MAX) if x >= 0 else int(x * abs(self.JOYSTICK_MIN))
        y_val = int(y * self.JOYSTICK_MAX) if y >= 0 else int(y * abs(self.JOYSTICK_MIN))

        gamepad = self._get_gamepad(controller_index)

        if stick == "left":
            gamepad.left_joystick(x_value=x_val, y_value=y_val)
        else:
            gamepad.right_joystick(x_value=x_val, y_value=y_val)

        gamepad.update()
        print(f"  [Controller {controller_index + 1}] {stick.capitalize()} 搖桿移動至 (x={x:.2f}, y={y:.2f})")

    def reset_joystick(self, controller_index: int, stick: str = "left") -> None:
        """
        將指定搖桿歸位至中心點 (0, 0)。

        Args:
            controller_index: 手把索引 (0-based)。
            stick: "left" 或 "right"。
        """
        self.joystick_move(controller_index, x=0.0, y=0.0, stick=stick)
        print(f"  [Controller {controller_index + 1}] {stick.capitalize()} 搖桿已歸位")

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
        """
        批次寫入所有類比軸數值（搖桿 + 板機），一次 update() 送出。

        直接使用 XInput 原始整數範圍，避免浮點轉換誤差：
          搖桿：-32768 ~ 32767（正 X = 右，正 Y = 上）
          板機：0 ~ 255

        Args:
            controller_index: 手把索引 (0-based)。
            left_x / left_y:   左搖桿 X / Y 軸。
            right_x / right_y: 右搖桿 X / Y 軸。
            left_trigger:      左板機 (LT / ZL)，0-255。
            right_trigger:     右板機 (RT / ZR)，0-255。
        """
        gamepad = self._get_gamepad(controller_index)
        gamepad.left_joystick(x_value=left_x, y_value=left_y)
        gamepad.right_joystick(x_value=right_x, y_value=right_y)
        gamepad.left_trigger(value=left_trigger)
        gamepad.right_trigger(value=right_trigger)
        gamepad.update()

    def update(self, controller_index: int) -> None:
        """
        手動觸發指定手把的狀態更新，將當前狀態送出給系統。

        Args:
            controller_index: 手把索引 (0-based)。
        """
        gamepad = self._get_gamepad(controller_index)
        gamepad.update()

    def reset_all(self, controller_index: int) -> None:
        """
        重置指定手把的所有輸入至初始狀態（所有按鍵放開、搖桿歸位）。

        Args:
            controller_index: 手把索引 (0-based)。
        """
        gamepad = self._get_gamepad(controller_index)
        gamepad.reset()
        gamepad.update()
        print(f"  [Controller {controller_index + 1}] 全部輸入已重置")

    def __del__(self):
        """析構函式：確保資源被正確釋放。"""
        for i, gamepad in enumerate(self.gamepads):
            try:
                gamepad.reset()
                gamepad.update()
            except Exception:
                pass
