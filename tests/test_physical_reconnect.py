"""實體手把斷線重連測試。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from core.physical_gamepad_factory import refresh_physical_listener


class _ListenerWithReconnect:
    def __init__(self) -> None:
        self.reconnect_calls = 0
        self._ok = True

    def reconnect(self) -> bool:
        self.reconnect_calls += 1
        return self._ok

    def stop(self) -> None:
        raise AssertionError("stop should not be called when reconnect exists")

    def start(self) -> bool:
        raise AssertionError("start should not be called when reconnect exists")


class _ListenerFallback:
    def __init__(self) -> None:
        self.stopped = False
        self.started = False

    def stop(self) -> None:
        self.stopped = True

    def start(self) -> bool:
        self.started = True
        return True


def test_refresh_physical_listener_uses_reconnect() -> None:
    listener = _ListenerWithReconnect()
    assert refresh_physical_listener(listener) is True
    assert listener.reconnect_calls == 1


def test_refresh_physical_listener_reconnect_failure() -> None:
    listener = _ListenerWithReconnect()
    listener._ok = False
    assert refresh_physical_listener(listener) is False


def test_refresh_physical_listener_fallback_stop_start() -> None:
    listener = _ListenerFallback()
    assert refresh_physical_listener(listener) is True
    assert listener.stopped is True
    assert listener.started is True


def test_sdl_open_device_unlocked_success() -> None:
    from core.physical_gamepad_sdl import SdlPhysicalGamepadListener

    listener = SdlPhysicalGamepadListener(lambda e: None)
    mock_controller = MagicMock()
    mock_controller.attached.return_value = True
    mock_controller.name = "TestPad"
    mock_controller.get_mapping.return_value = {}
    mock_joy = MagicMock()
    mock_joy.get_name.return_value = "TestPad"
    mock_controller.as_joystick.return_value = mock_joy

    mock_ctl = MagicMock()
    mock_ctl.get_count.return_value = 1
    mock_ctl.is_controller.return_value = True
    mock_ctl.Controller.return_value = mock_controller

    with patch("core.physical_gamepad_sdl._ensure_pygame", return_value=MagicMock()), patch(
        "core.physical_gamepad_sdl._get_ctl", return_value=mock_ctl
    ):
        assert listener._open_device_unlocked() is True
        assert listener._controller is mock_controller
        assert listener._joy is mock_joy


def test_sdl_reconnect_closes_and_reopens() -> None:
    from core.physical_gamepad_sdl import SdlPhysicalGamepadListener

    listener = SdlPhysicalGamepadListener(lambda e: None)
    with patch.object(listener, "_close_device_unlocked") as close_mock, patch.object(
        listener, "_open_device_unlocked", return_value=True
    ) as open_mock:
        assert listener.reconnect() is True
        close_mock.assert_called_once()
        open_mock.assert_called_once()


def test_xinput_reconnect_rescans_slot() -> None:
    from core.physical_gamepad import PhysicalGamepadListener

    listener = PhysicalGamepadListener(lambda e: None, gamepad_index=2)
    with patch.object(
        PhysicalGamepadListener,
        "scan_connected_controllers",
        return_value=[0, 1],
    ):
        assert listener.reconnect() is True
        assert listener._gamepad_index == 0


def test_xinput_reconnect_no_device() -> None:
    from core.physical_gamepad import PhysicalGamepadListener

    listener = PhysicalGamepadListener(lambda e: None, gamepad_index=0)
    with patch.object(
        PhysicalGamepadListener,
        "scan_connected_controllers",
        return_value=[],
    ):
        assert listener.reconnect() is False


def test_scan_hid_gamepads_quits_temporary_controller_handles() -> None:
    from core import physical_gamepad_sdl as sdl_mod

    fake_joy = MagicMock()
    fake_joy.get_name.return_value = "IINE Avant T1"
    fake_joy.get_guid.return_value = "guid-123"
    fake_ctrl = MagicMock()
    fake_ctrl.name = "Switch Pro"
    fake_ctrl.as_joystick.return_value = fake_joy

    fake_ctl = MagicMock()
    fake_ctl.get_count.return_value = 1
    fake_ctl.is_controller.return_value = True
    fake_ctl.Controller.return_value = fake_ctrl

    with (
        patch.object(sdl_mod, "_ensure_pygame", return_value=MagicMock()),
        patch.object(sdl_mod, "_get_ctl", return_value=fake_ctl),
    ):
        devs = sdl_mod.scan_hid_gamepads()

    assert len(devs) == 1
    assert devs[0]["name"] == "IINE Avant T1"
    fake_ctrl.quit.assert_called_once()
