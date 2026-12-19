"""針對實戰反饋 3 項修正的自動化測試：ViGEm 拔除釋放、巨集開關短冷卻/防長按、HidHide 解析與指令流。"""

from __future__ import annotations

import json
from pathlib import Path

from core.gamepad_manager import GamepadManager
from core.hidhide_manager import (
    apply_hide_for_poe2,
    parse_cli_flag_lines,
    parse_hidhide_devices_json,
)
from core.hotkey_manager import HotkeyManager


def test_gamepad_manager_shutdown_unplugs_and_clears_slots(monkeypatch) -> None:
    unplugged: list[object] = []

    class _FakePad:
        def __init__(self) -> None:
            self.reset_called = False

        def reset(self) -> None:
            self.reset_called = True

        def update(self) -> None:
            pass

    monkeypatch.setattr("core.gamepad_manager.vg.VX360Gamepad", _FakePad)
    monkeypatch.setattr(
        "core.gamepad_manager._unplug_vgamepad",
        lambda pad: unplugged.append(pad),
    )

    mgr = GamepadManager(count=2)
    assert len(mgr.gamepads) == 2
    pads_snapshot = list(mgr.gamepads)

    mgr.shutdown()
    assert mgr.gamepads == []
    assert unplugged == pads_snapshot
    assert all(p.reset_called for p in pads_snapshot)

    # 重複呼叫 shutdown 應為安全 no-op
    mgr.shutdown()
    assert len(unplugged) == 2


def test_hotkey_manager_suppresses_os_key_repeat_for_toggle_hotkey(monkeypatch) -> None:
    press_handlers: list = []
    release_handlers: list = []

    monkeypatch.setattr(
        "core.hotkey_manager.keyboard.on_press_key",
        lambda _k, fn, suppress=False: press_handlers.append(fn) or fn,
    )
    monkeypatch.setattr(
        "core.hotkey_manager.keyboard.on_release_key",
        lambda _k, fn, suppress=False: release_handlers.append(fn) or fn,
    )
    monkeypatch.setattr("core.hotkey_manager.keyboard.unhook", lambda _h: None)

    fires: list[int] = []
    hm = HotkeyManager()
    assert hm.register("f10", lambda: fires.append(1))
    assert len(press_handlers) == 1 and len(release_handlers) == 1

    # 模擬長按 F10：Windows 連發 5 次 press 事件，只應觸發 1 次！
    for _ in range(5):
        press_handlers[0](None)
    assert len(fires) == 1

    # 放開後再按才觸發第 2 次
    release_handlers[0](None)
    press_handlers[0](None)
    assert len(fires) == 2
    hm.unregister_all()


def test_macro_slot_card_toggle_cooldown_blocks_rapid_bounce(tmp_path) -> None:
    from PySide6.QtWidgets import QApplication

    from ui.macro_page import MacroSlotCard
    from ui.qt_utils import MainThreadDispatcher

    app = QApplication.instance() or QApplication([])
    dispatcher = MainThreadDispatcher()

    class _FakeMgr:
        count = 2

        def press_button(self, *_a) -> None:
            pass

        def release_button(self, *_a) -> None:
            pass

        def reset_all(self, *_a) -> None:
            pass

    script = tmp_path / "toggle_cd.json"
    script.write_text(
        json.dumps(
            {
                "name": "開關防抖測試",
                "target": "p2",
                "trigger_mode": "toggle_loop",
                "actions": [{"type": "wait", "duration_ms": 200}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    slot = MacroSlotCard(
        slot_index=0,
        dispatcher=dispatcher,
        get_active_player=lambda: 0,
        on_remove=lambda _c: None,
        on_capture_start=lambda: None,
        on_capture_end=lambda: None,
    )
    slot.load_path(str(script))
    slot.activate(_FakeMgr())  # type: ignore[arg-type]

    # 第一次按 → 啟動
    slot.on_hotkey_press()
    app.processEvents()
    assert slot.is_running is True

    # 立刻再觸發（在 350ms 內）→ 應被內置短 CD 擋掉，保持運行！
    slot.on_hotkey_press()
    app.processEvents()
    assert slot.is_running is True

    # 模擬過了 CD → 再按即可正常關閉
    slot._last_toggle_ts -= 1.0
    slot.on_hotkey_press()
    app.processEvents()
    assert slot.is_running is False
    slot.deactivate()


def test_hidhide_device_parsing_and_inverse_poe2_command_flow(monkeypatch) -> None:
    sample_json = json.dumps(
        [
            {
                "friendlyName": "GameSir-Dongle",
                "devices": [
                    {
                        "description": "GameSir Controller",
                        "deviceInstancePath": r"HID\VID_3537&PID_1041\7&1234",
                        "present": True,
                    }
                ],
            },
            {
                "friendlyName": "Xbox 360 Controller for Windows",
                "devices": [
                    {
                        "description": "ViGEmBus Virtual Xbox 360",
                        "deviceInstancePath": r"ROOT\VIGEMBUS\0000",
                        "present": True,
                    }
                ],
            },
        ]
    )
    devs = parse_hidhide_devices_json(
        sample_json, hidden_set={r"HID\VID_3537&PID_1041\7&1234"}
    )
    assert len(devs) == 2
    assert devs[0].is_hidden is True
    assert devs[0].is_likely_virtual is False
    assert devs[1].is_likely_virtual is True

    parsed_apps = parse_cli_flag_lines(
        '--app-reg "C:\\Games\\PathOfExileSteam.exe"\n', "--app-reg"
    )
    assert parsed_apps == [r"C:\Games\PathOfExileSteam.exe"]

    calls: list[list[str]] = []
    monkeypatch.setattr("core.hidhide_manager.find_hidhide_cli", lambda: Path("HidHideCLI.exe"))

    def _fake_run(_cli, args, **_kw):
        calls.append(list(args))
        return 0, "", ""

    monkeypatch.setattr("core.hidhide_manager._run_cli", _fake_run)
    res = apply_hide_for_poe2(
        device_instances=[r"HID\VID_3537&PID_1041\7&1234"],
        poe2_exe_paths=[r"C:\Games\PathOfExileSteam.exe"],
        inverse_only_poe2=True,
    )
    assert res.ok is True
    assert ["--app-reg", r"C:\Games\PathOfExileSteam.exe"] in calls
    assert ["--inv-on"] in calls
    assert ["--dev-hide", r"HID\VID_3537&PID_1041\7&1234"] in calls
    assert ["--cloak-on"] in calls
