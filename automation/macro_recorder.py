"""
automation/macro_recorder.py
實體手把即時錄製器（支援數位按鍵、SDL 背鍵與類比板機 LT/RT，輸出雙軌時間軸 MacroAction）。
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from automation.macro_engine import MacroAction
from core.constants import MACRO_VALID_BUTTONS

# 若使用者尚未為某實體鍵建立對應，採標準 Xbox 位置對應作為預設錄製按鍵名
_DEFAULT_PHYS_TO_VIRTUAL: dict[str, str] = {
    "BTN_SOUTH": "A",
    "BTN_EAST": "B",
    "BTN_WEST": "X",
    "BTN_NORTH": "Y",
    "BTN_TL": "LB",
    "BTN_TR": "RB",
    "BTN_SELECT": "BACK",
    "BTN_START": "START",
    "BTN_THUMBL": "L3",
    "BTN_THUMBR": "R3",
    "DPAD_UP": "D-PAD UP",
    "DPAD_DOWN": "D-PAD DOWN",
    "DPAD_LEFT": "D-PAD LEFT",
    "DPAD_RIGHT": "D-PAD RIGHT",
}

_TRIG_PRESS_THRESH = 128
_TRIG_RELEASE_THRESH = 64


class MacroRecorder:
    """
    從實體手把即時錄製連招動作並輸出雙軌時間軸（start_ms + duration_ms）。

    支援重疊按壓（例如按住 LT 的同時依序按 X、Y）。
    """

    def __init__(
        self,
        *,
        resolve_button: Callable[[str], str | None] | None = None,
    ) -> None:
        self._resolve_button = resolve_button
        self._lock = threading.Lock()
        self._recording: bool = False
        self._target: str = "p1"
        self._t0: float = 0.0
        self._pressed_since: dict[str, int] = {}   # virtual_btn -> start_ms
        self._recorded: list[MacroAction] = []
        self._lt_down: bool = False
        self._rt_down: bool = False

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    def start(self, *, target: str = "p1", now: float | None = None) -> None:
        with self._lock:
            self._recording = True
            self._target = target
            self._t0 = time.monotonic() if now is None else float(now)
            self._pressed_since.clear()
            self._recorded.clear()
            self._lt_down = False
            self._rt_down = False

    def stop(
        self,
        *,
        now: float | None = None,
        trim_leading_silence: bool = True,
        min_duration_ms: int = 35,
    ) -> list[MacroAction]:
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            if not self._recording:
                return []
            self._recording = False
            end_ms = max(0, int(round((ts - self._t0) * 1000.0)))
            # 自動收尾仍處於按住狀態的鍵
            for vbtn, s_ms in list(self._pressed_since.items()):
                dur = max(min_duration_ms, end_ms - s_ms)
                self._recorded.append(
                    MacroAction(
                        type="button_press",
                        button=vbtn,
                        duration_ms=dur,
                        target=self._target,
                        start_ms=s_ms,
                    )
                )
            self._pressed_since.clear()
            actions = sorted(
                self._recorded,
                key=lambda a: (a.start_ms or 0, a.duration_ms),
            )
            self._recorded.clear()

        if trim_leading_silence and actions:
            first_ms = actions[0].start_ms or 0
            if first_ms > 0:
                for a in actions:
                    if a.start_ms is not None:
                        a.start_ms = max(0, a.start_ms - first_ms)
        return actions

    def on_physical_button(
        self, code: str, value: int, *, now: float | None = None
    ) -> None:
        with self._lock:
            if not self._recording:
                return
            vbtn = self._map_code(code)
            if not vbtn or vbtn not in MACRO_VALID_BUTTONS:
                return
            ts = time.monotonic() if now is None else float(now)
            ms = max(0, int(round((ts - self._t0) * 1000.0)))
            if value == 1:
                if vbtn not in self._pressed_since:
                    self._pressed_since[vbtn] = ms
            elif value == 0:
                s_ms = self._pressed_since.pop(vbtn, None)
                if s_ms is not None:
                    dur = max(35, ms - s_ms)
                    self._recorded.append(
                        MacroAction(
                            type="button_press",
                            button=vbtn,
                            duration_ms=dur,
                            target=self._target,
                            start_ms=s_ms,
                        )
                    )

    def on_physical_triggers(
        self, left_trigger: int, right_trigger: int, *, now: float | None = None
    ) -> None:
        """將類比板機 LT / RT 門檻邊緣錄成 button_press（含重疊按住）。"""
        with self._lock:
            if not self._recording:
                return
            ts = time.monotonic() if now is None else float(now)
            ms = max(0, int(round((ts - self._t0) * 1000.0)))
            for name, val, is_down_attr in (
                ("LT", int(left_trigger), "_lt_down"),
                ("RT", int(right_trigger), "_rt_down"),
            ):
                was_down = bool(getattr(self, is_down_attr))
                if not was_down and val >= _TRIG_PRESS_THRESH:
                    setattr(self, is_down_attr, True)
                    self._pressed_since[name] = ms
                elif was_down and val <= _TRIG_RELEASE_THRESH:
                    setattr(self, is_down_attr, False)
                    s_ms = self._pressed_since.pop(name, None)
                    if s_ms is not None:
                        self._recorded.append(
                            MacroAction(
                                type="button_press",
                                button=name,
                                duration_ms=max(35, ms - s_ms),
                                target=self._target,
                                start_ms=s_ms,
                            )
                        )

    def _map_code(self, code: str) -> str | None:
        if self._resolve_button is not None:
            mapped = self._resolve_button(code)
            if mapped:
                return mapped
        return _DEFAULT_PHYS_TO_VIRTUAL.get(code)
