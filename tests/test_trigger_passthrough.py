"""板機類比直通正規化測試。"""

from core.trigger_passthrough import (
    normalize_sdl_trigger_axis,
    normalize_sdl_trigger_button,
    normalize_xinput_trigger,
    should_trigger_heartbeat,
)


def test_xinput_trigger_preserves_analog_pressure() -> None:
    assert normalize_xinput_trigger(0) == 0
    assert normalize_xinput_trigger(2) == 0
    assert normalize_xinput_trigger(3) == 3
    assert normalize_xinput_trigger(128) == 128
    assert normalize_xinput_trigger(255) == 255


def test_xinput_old_threshold_would_drop_light_press() -> None:
    # 舊版 threshold=12 會把 8 當成 0，輕按失效
    assert normalize_xinput_trigger(8) == 8
    assert normalize_xinput_trigger(11) == 11


def test_sdl_trigger_axis_float_range() -> None:
    assert normalize_sdl_trigger_axis(-1.0) == 0
    assert normalize_sdl_trigger_axis(0.0) == 0
    assert normalize_sdl_trigger_axis(0.5) == 127
    assert normalize_sdl_trigger_axis(1.0) == 255


def test_sdl_trigger_axis_full_scale() -> None:
    assert normalize_sdl_trigger_axis(-32768.0) == 0
    assert normalize_sdl_trigger_axis(32767.0) == 255
    assert normalize_sdl_trigger_axis(16384.0) == 127


def test_sdl_trigger_button() -> None:
    assert normalize_sdl_trigger_button(False) == 0
    assert normalize_sdl_trigger_button(True) == 255


def test_trigger_heartbeat_only_when_pressed() -> None:
    assert not should_trigger_heartbeat(0, 0, last_push_at=0.0, now=1.0)
    assert should_trigger_heartbeat(50, 0, last_push_at=0.0, now=0.1)
    assert not should_trigger_heartbeat(50, 0, last_push_at=0.0, now=0.05)
