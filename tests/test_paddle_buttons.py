"""SDL 背鍵與熱鍵代碼測試。"""

from __future__ import annotations

from core.constants import PHYSICAL_BUTTON_CODES
from core.hotkey_spec import parse_pad_code
from core.physical_gamepad_sdl import _PADDLE_MAPPING_KEYS, _parse_binding


def test_paddle_codes_in_physical_button_list() -> None:
    assert "BTN_PADDLE_L" in PHYSICAL_BUTTON_CODES
    assert "BTN_PADDLE_R" in PHYSICAL_BUTTON_CODES


def test_parse_pad_paddle_hotkey() -> None:
    assert parse_pad_code("pad:BTN_PADDLE_L") == "BTN_PADDLE_L"
    assert parse_pad_code("pad:BTN_PADDLE_R") == "BTN_PADDLE_R"


def test_parse_binding_paddle_button() -> None:
    assert _parse_binding("b17") == ("button", 17)
    assert _PADDLE_MAPPING_KEYS[0] == ("paddle1", "BTN_PADDLE_L")
