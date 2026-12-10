"""
熱鍵字串規格：鍵盤字串（小寫）或手把單鍵／雙鍵組合 pad:CODE / pad:CODE1+CODE2。
"""

from __future__ import annotations

from core.constants import PHYSICAL_BUTTON_CODES, PHYSICAL_BUTTON_DISPLAY

PAD_PREFIX = "pad:"

# 下拉選單第一項：不選手把鍵（沿用鍵盤或維持未選）
PAD_COMBO_NONE_LABEL = "—（不選手把鍵）"

_SHORT_PAD_NAMES: dict[str, str] = {
    "BTN_SOUTH": "A/底",
    "BTN_EAST": "B/右",
    "BTN_WEST": "X/左",
    "BTN_NORTH": "Y/頂",
    "BTN_TL": "LB",
    "BTN_TR": "RB",
    "BTN_SELECT": "Select",
    "BTN_START": "Start",
    "BTN_THUMBL": "L3",
    "BTN_THUMBR": "R3",
    "DPAD_UP": "↑",
    "DPAD_DOWN": "↓",
    "DPAD_LEFT": "←",
    "DPAD_RIGHT": "→",
    "BTN_PADDLE_L": "L4",
    "BTN_PADDLE_R": "R4",
}

# 常用 XInput 雙鍵組合熱鍵（無需原廠軟體即可多出額外熱鍵）
_RAW_CHORD_PRESETS: tuple[tuple[str, str], ...] = (
    ("pad:BTN_SELECT+DPAD_UP", "組合：Select + 十字 ↑"),
    ("pad:BTN_SELECT+DPAD_DOWN", "組合：Select + 十字 ↓"),
    ("pad:BTN_SELECT+DPAD_LEFT", "組合：Select + 十字 ←"),
    ("pad:BTN_SELECT+DPAD_RIGHT", "組合：Select + 十字 →"),
    ("pad:BTN_SELECT+BTN_SOUTH", "組合：Select + A（底）"),
    ("pad:BTN_SELECT+BTN_EAST", "組合：Select + B（右）"),
    ("pad:BTN_TL+BTN_TR", "組合：LB + RB"),
    ("pad:BTN_THUMBL+BTN_THUMBR", "組合：L3 + R3"),
)


def normalize_hotkey_spec(spec: str) -> str:
    """正規化熱鍵字串供比對與註冊（手把雙鍵組合會依字母排序正規化）。"""
    s = (spec or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low.startswith(PAD_PREFIX):
        raw_codes = s.split(":", 1)[1].strip().upper()
        if "+" in raw_codes:
            parts = sorted({p.strip() for p in raw_codes.split("+") if p.strip()})
            return f"{PAD_PREFIX}{'+'.join(parts)}" if parts else ""
        return f"{PAD_PREFIX}{raw_codes}" if raw_codes else ""
    return s.lower()


def is_pad_hotkey(spec: str) -> bool:
    return normalize_hotkey_spec(spec).lower().startswith(PAD_PREFIX)


def parse_pad_codes(spec: str) -> tuple[str, ...] | None:
    """若為合法手把單鍵或雙鍵組合 pad: 規格則回傳代碼元組，否則 None。"""
    n = normalize_hotkey_spec(spec)
    if not n.lower().startswith(PAD_PREFIX):
        return None
    body = n.split(":", 1)[1]
    if not body:
        return None
    parts = [p.strip() for p in body.split("+") if p.strip()]
    if not parts or any(p not in PHYSICAL_BUTTON_CODES for p in parts):
        return None
    return tuple(parts)


def parse_pad_code(spec: str) -> str | None:
    """若為合法單鍵 pad: 規格則回傳單一 XInput 按鍵代碼，否則 None。"""
    codes = parse_pad_codes(spec)
    if codes is None or len(codes) != 1:
        return None
    return codes[0]


PAD_CHORD_DISPLAY: dict[str, str] = {
    normalize_hotkey_spec(spec): label for spec, label in _RAW_CHORD_PRESETS
}
PAD_DISPLAY_TO_SPEC: dict[str, str] = {
    **{label: spec for spec, label in PAD_CHORD_DISPLAY.items()},
    **{disp: f"{PAD_PREFIX}{code}" for code, disp in PHYSICAL_BUTTON_DISPLAY.items()},
}


def pad_hotkey_dropdown_items() -> list[tuple[str | None, str]]:
    """供所有手把熱鍵下拉選單使用：(normalized_spec_or_None, display_label)。"""
    items: list[tuple[str | None, str]] = [(None, PAD_COMBO_NONE_LABEL)]
    for spec, label in PAD_CHORD_DISPLAY.items():
        items.append((spec, label))
    for code, disp in PHYSICAL_BUTTON_DISPLAY.items():
        items.append((f"{PAD_PREFIX}{code}", disp))
    return items


def format_hotkey_display(spec: str) -> str:
    """供 UI badge / 按鈕顯示。"""
    n = normalize_hotkey_spec(spec)
    if not n:
        return ""
    if is_pad_hotkey(n):
        codes = parse_pad_codes(n)
        if codes and len(codes) >= 2:
            return " + ".join(_SHORT_PAD_NAMES.get(c, c) for c in codes)
        code = n.split(":", 1)[1]
        return PHYSICAL_BUTTON_DISPLAY.get(code, code)
    return n.upper()


def hotkeys_equivalent(a: str, b: str) -> bool:
    return normalize_hotkey_spec(a) == normalize_hotkey_spec(b)
