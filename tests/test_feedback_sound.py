"""feedback_sound 模組測試。"""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

import pytest

from core import feedback_sound


def test_play_macro_on_beep_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    beep = MagicMock()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winsound", MagicMock(Beep=beep))

    feedback_sound.play_macro_on()
    beep.assert_called_once_with(880, 80)


def test_play_macro_off_beep_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    beep = MagicMock()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winsound", MagicMock(Beep=beep))

    feedback_sound.play_macro_off()
    beep.assert_called_once_with(440, 120)


def test_play_follow_on_beep_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    beep = MagicMock()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winsound", MagicMock(Beep=beep))

    feedback_sound.play_follow_on()
    assert beep.call_count == 2
    beep.assert_any_call(784, 70)
    beep.assert_any_call(988, 70)


def test_play_follow_off_beep_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    beep = MagicMock()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winsound", MagicMock(Beep=beep))

    feedback_sound.play_follow_off()
    beep.assert_called_once_with(392, 120)


def test_play_sounds_skipped_non_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    beep = MagicMock()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "winsound", MagicMock(Beep=beep))

    feedback_sound.play_macro_on()
    feedback_sound.play_follow_on()
    feedback_sound.play_switch_to_p1()
    feedback_sound.play_switch_to_p2()
    beep.assert_not_called()


def test_play_switch_p1_p2_beeps_distinct_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    beep = MagicMock()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winsound", MagicMock(Beep=beep))

    feedback_sound.play_switch_to_p1()
    assert beep.call_count == 1
    p1_call = beep.call_args_list[0]

    beep.reset_mock()
    feedback_sound.play_switch_to_p2()
    assert beep.call_count == 2
    assert beep.call_args_list[0] != p1_call
