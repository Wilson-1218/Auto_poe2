"""
automation/macro_engine.py
Auto_POE2 2.0 雙軌並行協同巨集引擎（MacroEngine v2）

核心特性：
  1. 雙軌並行時間軸：每個動作支援絕對起點 start_ms 與持續時間 duration_ms，
     允許 P1 與 P2 同時或精準錯開執行重疊動作（如 0ms P1 按 LT、120ms P2 同步放技能）。
     未指定 start_ms 的舊版 JSON 腳本自動相容為循序排程。
  2. 動態目標角色（target）：
     - "p1"        → 控制器 1 (0)
     - "p2"        → 控制器 2 (1)
     - "both"      → P1 + P2 同時觸發
     - "active"    → 目前實體手把主控角色（隨 F9 切換動態跟隨）
     - "companion" → 目前副手／跟隨者（隨 F9 切換動態跟隨）
  3. 四種觸發模式（trigger_mode）：
     - "once"        ：單次執行完畢即停止
     - "toggle_loop" ：切換開關連續循環
     - "hold"        ：按住熱鍵連發，放開即停
     - "interval"    ：週期定時施放（每隔 interval_sec 秒自動重放，冷卻期間不阻塞跟隨）
  4. 精準輸出追蹤 + 週期跟隨禮讓（on_cycle_start / on_cycle_end）：
     只釋放本巨集按過／推過的輸出，且短巨集播完可自動恢復原本運行中的自動跟隨。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from core.constants import (
    BUTTON_NAME_TO_CONST,
    MACRO_VALID_BUTTONS,
    TRIGGER_BUTTON_NAMES,
)
from core.gamepad_manager import GamepadManager

VALID_TARGETS: tuple[str, ...] = ("p1", "p2", "both", "active", "companion")

TARGET_LABELS: dict[str, str] = {
    "p1": "P1（控制器 1）",
    "p2": "P2（控制器 2）",
    "both": "P1 + P2 同時",
    "active": "目前主控",
    "companion": "目前副手（跟隨者）",
}

VALID_TRIGGER_MODES: tuple[str, ...] = (
    "once",
    "toggle_loop",
    "hold",
    "interval",
    "on_active_input",
)

TRIGGER_MODE_LABELS: dict[str, str] = {
    "once": "單次執行",
    "toggle_loop": "切換循環",
    "hold": "按住連發",
    "interval": "週期定時",
    "on_active_input": "連動觸發（主控開打）",
}

VALID_TRIGGER_STYLES: tuple[str, ...] = ("press", "hold")

VALID_FOLLOW_POLICIES: tuple[str, ...] = ("auto_yield", "coexist", "always_yield")

FOLLOW_POLICY_LABELS: dict[str, str] = {
    "auto_yield": "⚡ 智慧協同（純按鍵邊走邊放，含搖桿才零延遲暫停）",
    "coexist": "🟢 邊走邊放（絕不暫停自動跟隨）",
    "always_yield": "⏸ 執行期間零延遲暫停左搖桿（不砍執行緒）",
}

FOLLOW_POLICY_SHORT: dict[str, str] = {
    "auto_yield": "⚡ 智慧協同",
    "coexist": "🟢 邊走邊放",
    "always_yield": "⏸ 暫停跟隨",
}

ACTIVE_TRIGGER_CHOICES: list[tuple[list[str], str, str]] = [
    (["RT"], "hold", "按住 RT 時"),
    (["RT"], "press", "按下 RT"),
    (["LT"], "hold", "按住 LT 時"),
    (["LT"], "press", "按下 LT"),
    (["X"], "hold", "按住 X 時"),
    (["X"], "press", "按下 X"),
    (["Y"], "hold", "按住 Y 時"),
    (["Y"], "press", "按下 Y"),
    (["A"], "hold", "按住 A 時"),
    (["A"], "press", "按下 A"),
    (["B"], "hold", "按住 B 時"),
    (["B"], "press", "按下 B"),
    (["RB"], "hold", "按住 RB 時"),
    (["RB"], "press", "按下 RB"),
    (["LB"], "hold", "按住 LB 時"),
    (["LB"], "press", "按下 LB"),
    (["RT", "LT", "X", "Y", "A", "B", "RB", "LB"], "hold", "按住任意技能鍵時"),
    (["RT", "LT", "X", "Y", "A", "B", "RB", "LB"], "press", "按下任意技能鍵"),
]


def resolve_target_controllers(
    target: str,
    *,
    active_player: int = 0,
    controller_count: int = 2,
) -> list[int]:
    """將目標語意字串解析為實際 0-based 虛擬手把索引清單。"""
    t = (target or "p1").strip().lower()
    act = 1 if active_player == 1 and controller_count > 1 else 0
    comp = 1 - act if controller_count > 1 else 0
    if t == "p1":
        return [0]
    if t == "p2":
        return [1] if controller_count > 1 else [0]
    if t == "both":
        return list(range(controller_count))
    if t == "active":
        return [act]
    if t == "companion":
        return [comp]
    return [0]


def target_from_controller_index(controller_index: int) -> str:
    return "p2" if int(controller_index) == 1 else "p1"


@dataclass
class MacroAction:
    """單一巨集動作資料結構（支援循序與雙軌絕對 start_ms）。"""

    type: str
    button: str | None = None
    stick: str = "left"
    x: float = 0.0
    y: float = 0.0
    value: int = 0
    duration_ms: int = 0
    controller: int | None = None       # 舊版相容
    target: str | None = None           # p1 | p2 | both | active | companion
    start_ms: int | None = None         # None=接續前一個動作；>=0=雙軌絕對起點


@dataclass
class MacroScript:
    """完整的巨集腳本資料（向後相容 v1 JSON，擴充 v2 雙軌與觸發模式）。"""

    name: str = "未命名腳本"
    controller: int = 0
    target: str = "p1"
    loop: bool = False
    trigger_mode: str = "once"          # once | toggle_loop | hold | interval | on_active_input
    interval_sec: float = 0.0           # interval / on_active_input 的冷卻秒數
    trigger_buttons: list[str] = field(default_factory=lambda: ["RT"])
    trigger_style: str = "press"        # press（按下邊緣）| hold（按住期間冷卻一好即觸發）
    follow_policy: str = "auto_yield"   # auto_yield | coexist | always_yield
    actions: list[MacroAction] = field(default_factory=list)

    def has_joystick_action(self) -> bool:
        return any(a.type == "joystick" for a in self.actions)

    def should_yield_follow(self) -> bool:
        """回傳此腳本執行時是否需要短暫禮讓自動跟隨左搖桿（絕不停止跟隨執行緒）。"""
        pol = (self.follow_policy or "auto_yield").strip().lower()
        if pol == "coexist":
            return False
        if pol == "always_yield":
            return True
        return self.has_joystick_action()


@dataclass(frozen=True)
class _TimelineEvent:
    time_ms: int
    order: int
    kind: str           # btn_down | btn_up | stick_set | stick_zero | trig_set | trig_zero | noop
    action_index: int
    controllers: tuple[int, ...]
    button: str | None = None
    stick: str = "left"
    x: float = 0.0
    y: float = 0.0
    value: int = 0


def compute_action_spans(actions: list[MacroAction]) -> list[tuple[int, int]]:
    """
    計算每個動作在時間軸上的 (start_ms, end_ms)。
    若動作有明確 start_ms 則採該值，否則緊接前一個循序游標。
    """
    spans: list[tuple[int, int]] = []
    cursor = 0
    for act in actions:
        dur = max(0, int(act.duration_ms))
        s = cursor if act.start_ms is None else max(0, int(act.start_ms))
        e = s + dur
        spans.append((s, e))
        if act.start_ms is None:
            cursor = e
        else:
            cursor = max(cursor, e)
    return spans


def total_timeline_ms(actions: list[MacroAction]) -> int:
    spans = compute_action_spans(actions)
    return max((e for _, e in spans), default=0)


class MacroEngine:
    """雙軌並行協同巨集執行引擎。"""

    _VALID_TYPES = frozenset({
        "button_press",
        "button_hold",
        "button_release",
        "joystick",
        "trigger",
        "wait",
    })

    def __init__(
        self,
        manager: GamepadManager,
        *,
        get_active_player: Callable[[], int] | None = None,
    ) -> None:
        self._manager = manager
        self._get_active_player = get_active_player or (lambda: 0)
        self._script: MacroScript | None = None
        self._script_path: str = ""
        self._thread: threading.Thread | None = None

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._combat_trigger_event = threading.Event()
        self._input_lock = threading.Lock()
        self._held_active_buttons: set[str] = set()

        self._is_running: bool = False
        self._is_paused: bool = False
        self._is_armed_waiting: bool = False
        self._current_action_index: int = 0
        self._controller_override: int | None = None
        self._target_override: str | None = None
        self._active_controllers: set[int] = set()

        self._output_lock = threading.Lock()
        self._held_buttons: set[tuple[int, int]] = set()
        self._active_sticks: set[tuple[int, str]] = set()
        self._active_triggers: set[tuple[int, str]] = set()

        # 回呼
        self.on_progress: Callable[[int, int], None] | None = None
        self.on_finished: Callable[[], None] | None = None
        self.on_error: Callable[[str], None] | None = None
        # interval / on_active_input 模式倒數回呼（秒；0 表示正在執行中）
        self.on_countdown: Callable[[float], None] | None = None
        # on_active_input 待命狀態回呼（True=等待主控按鍵觸發；False=已觸發或冷卻中）
        self.on_armed: Callable[[bool], None] | None = None
        # 單輪動作開始／結束時通知外部（供跟隨系統短暫讓路並於結束後自動恢復）
        self.on_cycle_start: Callable[[set[int]], None] | None = None
        self.on_cycle_end: Callable[[set[int]], None] | None = None

    # ── 屬性 ──────────────────────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self._is_running

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def is_armed_waiting(self) -> bool:
        return self._is_armed_waiting

    @property
    def script(self) -> MacroScript | None:
        return self._script

    @property
    def script_path(self) -> str:
        return self._script_path

    def should_yield_follow(self) -> bool:
        if self._script is None:
            return False
        return self._script.should_yield_follow()

    @property
    def current_action_index(self) -> int:
        return self._current_action_index

    # ── 腳本載入與解析 ────────────────────────────────────────────────

    def load_script(self, path: str) -> MacroScript:
        if self._is_running:
            raise RuntimeError("請先停止執行中的腳本再載入新腳本。")
        file_path = Path(path)
        if not file_path.exists():
            raise FileNotFoundError(f"找不到腳本檔案：{path}")
        with file_path.open(encoding="utf-8") as f:
            raw: Any = json.load(f)
        script = self._parse_script(raw)
        self._script = script
        self._script_path = str(file_path.resolve())
        self._current_action_index = 0
        return script

    def load_script_object(self, script: MacroScript) -> None:
        if self._is_running:
            raise RuntimeError("請先停止執行中的腳本再載入新腳本。")
        self._script = script
        self._current_action_index = 0

    def _parse_script(self, data: Any) -> MacroScript:
        if not isinstance(data, dict):
            raise ValueError("JSON 根節點必須是物件（{}）。")
        actions_raw = data.get("actions", [])
        if not isinstance(actions_raw, list):
            raise ValueError("'actions' 欄位必須是陣列（[]）。")
        actions = [self._parse_action(item, i) for i, item in enumerate(actions_raw)]

        controller_val = data.get("controller", 0)
        try:
            controller_int = int(controller_val)
        except (TypeError, ValueError):
            raise ValueError(f"'controller' 欄位必須是整數，收到：{controller_val!r}")
        if controller_int < 0 or controller_int >= self._manager.count:
            raise ValueError(
                f"'controller' 值 {controller_int} 超出範圍（0 ~ {self._manager.count - 1}）"
            )

        raw_target = data.get("target")
        if raw_target is not None:
            target = str(raw_target).strip().lower()
            if target not in VALID_TARGETS:
                raise ValueError(f"無效的 target={raw_target!r}")
        else:
            target = target_from_controller_index(controller_int)

        legacy_loop = bool(data.get("loop", False))
        raw_mode = data.get("trigger_mode")
        if raw_mode is not None:
            trigger_mode = str(raw_mode).strip().lower()
            if trigger_mode not in VALID_TRIGGER_MODES:
                raise ValueError(f"無效的 trigger_mode={raw_mode!r}")
        else:
            trigger_mode = "toggle_loop" if legacy_loop else "once"

        interval_sec = max(0.0, float(data.get("interval_sec", 0.0)))
        if trigger_mode == "interval" and interval_sec <= 0.0:
            interval_sec = 5.0

        raw_trig = data.get("trigger_buttons")
        trig_btns: list[str] = []
        if isinstance(raw_trig, list):
            for b in raw_trig:
                bs = str(b).strip()
                if bs in MACRO_VALID_BUTTONS and bs not in trig_btns:
                    trig_btns.append(bs)
        if not trig_btns:
            trig_btns = ["RT"]

        raw_style = str(data.get("trigger_style") or "press").strip().lower()
        trig_style = raw_style if raw_style in VALID_TRIGGER_STYLES else "press"

        raw_pol = str(data.get("follow_policy") or "auto_yield").strip().lower()
        follow_pol = raw_pol if raw_pol in VALID_FOLLOW_POLICIES else "auto_yield"

        return MacroScript(
            name=str(data.get("name", "未命名腳本")),
            controller=controller_int,
            target=target,
            loop=legacy_loop or trigger_mode == "toggle_loop",
            trigger_mode=trigger_mode,
            interval_sec=interval_sec,
            trigger_buttons=trig_btns,
            trigger_style=trig_style,
            follow_policy=follow_pol,
            actions=actions,
        )

    def _parse_action(self, data: Any, index: int) -> MacroAction:
        if not isinstance(data, dict):
            raise ValueError(f"actions[{index}] 必須是物件（{{}}）。")
        action_type = str(data.get("type", ""))
        if not action_type:
            raise ValueError(f"actions[{index}] 缺少 'type' 欄位。")
        if action_type not in self._VALID_TYPES:
            raise ValueError(f"actions[{index}] type='{action_type}' 無效。")

        if action_type in ("button_press", "button_hold", "button_release"):
            btn = data.get("button")
            if not btn:
                raise ValueError(f"actions[{index}] 缺少 'button' 欄位。")
            if btn not in MACRO_VALID_BUTTONS:
                raise ValueError(f"actions[{index}] button='{btn}' 無效。")

        if action_type == "joystick":
            stick = data.get("stick", "left")
            if stick not in ("left", "right"):
                raise ValueError(f"actions[{index}] stick='{stick}' 無效。")
            x_val = float(data.get("x", 0.0))
            y_val = float(data.get("y", 0.0))
            if not (-1.0 <= x_val <= 1.0 and -1.0 <= y_val <= 1.0):
                raise ValueError(f"actions[{index}] x/y 必須在 -1.0 ~ 1.0 之間。")

        if action_type == "trigger":
            stick = data.get("stick", "left")
            if stick not in ("left", "right"):
                raise ValueError(f"actions[{index}] trigger stick='{stick}' 無效。")
            trig_val = int(data.get("value", 0))
            if not (0 <= trig_val <= 255):
                raise ValueError(f"actions[{index}] trigger value={trig_val} 超出 0~255。")

        ctrl_ov = data.get("controller")
        if ctrl_ov is not None:
            ctrl_ov = int(ctrl_ov)

        act_target = data.get("target")
        if act_target is not None:
            act_target = str(act_target).strip().lower()
            if act_target not in VALID_TARGETS:
                raise ValueError(f"actions[{index}] target='{act_target}' 無效。")

        start_ms = data.get("start_ms")
        if start_ms is not None:
            start_ms = max(0, int(start_ms))

        return MacroAction(
            type=action_type,
            button=data.get("button"),
            stick=str(data.get("stick", "left")),
            x=float(data.get("x", 0.0)),
            y=float(data.get("y", 0.0)),
            value=int(data.get("value", 0)),
            duration_ms=max(0, int(data.get("duration_ms", 0))),
            controller=ctrl_ov,
            target=act_target,
            start_ms=start_ms,
        )

    # ── 執行控制 ──────────────────────────────────────────────────────

    def start(
        self,
        controller_override: int | None = None,
        *,
        target_override: str | None = None,
    ) -> None:
        if self._script is None:
            raise RuntimeError("尚未載入任何腳本，請先呼叫 load_script()。")
        if self._is_running:
            raise RuntimeError("巨集已在執行中，請先停止再重新啟動。")

        self._stop_event.clear()
        self._pause_event.set()
        self._combat_trigger_event.clear()
        self._is_paused = False
        self._is_armed_waiting = False
        self._current_action_index = 0
        self._controller_override = controller_override
        self._target_override = target_override
        self._active_controllers.clear()
        with self._output_lock:
            self._held_buttons.clear()
            self._active_sticks.clear()
            self._active_triggers.clear()
        self._is_running = True

        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name="MacroEngine-Worker",
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()
        self._combat_trigger_event.set()
        self._is_running = False
        self._is_paused = False
        self._is_armed_waiting = False

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

        self._release_all_outputs()

    def pause(self) -> None:
        if self._is_running and not self._is_paused:
            self._pause_event.clear()
            self._is_paused = True

    def resume(self) -> None:
        if self._is_running and self._is_paused:
            self._is_paused = False
            self._pause_event.set()

    def notify_active_input(self, button_name: str, *, pressed: bool = True) -> None:
        """
        由主視窗在偵測到實體手把主控按下或放開技能鍵（如 RT/LT/X/Y）時呼叫。
        - press 模式：於按下邊緣喚醒。
        - hold  模式：按住期間即時追蹤，冷卻結束時若仍按住會立刻續放，放開即停手待命。
        """
        with self._input_lock:
            if pressed:
                self._held_active_buttons.add(button_name)
            else:
                self._held_active_buttons.discard(button_name)

        if not pressed:
            return
        script = self._script
        if (
            not self._is_running
            or self._is_paused
            or not self._is_armed_waiting
            or script is None
            or script.trigger_mode != "on_active_input"
        ):
            return
        if button_name in script.trigger_buttons:
            self._combat_trigger_event.set()

    # ── 目標與時間軸編譯 ──────────────────────────────────────────────

    def _resolve_action_controllers(
        self, action: MacroAction, script: MacroScript
    ) -> list[int]:
        active = int(self._get_active_player())
        count = max(1, int(self._manager.count))
        if action.target is not None:
            return resolve_target_controllers(
                action.target, active_player=active, controller_count=count
            )
        if action.controller is not None:
            return [max(0, min(count - 1, int(action.controller)))]
        if self._target_override is not None:
            return resolve_target_controllers(
                self._target_override, active_player=active, controller_count=count
            )
        if self._controller_override is not None:
            return [max(0, min(count - 1, int(self._controller_override)))]
        return resolve_target_controllers(
            script.target, active_player=active, controller_count=count
        )

    def _compile_cycle_events(
        self, script: MacroScript
    ) -> tuple[list[_TimelineEvent], set[int], int]:
        """將整份腳本編譯為依 time_ms 排序的雙軌並行事件流。"""
        spans = compute_action_spans(script.actions)
        events: list[_TimelineEvent] = []
        touched_ctrls: set[int] = set()
        order = 0
        end_ms = 0

        for idx, (act, (s_ms, e_ms)) in enumerate(zip(script.actions, spans)):
            end_ms = max(end_ms, e_ms)
            if act.type == "wait":
                events.append(_TimelineEvent(s_ms, order, "noop", idx, ()))
                order += 1
                continue

            ctrls = tuple(self._resolve_action_controllers(act, script))
            touched_ctrls.update(ctrls)
            t = act.type

            if t == "button_press":
                events.append(_TimelineEvent(s_ms, order, "btn_down", idx, ctrls, button=act.button))
                order += 1
                events.append(_TimelineEvent(e_ms, order, "btn_up", idx, ctrls, button=act.button))
                order += 1
            elif t == "button_hold":
                events.append(_TimelineEvent(s_ms, order, "btn_down", idx, ctrls, button=act.button))
                order += 1
            elif t == "button_release":
                events.append(_TimelineEvent(s_ms, order, "btn_up", idx, ctrls, button=act.button))
                order += 1
            elif t == "joystick":
                events.append(
                    _TimelineEvent(s_ms, order, "stick_set", idx, ctrls, stick=act.stick, x=act.x, y=act.y)
                )
                order += 1
                events.append(_TimelineEvent(e_ms, order, "stick_zero", idx, ctrls, stick=act.stick))
                order += 1
            elif t == "trigger":
                events.append(
                    _TimelineEvent(s_ms, order, "trig_set", idx, ctrls, stick=act.stick, value=act.value)
                )
                order += 1
                events.append(_TimelineEvent(e_ms, order, "trig_zero", idx, ctrls, stick=act.stick))
                order += 1

        events.sort(key=lambda ev: (ev.time_ms, ev.order))
        return events, touched_ctrls, end_ms

    # ── 背景執行迴圈 ──────────────────────────────────────────────────

    def _run_loop(self) -> None:
        script = self._script
        if script is None:
            return
        mode = script.trigger_mode
        try:
            while not self._stop_event.is_set():
                if mode == "on_active_input":
                    self._combat_trigger_event.clear()
                    self._is_armed_waiting = True
                    already_held = False
                    if script.trigger_style == "hold":
                        with self._input_lock:
                            already_held = any(
                                b in self._held_active_buttons
                                for b in script.trigger_buttons
                            )
                    if already_held and self._pause_event.is_set():
                        self._combat_trigger_event.set()
                    else:
                        self._fire_armed(True)
                    while not self._stop_event.is_set():
                        if not self._pause_event.is_set():
                            self._pause_event.wait()
                            if script.trigger_style == "hold":
                                with self._input_lock:
                                    if any(
                                        b in self._held_active_buttons
                                        for b in script.trigger_buttons
                                    ):
                                        self._combat_trigger_event.set()
                            continue
                        if self._combat_trigger_event.wait(timeout=0.05):
                            break
                    self._is_armed_waiting = False
                    self._fire_armed(False)
                    if self._stop_event.is_set():
                        break

                cycle_started = time.monotonic()
                events, touched_ctrls, end_ms = self._compile_cycle_events(script)
                self._active_controllers.update(touched_ctrls)

                self._fire_countdown(0.0)
                if touched_ctrls:
                    self._fire_cycle_start(set(touched_ctrls))
                try:
                    self._execute_timeline(events, end_ms, len(script.actions))
                finally:
                    self._release_all_outputs()
                    if touched_ctrls:
                        self._fire_cycle_end(set(touched_ctrls))

                if self._stop_event.is_set():
                    break
                if mode == "once":
                    break
                if mode in ("toggle_loop", "hold"):
                    # 避免 0ms 空腳本忙等
                    if end_ms <= 0:
                        self._interruptible_sleep(0.02)
                    continue
                if mode == "interval":
                    # 等到下一次週期起點（扣除本輪執行時間，期間跟隨已自動恢復！）
                    elapsed = time.monotonic() - cycle_started
                    wait_sec = max(0.05, float(script.interval_sec) - elapsed)
                    self._countdown_sleep(wait_sec)
                elif mode == "on_active_input":
                    # 施放後進入冷卻倒數，冷卻結束後回到「待命等待主控再次開打」
                    elapsed = time.monotonic() - cycle_started
                    wait_sec = max(0.0, float(script.interval_sec) - elapsed)
                    if wait_sec > 0.05:
                        self._countdown_sleep(wait_sec)
        except Exception as exc:
            self._fire_error(str(exc))
        finally:
            self._is_running = False
            self._is_paused = False
            self._is_armed_waiting = False
            self._release_all_outputs()
            if not self._stop_event.is_set():
                self._fire_finished()

    def _execute_timeline(
        self, events: list[_TimelineEvent], end_ms: int, total_actions: int
    ) -> None:
        t_start = time.monotonic()
        paused_offset = 0.0
        for ev in events:
            if self._stop_event.is_set():
                return
            target_t = t_start + paused_offset + (ev.time_ms / 1000.0)
            paused_offset += self._wait_until(target_t)
            if self._stop_event.is_set():
                return
            self._current_action_index = ev.action_index
            self._fire_progress(ev.action_index, max(1, total_actions))
            self._apply_event(ev)

        if end_ms > 0 and not self._stop_event.is_set():
            final_t = t_start + paused_offset + (end_ms / 1000.0)
            self._wait_until(final_t)

    def _apply_event(self, ev: _TimelineEvent) -> None:
        if ev.kind == "noop":
            return
        if ev.kind == "btn_down" and ev.button:
            trig = TRIGGER_BUTTON_NAMES.get(ev.button)
            for ctrl in ev.controllers:
                if trig:
                    with self._output_lock:
                        self._active_triggers.add((ctrl, trig))
                    self._manager.set_trigger(ctrl, trig, 255)
                else:
                    btn_c = BUTTON_NAME_TO_CONST[ev.button]
                    with self._output_lock:
                        self._held_buttons.add((ctrl, btn_c))
                    self._manager.press_button(ctrl, btn_c)
        elif ev.kind == "btn_up" and ev.button:
            trig = TRIGGER_BUTTON_NAMES.get(ev.button)
            for ctrl in ev.controllers:
                if trig:
                    self._manager.set_trigger(ctrl, trig, 0)
                    with self._output_lock:
                        self._active_triggers.discard((ctrl, trig))
                else:
                    btn_c = BUTTON_NAME_TO_CONST[ev.button]
                    self._manager.release_button(ctrl, btn_c)
                    with self._output_lock:
                        self._held_buttons.discard((ctrl, btn_c))
        elif ev.kind == "stick_set":
            for ctrl in ev.controllers:
                with self._output_lock:
                    self._active_sticks.add((ctrl, ev.stick))
                self._manager.joystick_move(ctrl, ev.x, ev.y, ev.stick)
        elif ev.kind == "stick_zero":
            for ctrl in ev.controllers:
                self._manager.joystick_move(ctrl, 0.0, 0.0, ev.stick)
                with self._output_lock:
                    self._active_sticks.discard((ctrl, ev.stick))
        elif ev.kind == "trig_set":
            for ctrl in ev.controllers:
                with self._output_lock:
                    self._active_triggers.add((ctrl, ev.stick))
                self._manager.set_trigger(ctrl, ev.stick, ev.value)
        elif ev.kind == "trig_zero":
            for ctrl in ev.controllers:
                self._manager.set_trigger(ctrl, ev.stick, 0)
                with self._output_lock:
                    self._active_triggers.discard((ctrl, ev.stick))

    # ── 向後相容單動作執行（供單元測試直接呼叫）──────────────────────

    def _execute_action(self, action: MacroAction, ctrl: int) -> None:
        script = MacroScript(actions=[action], controller=ctrl, target=target_from_controller_index(ctrl))
        events, _, end_ms = self._compile_cycle_events(script)
        self._execute_timeline(events, end_ms, 1)

    def _release_all_outputs(self) -> None:
        with self._output_lock:
            held_btns = list(self._held_buttons)
            active_sticks = list(self._active_sticks)
            active_triggers = list(self._active_triggers)
            self._held_buttons.clear()
            self._active_sticks.clear()
            self._active_triggers.clear()

        for ctrl, btn_c in held_btns:
            try:
                self._manager.release_button(ctrl, btn_c)
            except Exception:
                pass
        for ctrl, stick in active_sticks:
            try:
                self._manager.joystick_move(ctrl, 0.0, 0.0, stick)
            except Exception:
                pass
        for ctrl, side in active_triggers:
            try:
                self._manager.set_trigger(ctrl, side, 0)
            except Exception:
                pass
        self._active_controllers.clear()

    def _wait_until(self, deadline: float) -> float:
        """等待至 deadline（回傳期間因暫停額外消耗的秒數）；stop() 時 0ms 喚醒。"""
        paused_total = 0.0
        while not self._stop_event.is_set():
            if not self._pause_event.is_set():
                p0 = time.monotonic()
                self._pause_event.wait()
                dt_p = time.monotonic() - p0
                paused_total += dt_p
                deadline += dt_p
                if self._stop_event.is_set():
                    break
                continue
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            self._stop_event.wait(timeout=min(rem, 0.02))
        return paused_total

    def _interruptible_sleep(self, seconds: float) -> None:
        self._wait_until(time.monotonic() + max(0.0, seconds))

    def _countdown_sleep(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, seconds)
        last_emit = 0.0
        while not self._stop_event.is_set():
            if not self._pause_event.is_set():
                p0 = time.monotonic()
                self._pause_event.wait()
                deadline += time.monotonic() - p0
                continue
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            now = time.monotonic()
            if now - last_emit >= 0.2:
                self._fire_countdown(round(rem, 1))
                last_emit = now
            self._stop_event.wait(timeout=min(rem, 0.05))

    # ── 回呼輔助 ──────────────────────────────────────────────────────

    def _fire_progress(self, current: int, total: int) -> None:
        if self.on_progress:
            try:
                self.on_progress(current, total)
            except Exception:
                pass

    def _fire_finished(self) -> None:
        if self.on_finished:
            try:
                self.on_finished()
            except Exception:
                pass

    def _fire_error(self, message: str) -> None:
        if self.on_error:
            try:
                self.on_error(message)
            except Exception:
                pass

    def _fire_countdown(self, remaining_sec: float) -> None:
        if self.on_countdown:
            try:
                self.on_countdown(remaining_sec)
            except Exception:
                pass

    def _fire_armed(self, armed: bool) -> None:
        if self.on_armed:
            try:
                self.on_armed(armed)
            except Exception:
                pass

    def _fire_cycle_start(self, ctrls: set[int]) -> None:
        if self.on_cycle_start:
            try:
                self.on_cycle_start(ctrls)
            except Exception:
                pass

    def _fire_cycle_end(self, ctrls: set[int]) -> None:
        if self.on_cycle_end:
            try:
                self.on_cycle_end(ctrls)
            except Exception:
                pass
