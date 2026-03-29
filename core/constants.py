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

# 按鍵名稱清單（供 CTkComboBox values 使用）
BUTTON_NAMES: list[str] = list(BUTTON_DISPLAY_NAMES.keys())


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
}

# 實體按鍵代碼清單（供 CTkComboBox values 使用）
PHYSICAL_BUTTON_CODES: list[str] = list(PHYSICAL_BUTTON_DISPLAY.keys())

# 反向映射：顯示名稱 -> 代碼
PHYSICAL_DISPLAY_TO_CODE: dict[str, str] = {
    v: k for k, v in PHYSICAL_BUTTON_DISPLAY.items()
}
