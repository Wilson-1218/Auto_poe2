"""巨集、跟隨等 UI 回饋音效（Windows 系統蜂鳴）。"""

from __future__ import annotations

import sys


def play_macro_on() -> None:
    """巨集啟動：高音短促。"""
    _beep(880, 80)


def play_macro_off() -> None:
    """巨集停止：低音稍長。"""
    _beep(440, 120)


def play_follow_on() -> None:
    """跟隨啟動：上行雙音。"""
    _beep(784, 70)
    _beep(988, 70)


def play_follow_off() -> None:
    """跟隨停止：單音低音。"""
    _beep(392, 120)


def play_switch_to_p1() -> None:
    """切換主控至 P1（P2 跟隨 P1）：單音中低頻。"""
    _beep(523, 65)


def play_switch_to_p2() -> None:
    """切換主控至 P2（P1 跟隨 P2）：清脆雙上行音。"""
    _beep(659, 50)
    _beep(1047, 65)


def _beep(frequency: int, duration_ms: int) -> None:
    if sys.platform != "win32":
        return
    try:
        import winsound

        winsound.Beep(frequency, duration_ms)
    except Exception:
        pass
