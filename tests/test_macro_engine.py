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
        self.joystick_calls: list[tuple[int, float, float, str]] = []
        self.reset_calls: list[int] = []

    def set_trigger(self, controller_index: int, side: str, value: int) -> None:
        self.trigger_calls.append((controller_index, side, value))

    def press_button(self, controller_index: int, button: object) -> None:
        self.press_calls.append((controller_index, button))

    def release_button(self, controller_index: int, button: object) -> None:
        self.release_calls.append((controller_index, button))

    def joystick_move(
        self, controller_index: int, x: float, y: float, stick: str = "left"
    ) -> None:
        self.joystick_calls.append((controller_index, x, y, stick))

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


def test_stop_surgically_releases_only_macro_touched_outputs(engine: MacroEngine) -> None:
    manager: _FakeManager = engine._manager  # type: ignore[assignment]
    engine._execute_action(MacroAction(type="button_hold", button="A"), 0)
    engine._execute_action(MacroAction(type="button_hold", button="LT"), 1)
    engine._active_sticks.add((1, "left"))

    engine._release_all_outputs()

    assert len(manager.release_calls) == 1 and manager.release_calls[0][0] == 0
    assert (1, "left", 0) in manager.trigger_calls
    assert (1, 0.0, 0.0, "left") in manager.joystick_calls
    # 不呼叫 reset_all()，避免清掉玩家實體手把當下按住的輸入
    assert manager.reset_calls == []


def test_stop_wakes_up_immediately_during_wait(tmp_path: Path, engine: MacroEngine) -> None:
    import time

    script = {
        "name": "long wait",
        "controller": 0,
        "loop": False,
        "actions": [{"type": "wait", "duration_ms": 5000}],
    }
    p = tmp_path / "wait.json"
    p.write_text(json.dumps(script), encoding="utf-8")
    engine.load_script(str(p))

    engine.start()
    time.sleep(0.03)
    t0 = time.perf_counter()
    engine.stop()
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.25
    assert not engine.is_running


def test_dual_track_parallel_p1_p2_and_both_targets(tmp_path: Path) -> None:
    import time

    mgr = _FakeManager()
    eng = MacroEngine(mgr)  # type: ignore[arg-type]
    script = {
        "name": "dual burst",
        "target": "p1",
        "trigger_mode": "once",
        "actions": [
            {"type": "button_press", "button": "X", "target": "p1", "start_ms": 0, "duration_ms": 30},
            {"type": "button_press", "button": "Y", "target": "p2", "start_ms": 10, "duration_ms": 30},
            {"type": "button_press", "button": "A", "target": "both", "start_ms": 20, "duration_ms": 20},
        ],
    }
    p = tmp_path / "dual.json"
    p.write_text(json.dumps(script), encoding="utf-8")
    loaded = eng.load_script(str(p))
    assert loaded.target == "p1"
    assert loaded.trigger_mode == "once"

    done = []
    eng.on_finished = lambda: done.append(True)
    eng.start()
    deadline = time.perf_counter() + 2.0
    while eng.is_running and time.perf_counter() < deadline:
        time.sleep(0.01)

    assert done == [True]
    ctrls_pressed = [c for c, _ in mgr.press_calls]
    # P1 按了 X、A；P2 按了 Y、A
    assert ctrls_pressed.count(0) == 2
    assert ctrls_pressed.count(1) == 2
    assert len(mgr.release_calls) == 4


def test_dynamic_active_and_companion_targets_follow_active_player(tmp_path: Path) -> None:
    import time

    active = [1]  # 目前主控為 P2 (1)，副手為 P1 (0)
    mgr = _FakeManager()
    eng = MacroEngine(mgr, get_active_player=lambda: active[0])  # type: ignore[arg-type]
    script = {
        "name": "dynamic targets",
        "target": "companion",
        "trigger_mode": "once",
        "actions": [
            {"type": "button_press", "button": "A", "target": "active", "start_ms": 0, "duration_ms": 10},
            {"type": "button_press", "button": "B", "target": "companion", "start_ms": 15, "duration_ms": 10},
        ],
    }
    p = tmp_path / "dyn.json"
    p.write_text(json.dumps(script), encoding="utf-8")
    eng.load_script(str(p))

    eng.start()
    deadline = time.perf_counter() + 2.0
    while eng.is_running and time.perf_counter() < deadline:
        time.sleep(0.01)

    # active=1 -> A 打在控制器 1；companion=0 -> B 打在控制器 0
    assert [c for c, _ in mgr.press_calls] == [1, 0]


def test_interval_mode_fires_cycle_callbacks_and_countdown(tmp_path: Path) -> None:
    import time

    mgr = _FakeManager()
    eng = MacroEngine(mgr)  # type: ignore[arg-type]
    script = {
        "name": "buff timer",
        "target": "p2",
        "trigger_mode": "interval",
        "interval_sec": 0.12,
        "actions": [
            {"type": "button_press", "button": "Y", "start_ms": 0, "duration_ms": 15},
        ],
    }
    p = tmp_path / "interval.json"
    p.write_text(json.dumps(script), encoding="utf-8")
    eng.load_script(str(p))

    starts: list[set[int]] = []
    ends: list[set[int]] = []
    countdowns: list[float] = []
    eng.on_cycle_start = lambda cs: starts.append(set(cs))
    eng.on_cycle_end = lambda cs: ends.append(set(cs))
    eng.on_countdown = lambda sec: countdowns.append(sec)

    eng.start()
    time.sleep(0.22)
    eng.stop()

    assert len(starts) >= 2
    assert starts[0] == {1}
    assert len(ends) >= 2
    assert any(c > 0 for c in countdowns)


def test_hold_mode_repeats_until_stopped(tmp_path: Path) -> None:
    import time

    mgr = _FakeManager()
    eng = MacroEngine(mgr)  # type: ignore[arg-type]
    script = {
        "name": "rapid fire",
        "target": "p1",
        "trigger_mode": "hold",
        "actions": [
            {"type": "button_press", "button": "X", "start_ms": 0, "duration_ms": 15},
            {"type": "wait", "start_ms": 15, "duration_ms": 15},
        ],
    }
    p = tmp_path / "hold.json"
    p.write_text(json.dumps(script), encoding="utf-8")
    eng.load_script(str(p))

    eng.start()
    time.sleep(0.14)
    eng.stop()

    assert len(mgr.press_calls) >= 2
    assert len(mgr.press_calls) == len(mgr.release_calls)


def test_legacy_sequential_json_still_runs_sequentially(tmp_path: Path) -> None:
    import time

    mgr = _FakeManager()
    eng = MacroEngine(mgr)  # type: ignore[arg-type]
    # 舊版無 target / 無 trigger_mode / 無 start_ms
    script = {
        "name": "legacy",
        "controller": 1,
        "loop": False,
        "actions": [
            {"type": "button_press", "button": "A", "duration_ms": 10},
            {"type": "wait", "duration_ms": 10},
            {"type": "button_press", "button": "B", "duration_ms": 10},
        ],
    }
    p = tmp_path / "legacy.json"
    p.write_text(json.dumps(script), encoding="utf-8")
    loaded = eng.load_script(str(p))
    assert loaded.target == "p2"
    assert loaded.trigger_mode == "once"

    eng.start()
    deadline = time.perf_counter() + 2.0
    while eng.is_running and time.perf_counter() < deadline:
        time.sleep(0.01)

    assert [c for c, _ in mgr.press_calls] == [1, 1]
    assert len(mgr.release_calls) == 2


def test_on_active_input_waits_fires_on_matching_key_and_cools_down(tmp_path: Path) -> None:
    import time

    mgr = _FakeManager()
    eng = MacroEngine(mgr, get_active_player=lambda: 0)  # type: ignore[arg-type]
    script = {
        "name": "combat buff",
        "target": "companion",
        "trigger_mode": "on_active_input",
        "interval_sec": 0.12,
        "trigger_buttons": ["RT"],
        "actions": [
            {"type": "button_press", "button": "Y", "start_ms": 0, "duration_ms": 10},
        ],
    }
    p = tmp_path / "combat.json"
    p.write_text(json.dumps(script), encoding="utf-8")
    loaded = eng.load_script(str(p))
    assert loaded.trigger_mode == "on_active_input"
    assert loaded.trigger_buttons == ["RT"]

    armed_events: list[bool] = []
    eng.on_armed = lambda a: armed_events.append(a)
    eng.start()
    time.sleep(0.05)

    # 待命期間未按 RT 不應自動施放；按非指定鍵 X 也不觸發
    assert eng.is_armed_waiting is True
    eng.notify_active_input("X")
    time.sleep(0.04)
    assert len(mgr.press_calls) == 0

    # 主控按下 RT -> 立刻觸發副手 (controller 1) 按 Y
    eng.notify_active_input("RT")
    time.sleep(0.05)
    assert len(mgr.press_calls) == 1
    assert mgr.press_calls[0][0] == 1

    # 冷卻期間再按 RT 不應重複施放
    eng.notify_active_input("RT")
    time.sleep(0.03)
    assert len(mgr.press_calls) == 1

    # 冷卻結束後回到待命（仍不盲目施放，直到主控再次按 RT）
    time.sleep(0.12)
    assert eng.is_armed_waiting is True
    assert len(mgr.press_calls) == 1
    eng.notify_active_input("RT")
    time.sleep(0.05)
    assert len(mgr.press_calls) == 2

    eng.stop()
    assert True in armed_events


def test_on_active_input_hold_style_retriggers_while_held_and_stops_on_release(
    tmp_path: Path,
) -> None:
    import time

    mgr = _FakeManager()
    eng = MacroEngine(mgr, get_active_player=lambda: 0)  # type: ignore[arg-type]
    script = {
        "name": "hold combat buff",
        "target": "companion",
        "trigger_mode": "on_active_input",
        "interval_sec": 0.08,
        "trigger_buttons": ["RT"],
        "trigger_style": "hold",
        "actions": [
            {"type": "button_press", "button": "Y", "start_ms": 0, "duration_ms": 10},
        ],
    }
    p = tmp_path / "combat_hold.json"
    p.write_text(json.dumps(script), encoding="utf-8")
    loaded = eng.load_script(str(p))
    assert loaded.trigger_style == "hold"

    eng.start()
    time.sleep(0.04)
    assert len(mgr.press_calls) == 0

    # 按住 RT 不放：應先觸發第 1 次，冷卻 0.08s 結束後因仍按住自動續放第 2 次
    eng.notify_active_input("RT", pressed=True)
    time.sleep(0.22)
    count_while_held = len(mgr.press_calls)
    assert count_while_held >= 2

    # 放開 RT：冷卻結束後回到待命，不再觸發
    eng.notify_active_input("RT", pressed=False)
    time.sleep(0.16)
    count_after_release = len(mgr.press_calls)
    time.sleep(0.14)
    assert len(mgr.press_calls) == count_after_release
    assert eng.is_armed_waiting is True

    eng.stop()


def test_macro_follow_policy_protects_auto_follow(tmp_path: Path) -> None:
    mgr = _FakeManager()
    eng = MacroEngine(mgr)  # type: ignore[arg-type]

    # 1. 純按鍵巨集（預設 auto_yield）→ 不需要暫停自動跟隨（邊走邊放！）
    btn_only = {
        "name": "atk follow",
        "target": "companion",
        "trigger_mode": "on_active_input",
        "actions": [{"type": "button_press", "button": "X", "start_ms": 0, "duration_ms": 50}],
    }
    p1 = tmp_path / "btn.json"
    p1.write_text(json.dumps(btn_only), encoding="utf-8")
    s1 = eng.load_script(str(p1))
    assert s1.follow_policy == "auto_yield"
    assert s1.has_joystick_action() is False
    assert eng.should_yield_follow() is False

    # 2. 含搖桿動作（auto_yield）→ 需要零延遲禮讓
    with_stick = {
        "name": "move combo",
        "target": "companion",
        "follow_policy": "auto_yield",
        "actions": [{"type": "joystick", "stick": "left", "x": 1.0, "y": 0.0, "duration_ms": 100}],
    }
    p2 = tmp_path / "stick.json"
    p2.write_text(json.dumps(with_stick), encoding="utf-8")
    eng.load_script(str(p2))
    assert eng.should_yield_follow() is True

    # 3. 強制 coexist → 即使含搖桿也不暫停跟隨；always_yield → 純按鍵也會零延遲暫停
    with_stick["follow_policy"] = "coexist"
    p2.write_text(json.dumps(with_stick), encoding="utf-8")
    eng.load_script(str(p2))
    assert eng.should_yield_follow() is False

    btn_only["follow_policy"] = "always_yield"
    p1.write_text(json.dumps(btn_only), encoding="utf-8")
    eng.load_script(str(p1))
    assert eng.should_yield_follow() is True
