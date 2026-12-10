"""MacroRecorder 實體手把即時錄製器單元測試。"""

from __future__ import annotations

from automation.macro_recorder import MacroRecorder


def test_recorder_captures_overlapping_buttons_and_trims_leading_silence() -> None:
    rec = MacroRecorder()
    rec.start(target="p1", now=10.0)
    # 前置 0.5 秒空白
    rec.on_physical_button("BTN_WEST", 1, now=10.500)   # X 按下
    rec.on_physical_button("BTN_NORTH", 1, now=10.600)  # Y 重疊按下
    rec.on_physical_button("BTN_WEST", 0, now=10.750)   # X 放開 (250ms)
    rec.on_physical_button("BTN_NORTH", 0, now=10.800)  # Y 放開 (200ms)
    actions = rec.stop(now=11.0, trim_leading_silence=True)

    assert len(actions) == 2
    assert actions[0].button == "X"
    assert actions[0].start_ms == 0
    assert actions[0].duration_ms == 250
    assert actions[0].target == "p1"
    assert actions[1].button == "Y"
    assert actions[1].start_ms == 100
    assert actions[1].duration_ms == 200


def test_recorder_captures_lt_rt_trigger_edges_and_auto_closes_held() -> None:
    rec = MacroRecorder()
    rec.start(target="p2", now=1.0)
    rec.on_physical_triggers(200, 0, now=1.100)     # LT 按下
    rec.on_physical_button("BTN_SOUTH", 1, now=1.150)  # A 按下（未放開即停止）
    rec.on_physical_triggers(10, 0, now=1.300)      # LT 放開 (200ms)
    actions = rec.stop(now=1.400, trim_leading_silence=True)

    assert len(actions) == 2
    by_btn = {a.button: a for a in actions}
    assert by_btn["LT"].start_ms == 0
    assert by_btn["LT"].duration_ms == 200
    assert by_btn["LT"].target == "p2"
    assert by_btn["A"].start_ms == 50
    assert by_btn["A"].duration_ms == 250


def test_recorder_uses_custom_button_resolver() -> None:
    rec = MacroRecorder(resolve_button=lambda c: "RB" if c == "BTN_PADDLE_L" else None)
    rec.start(target="companion", now=0.0)
    rec.on_physical_button("BTN_PADDLE_L", 1, now=0.05)
    rec.on_physical_button("BTN_PADDLE_L", 0, now=0.15)
    actions = rec.stop(now=0.2, trim_leading_silence=True)

    assert len(actions) == 1
    assert actions[0].button == "RB"
    assert actions[0].target == "companion"
    assert actions[0].duration_ms == 100
