"""
熱鍵字串規格：鍵盤字串（小寫）或手把 pad:CODE（XInput 按鍵代碼大寫）。
"""

from __future__ import annotations

from core.constants import PHYSICAL_BUTTON_CODES, PHYSICAL_BUTTON_DISPLAY

PAD_PREFIX = "pad:"

# 下拉選單第一項：不選手把鍵（沿用鍵盤或維持未選）
PAD_COMBO_NONE_LABEL = "—（不選手把鍵）"


def normalize_hotkey_spec(spec: str) -> str:
    """正規化熱鍵字串供比對與註冊。"""
    s = (spec or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low.startswith(PAD_PREFIX):
        code = s.split(":", 1)[1].strip().upper()
        return f"{PAD_PREFIX}{code}"
    return s.lower()


def is_pad_hotkey(spec: str) -> bool:
    return normalize_hotkey_spec(spec).lower().startswith(PAD_PREFIX)


def parse_pad_code(spec: str) -> str | None:
    """若為合法 pad: 規格則回傳 XInput 按鍵代碼，否則 None。"""
    n = normalize_hotkey_spec(spec)
    if not n.lower().startswith(PAD_PREFIX):
        return None
    code = n.split(":", 1)[1]
    return code if code in PHYSICAL_BUTTON_CODES else None


def format_hotkey_display(spec: str) -> str:
    """供 UI badge / 按鈕顯示。"""
    n = normalize_hotkey_spec(spec)
    if not n:
        return ""
    if is_pad_hotkey(n):
        code = n.split(":", 1)[1]
        return PHYSICAL_BUTTON_DISPLAY.get(code, code)
    return n.upper()


def hotkeys_equivalent(a: str, b: str) -> bool:
    return normalize_hotkey_spec(a) == normalize_hotkey_spec(b)
