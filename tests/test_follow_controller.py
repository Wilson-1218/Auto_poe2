"""FollowController 單元測試（不需 ViGEm / GUI）。"""

from __future__ import annotations

from unittest.mock import MagicMock

import numpy as np
import vgamepad as vg

from automation.follow_controller import FollowController
from vision.minimap_analyzer import MinimapState


def test_find_path_uses_initialized_astar_cache() -> None:
    """回歸：_find_path 不應因缺少 _astar_walk_cache 而 AttributeError。"""
    fc = FollowController(MagicMock())
    assert isinstance(fc._astar_walk_cache, dict)

    mask = np.zeros((20, 40), dtype=np.uint8)
    mask[5:15, 18:22] = 255
    path, margin = fc._find_path(mask, (5, 10), (35, 10))
    assert len(path) >= 2
    assert margin == 0


def test_should_fire_blink_when_far_and_enabled() -> None:
    fc = FollowController(MagicMock())
    fc.blink_enabled = True
    fc.blink_min_distance_px = 80.0
    fc.blink_cooldown_sec = 3.0
    now = 100.0

    assert fc._should_start_blink(100.0, now) is True


def test_should_not_fire_blink_when_close() -> None:
    fc = FollowController(MagicMock())
    fc.blink_enabled = True
    fc.blink_min_distance_px = 80.0

    assert fc._should_start_blink(50.0, 100.0) is False


def test_should_not_fire_blink_when_disabled() -> None:
    fc = FollowController(MagicMock())
    fc.blink_enabled = False
    fc.blink_min_distance_px = 80.0

    assert fc._should_start_blink(100.0, 100.0) is False


def test_should_not_fire_blink_during_cooldown() -> None:
    fc = FollowController(MagicMock())
    fc.blink_enabled = True
    fc.blink_min_distance_px = 80.0
    fc.blink_cooldown_sec = 3.0
    fc._last_blink_at = 100.0

    assert fc._should_start_blink(100.0, 101.0) is False
    assert fc._should_start_blink(100.0, 103.0) is True


def test_should_not_fire_blink_while_button_held() -> None:
    fc = FollowController(MagicMock())
    fc.blink_enabled = True
    fc.blink_min_distance_px = 80.0
    fc._blink_release_at = 100.08

    assert fc._should_start_blink(100.0, 100.0) is False


def test_should_not_fire_blink_near_stop_zone() -> None:
    fc = FollowController(MagicMock())
    fc.blink_enabled = True
    fc.blink_min_distance_px = 55.0
    fc.stop_distance = 15.0
    fc.resume_hysteresis_px = 8.0

    assert fc._should_start_blink(20.0, 100.0) is False


def test_blink_distance_hysteresis_requires_rearm() -> None:
    fc = FollowController(MagicMock())
    fc.blink_enabled = True
    fc.blink_min_distance_px = 80.0
    fc.blink_distance_hysteresis_px = 10.0
    fc.stop_distance = 15.0
    fc.resume_hysteresis_px = 8.0

    fc._blink_distance_armed = False
    assert fc._should_start_blink(85.0, 100.0) is False
    assert fc._should_start_blink(95.0, 100.0) is True


def test_stick_smoothing_reduces_sudden_flip() -> None:
    fc = FollowController(MagicMock())
    fc.stick_smoothing_alpha = 0.25

    first = fc._apply_stick_smoothing((1.0, 0.0))
    assert first == (1.0, 0.0)

    second = fc._apply_stick_smoothing((-1.0, 0.0))
    assert second[0] > -1.0
    assert abs(second[0]) < 1.0


def test_effective_self_pos_rejects_spurious_jump() -> None:
    fc = FollowController(MagicMock())
    fc.self_max_jump_px = 70.0
    fc.self_jump_dist_delta_px = 35.0
    fc._last_valid_self_pos = (184, 144)

    mstate = MinimapState(
        self_pos=(326, 165),
        target_pos=(177, 138),
        wall_mask=np.zeros((10, 10), dtype=np.uint8),
        self_pos_raw=(326, 165),
    )
    pos, rejected = fc._effective_self_pos(mstate)
    assert rejected is True
    assert pos == (184, 144)


def test_resume_hysteresis_stays_at_target_until_beyond_band() -> None:
    """貼近停步後，距離需超過 stop+hysteresis 才恢復跟隨。"""
    fc = FollowController(MagicMock())
    fc.stop_distance = 15.0
    fc.resume_hysteresis_px = 8.0
    fc.blink_enabled = False
    mask = np.zeros((80, 80), dtype=np.uint8)

    near = MinimapState(
        self_pos=(10, 40),
        target_pos=(20, 40),
        wall_mask=mask,
    )
    fs1 = fc._process(near)
    assert fs1.status == "at_target"

    still_near = MinimapState(
        self_pos=(10, 40),
        target_pos=(28, 40),  # dist=18 < 15+8
        wall_mask=mask,
    )
    fs2 = fc._process(still_near)
    assert fs2.status == "at_target"

    far = MinimapState(
        self_pos=(10, 40),
        target_pos=(40, 40),  # dist=30 > 23
        wall_mask=mask,
    )
    fs3 = fc._process(far)
    assert fs3.status == "following"


def test_blink_aims_toward_target_before_press() -> None:
    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.blink_enabled = True
    fc.blink_min_distance_px = 80.0
    fc.blink_face_sec = 0.2
    fc.controller = 0
    now = 10.0

    aiming = fc._handle_blink(now, 100.0, (0, 0), (100, 0))
    assert aiming is True
    mgr.joystick_move.assert_called()
    move_args = mgr.joystick_move.call_args
    assert move_args[0][1] > 0.9  # 朝右（目標在東側）
    mgr.press_button.assert_not_called()

    fc._handle_blink(now + 0.25, 100.0, (0, 0), (100, 0))
    mgr.press_button.assert_called_once()


def test_blink_press_and_scheduled_release() -> None:
    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.blink_button = "B"
    fc.blink_press_ms = 80
    fc.controller = 0
    now = 10.0

    fc._fire_blink(now)
    mgr.press_button.assert_called_once_with(
        0, vg.XUSB_BUTTON.XUSB_GAMEPAD_B
    )
    mgr.release_button.assert_not_called()

    fc._poll_blink_release(now + 0.05)
    mgr.release_button.assert_not_called()

    fc._poll_blink_release(now + 0.09)
    mgr.release_button.assert_called_once_with(
        0, vg.XUSB_BUTTON.XUSB_GAMEPAD_B
    )


def test_release_blink_immediate_on_stop() -> None:
    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.blink_button = "B"
    fc.controller = 0
    fc._blink_release_at = 100.0

    fc._release_blink_immediate()
    mgr.release_button.assert_called_once()
    assert fc._blink_release_at is None
