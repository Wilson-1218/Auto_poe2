"""
Xbox 360 虛擬手把按鍵常數定義。

提供顯示名稱（用於 UI 下拉選單及 JSON 序列化）
與 vgamepad XUSB_BUTTON 常數之間的雙向映射。
"""

import vgamepad as vg

# 顯示名稱 -> vgamepad XUSB_BUTTON 常數
BUTTON_DISPLAY_NAMES: dict[str, vg.XUSB_BUTTON] = {
    "A":           vg.XUSB_BUTTON.XUSB_GAMEPAD_A,
    "B":           vg.XUSB_BUTTON.XUSB_GAMEPAD_B,
    "X":           vg.XUSB_BUTTON.XUSB_GAMEPAD_X,
    "Y":           vg.XUSB_BUTTON.XUSB_GAMEPAD_Y,
    "D-PAD UP":    vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_UP,
    "D-PAD DOWN":  vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_DOWN,
    "D-PAD LEFT":  vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_LEFT,
    "D-PAD RIGHT": vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_RIGHT,
    "LB":          vg.XUSB_BUTTON.XUSB_GAMEPAD_LEFT_SHOULDER,
    "RB":          vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_SHOULDER,
    "START":       vg.XUSB_BUTTON.XUSB_GAMEPAD_START,
    "BACK":        vg.XUSB_BUTTON.XUSB_GAMEPAD_BACK,
    "L3":          vg.XUSB_BUTTON.XUSB_GAMEPAD_LEFT_THUMB,
    "R3":          vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_THUMB,
}

# 正向映射（JSON 按鍵名稱 -> vgamepad 常數）
BUTTON_NAME_TO_CONST: dict[str, vg.XUSB_BUTTON] = BUTTON_DISPLAY_NAMES

# 反向映射（vgamepad 常數 -> 顯示名稱，用於讀取設定時還原）
BUTTON_CONST_TO_NAME: dict[vg.XUSB_BUTTON, str] = {
    v: k for k, v in BUTTON_DISPLAY_NAMES.items()
}

# ── 搖桿方向映射（供鍵盤→左搖桿功能使用）────────────────────────────────────
# 名稱 → (軸, 方向)   軸：LS_X 左右 / LS_Y 上下（+Y 為上）
STICK_NAME_TO_AXIS: dict[str, tuple[str, float]] = {
    "LS UP":    ("LS_Y", +1.0),
    "LS DOWN":  ("LS_Y", -1.0),
    "LS LEFT":  ("LS_X", -1.0),
    "LS RIGHT": ("LS_X", +1.0),
}
STICK_NAMES: list[str] = list(STICK_NAME_TO_AXIS.keys())

# 按鍵名稱清單（供 CTkComboBox values 使用）
# 後半段附上搖桿選項，讓使用者可把鍵盤鍵映射到左搖桿
BUTTON_NAMES: list[str] = list(BUTTON_DISPLAY_NAMES.keys()) + STICK_NAMES

# ── 巨集專用板機按鍵（LT/RT 為類比板機，不加入 BUTTON_NAMES 避免鍵盤映射誤用）──
TRIGGER_BUTTON_NAMES: dict[str, str] = {"LT": "left", "RT": "right"}

MACRO_BUTTON_NAMES: list[str] = (
    list(BUTTON_DISPLAY_NAMES.keys()) + list(TRIGGER_BUTTON_NAMES.keys())
)

MACRO_VALID_BUTTONS: set[str] = (
    set(BUTTON_NAME_TO_CONST.keys()) | set(TRIGGER_BUTTON_NAMES.keys())
)


# ── 實體手把按鈕常數（Switch Pro Controller 標籤）────────────────────────────
# XInput 事件代碼 -> 友善顯示名稱
# 備注：Switch 手把透過 Steam / BetterJoy 的 XInput 位置對齊：
#   Switch B(底) = XInput A(底)  |  Switch A(右) = XInput B(右)
#   Switch Y(左) = XInput X(左)  |  Switch X(頂) = XInput Y(頂)
PHYSICAL_BUTTON_DISPLAY: dict[str, str] = {
    "BTN_SOUTH":  "B  (Switch B · 底部確認)",
    "BTN_EAST":   "A  (Switch A · 右側)",
    "BTN_WEST":   "Y  (Switch Y · 左側)",
    "BTN_NORTH":  "X  (Switch X · 頂部)",
    "BTN_TL":     "L  (Switch L 肩鍵)",
    "BTN_TR":     "R  (Switch R 肩鍵)",
    "BTN_SELECT": "-  (Switch Minus)",
    "BTN_START":  "+  (Switch Plus)",
    "BTN_THUMBL": "LS  (左搖桿按下)",
    "BTN_THUMBR": "RS  (右搖桿按下)",
    "DPAD_UP":    "D-PAD ↑",
    "DPAD_DOWN":  "D-PAD ↓",
    "DPAD_LEFT":  "D-PAD ←",
    "DPAD_RIGHT": "D-PAD →",
    # SDL paddle1/paddle2（部分 HID 手把；XInput 模式通常無獨立背鍵訊號）
    "BTN_PADDLE_L": "L4 背鍵（左）",
    "BTN_PADDLE_R": "R4 背鍵（右）",
}

# 實體按鍵代碼清單（供 CTkComboBox values 使用）
PHYSICAL_BUTTON_CODES: list[str] = list(PHYSICAL_BUTTON_DISPLAY.keys())

# 反向映射：顯示名稱 -> 代碼
PHYSICAL_DISPLAY_TO_CODE: dict[str, str] = {
    v: k for k, v in PHYSICAL_BUTTON_DISPLAY.items()
}
