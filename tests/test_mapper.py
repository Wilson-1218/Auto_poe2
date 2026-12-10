"""InputMapper 單元測試（不需 ViGEm）。"""

from __future__ import annotations

from unittest.mock import MagicMock, call

import vgamepad as vg

from core.mapper import ButtonBinding, InputMapper
from core.physical_gamepad import PhysicalEvent


def test_dual_sync_and_override_are_threadsafe_flags() -> None:
    mgr = MagicMock()
    mgr.count = 2
    mapper = InputMapper(mgr, bindings={})
    mapper.set_physical_dual_sync(True)
    assert mapper.physical_dual_sync is True
    mapper.set_physical_output_override(1)
    assert mapper.physical_output_override == 1
    mapper.set_physical_dual_sync(False)
    mapper.set_physical_output_override(None)
    assert mapper.physical_dual_sync is False
    assert mapper.physical_output_override is None


def test_paused_releases_held_button() -> None:
    mgr = MagicMock()
    mgr.count = 2
    binding = ButtonBinding(0, vg.XUSB_BUTTON.XUSB_GAMEPAD_A)
    mapper = InputMapper(mgr, bindings={"a": binding})
    mapper._held_keys.add("a")
    mapper.paused = True
    assert mapper.paused is True
    assert "a" not in mapper._held_keys
    mgr.release_button.assert_called()


def test_add_binding_under_lock() -> None:
    mgr = MagicMock()
    mapper = InputMapper(mgr, bindings={})
    b = ButtonBinding(0, vg.XUSB_BUTTON.XUSB_GAMEPAD_B)
    mapper.add_binding("b", b)
    assert "b" in mapper._bindings


def test_physical_press_release_dual_sync_and_override() -> None:
    mgr = MagicMock()
    mgr.count = 2
    btn = vg.XUSB_BUTTON.XUSB_GAMEPAD_A
    mapper = InputMapper(mgr, bindings={})
    mapper.reload_physical_bindings({"BTN_SOUTH": ButtonBinding(0, btn)})

    mapper.set_physical_dual_sync(True)
    mapper._on_physical_event(PhysicalEvent(code="BTN_SOUTH", value=1))
    assert mgr.press_button.call_count == 2
    mgr.press_button.assert_has_calls(
        [
            call(controller_index=0, button=btn),
            call(controller_index=1, button=btn),
        ],
        any_order=True,
    )

    mapper._on_physical_event(PhysicalEvent(code="BTN_SOUTH", value=0))
    assert mgr.release_button.call_count == 2

    mgr.reset_mock()
    mapper.set_physical_dual_sync(False)
    mapper.set_physical_output_override(1)
    mapper._on_physical_event(PhysicalEvent(code="BTN_SOUTH", value=1))
    mgr.press_button.assert_called_once_with(controller_index=1, button=btn)

    mapper._on_physical_event(PhysicalEvent(code="BTN_SOUTH", value=0))
    mgr.release_button.assert_called_once_with(controller_index=1, button=btn)
