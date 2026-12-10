"""macro_engine LT/RT 板機按鍵測試。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from automation.macro_engine import MacroAction, MacroEngine


class _FakeManager:
    """僅記錄巨集引擎呼叫的輕量假物件。"""

    count = 2

    def __init__(self) -> None:
        self.trigger_calls: list[tuple[int, str, int]] = []
        self.press_calls: list[tuple[int, object]] = []
        self.release_calls: list[tuple[int, object]] = []
        self.reset_calls: list[int] = []

    def set_trigger(self, controller_index: int, side: str, value: int) -> None:
        self.trigger_calls.append((controller_index, side, value))

    def press_button(self, controller_index: int, button: object) -> None:
        self.press_calls.append((controller_index, button))

    def release_button(self, controller_index: int, button: object) -> None:
        self.release_calls.append((controller_index, button))

    def joystick_move(self, *args, **kwargs) -> None:
        pass

    def reset_all(self, controller_index: int) -> None:
        self.reset_calls.append(controller_index)


@pytest.fixture
def engine() -> MacroEngine:
    return MacroEngine(_FakeManager())  # type: ignore[arg-type]


def test_load_script_accepts_lt_rt_buttons(tmp_path: Path, engine: MacroEngine) -> None:
    script = {
        "name": "trigger buttons",
        "controller": 0,
        "loop": False,
        "actions": [
            {"type": "button_press", "button": "LT", "duration_ms": 0},
            {"type": "button_hold", "button": "RT"},
            {"type": "button_release", "button": "LT"},
        ],
    }
    path = tmp_path / "lt_rt.json"
    path.write_text(json.dumps(script), encoding="utf-8")

    loaded = engine.load_script(str(path))
    assert [a.button for a in loaded.actions] == ["LT", "RT", "LT"]


def test_button_press_lt_triggers_full_press_release(engine: MacroEngine) -> None:
    manager: _FakeManager = engine._manager  # type: ignore[assignment]
    action = MacroAction(type="button_press", button="LT", duration_ms=0)

    engine._execute_action(action, 0)

    assert manager.trigger_calls == [(0, "left", 255), (0, "left", 0)]
    assert manager.press_calls == []
    assert manager.release_calls == []


def test_button_press_rt_triggers_full_press_release(engine: MacroEngine) -> None:
    manager: _FakeManager = engine._manager  # type: ignore[assignment]
    action = MacroAction(type="button_press", button="RT", duration_ms=0)

    engine._execute_action(action, 1)

    assert manager.trigger_calls == [(1, "right", 255), (1, "right", 0)]


def test_button_hold_and_release_lt(engine: MacroEngine) -> None:
    manager: _FakeManager = engine._manager  # type: ignore[assignment]

    engine._execute_action(MacroAction(type="button_hold", button="LT"), 0)
    engine._execute_action(MacroAction(type="button_release", button="LT"), 0)

    assert manager.trigger_calls == [(0, "left", 255), (0, "left", 0)]


def test_trigger_action_uses_set_trigger(engine: MacroEngine) -> None:
    manager: _FakeManager = engine._manager  # type: ignore[assignment]
    action = MacroAction(type="trigger", stick="right", value=128, duration_ms=0)

    engine._execute_action(action, 0)

    assert manager.trigger_calls == [(0, "right", 128), (0, "right", 0)]


def test_invalid_button_rejected(engine: MacroEngine) -> None:
    with pytest.raises(ValueError, match="button='LS UP'"):
        engine._parse_action(
            {"type": "button_press", "button": "LS UP", "duration_ms": 10},
            0,
        )


def test_stop_resets_script_and_override_controllers(engine: MacroEngine) -> None:
    manager: _FakeManager = engine._manager  # type: ignore[assignment]
    engine._script = engine._parse_script(
        {
            "name": "x",
            "controller": 0,
            "loop": False,
            "actions": [],
        },
    )
    engine._controller_override = 1
    engine._active_controllers.add(1)

    engine.stop()

    assert 0 in manager.reset_calls
    assert 1 in manager.reset_calls
    assert engine._active_controllers == set()


def test_stop_during_button_hold_releases_via_reset(engine: MacroEngine) -> None:
    manager: _FakeManager = engine._manager  # type: ignore[assignment]
    engine._active_controllers.add(0)

    engine._execute_action(
        MacroAction(type="button_hold", button="A"),
        0,
    )
    engine._release_all_outputs()

    assert manager.press_calls
    assert manager.release_calls == []
    assert manager.reset_calls == [0]
