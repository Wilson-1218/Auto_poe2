"""
巨集引擎 (MacroEngine) - Phase 5：自動化與巨集擴展

架構：
  MacroEngine
  ├── load_script(path)       從 JSON 讀取並驗證腳本
  ├── start()                 在背景執行緒開始執行
  ├── stop()                  停止執行並重置手把狀態
  └── pause() / resume()      暫停 / 繼續執行

支援的 action 類型：
  button_press    按下並在 duration_ms 後放開
  button_hold     按下（不放開，等後續 button_release）
  button_release  放開指定按鈕
  joystick        設定搖桿位置，持續 duration_ms 後歸零
  trigger         設定板機值，持續 duration_ms 後歸零
  wait            純延遲

執行緒安全：
  - _stop_event：threading.Event，stop() 時設定，執行緒偵測後退出
  - _pause_event：threading.Event，pause() 時清除，resume() 時設定
  - _interruptible_sleep()：每 50ms 輪詢停止旗標，確保迅速響應
  - 所有手把操作透過 GamepadManager（vgamepad 底層已是執行緒安全）
  - on_progress / on_finished / on_error 回呼由 GUI 透過 widget.after() 排程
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


# ──────────────────────────────────────────────────────────────────────────────
# 資料結構
# ──────────────────────────────────────────────────────────────────────────────


@dataclass
class MacroAction:
    """單一巨集動作的資料結構。"""

    type: str
    button: str | None = None
    stick: str = "left"
    x: float = 0.0
    y: float = 0.0
    value: int = 0
    duration_ms: int = 0
    controller: int | None = None


@dataclass
class MacroScript:
    """完整的巨集腳本資料（對應一個 JSON 檔）。"""

    name: str = "未命名腳本"
    controller: int = 0
    loop: bool = False
    actions: list[MacroAction] = field(default_factory=list)


# ──────────────────────────────────────────────────────────────────────────────
# MacroEngine
# ──────────────────────────────────────────────────────────────────────────────


class MacroEngine:
    """
    巨集引擎：讀取並執行 JSON 格式的巨集腳本。

    使用方式：
        engine = MacroEngine(manager)
        engine.load_script("macros/sample_macro.json")
        engine.on_progress = lambda cur, total: ...
        engine.on_finished = lambda: ...
        engine.on_error    = lambda msg: ...
        engine.start()
        # ...
        engine.stop()
    """

    _VALID_TYPES = frozenset({
        "button_press", "button_hold", "button_release",
        "joystick", "trigger", "wait",
    })

    def __init__(self, manager: GamepadManager) -> None:
        self._manager = manager
        self._script: MacroScript | None = None
        self._script_path: str = ""
        self._thread: threading.Thread | None = None

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()

        self._is_running: bool = False
        self._is_paused: bool = False
        self._current_action_index: int = 0
        self._controller_override: int | None = None
        self._active_controllers: set[int] = set()

        self.on_progress: Callable[[int, int], None] | None = None
        self.on_finished: Callable[[], None] | None = None
        self.on_error: Callable[[str], None] | None = None

    # ── 屬性 ──────────────────────────────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self._is_running

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def script(self) -> MacroScript | None:
        return self._script

    @property
    def script_path(self) -> str:
        return self._script_path

    @property
    def current_action_index(self) -> int:
        return self._current_action_index

    # ── 腳本載入 ──────────────────────────────────────────────────────────────

    def load_script(self, path: str) -> MacroScript:
        """
        從 JSON 檔案載入並驗證巨集腳本。

        Raises:
            FileNotFoundError: 檔案不存在。
            json.JSONDecodeError: JSON 格式錯誤。
            ValueError: 腳本結構驗證失敗（欄位缺漏、按鍵無效等）。
        """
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
                f"'controller' 值 {controller_int} 超出範圍，"
                f"有效範圍：0 ~ {self._manager.count - 1}"
            )

        return MacroScript(
            name=str(data.get("name", "未命名腳本")),
            controller=controller_int,
            loop=bool(data.get("loop", False)),
            actions=actions,
        )

    def _parse_action(self, data: Any, index: int) -> MacroAction:
        if not isinstance(data, dict):
            raise ValueError(f"actions[{index}] 必須是物件（{{}}）。")

        action_type = data.get("type", "")
        if not action_type:
            raise ValueError(f"actions[{index}] 缺少 'type' 欄位。")
        if action_type not in self._VALID_TYPES:
            raise ValueError(
                f"actions[{index}] type='{action_type}' 無效。\n"
                f"有效值：{', '.join(sorted(self._VALID_TYPES))}"
            )

        if action_type in ("button_press", "button_hold", "button_release"):
            btn = data.get("button")
            if not btn:
                raise ValueError(
                    f"actions[{index}] type='{action_type}' 缺少 'button' 欄位。"
                )
            if btn not in MACRO_VALID_BUTTONS:
                raise ValueError(
                    f"actions[{index}] button='{btn}' 無效。\n"
                    f"有效按鍵：{', '.join(sorted(MACRO_VALID_BUTTONS))}"
                )

        if action_type == "joystick":
            stick = data.get("stick", "left")
            if stick not in ("left", "right"):
                raise ValueError(
                    f"actions[{index}] stick='{stick}' 無效，應為 'left' 或 'right'。"
                )
            x_val = float(data.get("x", 0.0))
            y_val = float(data.get("y", 0.0))
            if not (-1.0 <= x_val <= 1.0 and -1.0 <= y_val <= 1.0):
                raise ValueError(
                    f"actions[{index}] x/y 必須在 -1.0 ~ 1.0 之間，"
                    f"收到 x={x_val}, y={y_val}"
                )

        if action_type == "trigger":
            stick = data.get("stick", "left")
            if stick not in ("left", "right"):
                raise ValueError(
                    f"actions[{index}] trigger stick='{stick}' 無效，應為 'left' 或 'right'。"
                )
            trig_val = int(data.get("value", 0))
            if not (0 <= trig_val <= 255):
                raise ValueError(
                    f"actions[{index}] trigger value={trig_val} 超出範圍（0 ~ 255）。"
                )

        ctrl_override = data.get("controller")
        if ctrl_override is not None:
            ctrl_override = int(ctrl_override)

        return MacroAction(
            type=action_type,
            button=data.get("button"),
            stick=str(data.get("stick", "left")),
            x=float(data.get("x", 0.0)),
            y=float(data.get("y", 0.0)),
            value=int(data.get("value", 0)),
            duration_ms=int(data.get("duration_ms", 0)),
            controller=ctrl_override,
        )

    # ── 執行控制 ──────────────────────────────────────────────────────────────

    def start(self, controller_override: int | None = None) -> None:
        """
        在背景執行緒中開始執行已載入的腳本。

        Args:
            controller_override: 覆蓋腳本預設的控制器索引（0-based）。
                None 表示沿用腳本自身的 controller 設定。

        Raises:
            RuntimeError: 若腳本未載入或已在執行中。
        """
        if self._script is None:
            raise RuntimeError("尚未載入任何腳本，請先呼叫 load_script()。")
        if self._is_running:
            raise RuntimeError("巨集已在執行中，請先停止再重新啟動。")

        self._stop_event.clear()
        self._pause_event.set()
        self._is_paused = False
        self._current_action_index = 0
        self._controller_override = controller_override
        self._active_controllers.clear()
        self._is_running = True

        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name="MacroEngine-Worker",
        )
        self._thread.start()

    def stop(self) -> None:
        """停止執行，重置對應控制器的手把狀態。最多等待 2 秒讓執行緒退出。"""
        self._stop_event.set()
        self._pause_event.set()
        self._is_running = False
        self._is_paused = False

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

        self._release_all_outputs()

    def _resolve_controller(self, action: MacroAction, script: MacroScript) -> int:
        if action.controller is not None:
            return action.controller
        if self._controller_override is not None:
            return self._controller_override
        return script.controller

    def _release_all_outputs(self) -> None:
        """停止或結束時釋放巨集可能佔用的虛擬手把輸入。"""
        controllers: set[int] = set(self._active_controllers)
        if self._script is not None:
            controllers.add(self._script.controller)
        if self._controller_override is not None:
            controllers.add(self._controller_override)
        for ctrl in controllers:
            try:
                self._manager.reset_all(ctrl)
            except Exception:
                pass
        self._active_controllers.clear()

    def pause(self) -> None:
        """暫停執行（呼叫 resume() 繼續）。"""
        if self._is_running and not self._is_paused:
            self._pause_event.clear()
            self._is_paused = True

    def resume(self) -> None:
        """從暫停狀態繼續執行。"""
        if self._is_running and self._is_paused:
            self._is_paused = False
            self._pause_event.set()

    # ── 背景執行緒 ────────────────────────────────────────────────────────────

    def _run_loop(self) -> None:
        """背景執行緒主循環：依序執行所有動作，支援 loop 模式。"""
        script = self._script
        if script is None:
            return

        try:
            while not self._stop_event.is_set():
                for idx, action in enumerate(script.actions):
                    if self._stop_event.is_set():
                        break

                    # 暫停中：等到 resume() 或 stop()
                    self._pause_event.wait()
                    if self._stop_event.is_set():
                        break

                    self._current_action_index = idx
                    self._fire_progress(idx, len(script.actions))

                    ctrl = self._resolve_controller(action, script)
                    self._active_controllers.add(ctrl)
                    self._execute_action(action, ctrl)

                if not script.loop or self._stop_event.is_set():
                    break

        except Exception as exc:
            self._fire_error(str(exc))

        finally:
            self._is_running = False
            self._is_paused = False
            self._release_all_outputs()
            if not self._stop_event.is_set():
                self._fire_finished()

    def _trigger_side_for_button(self, button: str) -> str | None:
        return TRIGGER_BUTTON_NAMES.get(button)

    def _execute_action(self, action: MacroAction, ctrl: int) -> None:
        """執行單一動作。"""
        t = action.type

        if t == "button_press":
            trig_side = self._trigger_side_for_button(action.button)
            if trig_side:
                self._manager.set_trigger(ctrl, trig_side, 255)
                self._interruptible_sleep(action.duration_ms / 1000.0)
                if not self._stop_event.is_set():
                    self._manager.set_trigger(ctrl, trig_side, 0)
            else:
                btn_const = BUTTON_NAME_TO_CONST[action.button]
                self._manager.press_button(ctrl, btn_const)
                self._interruptible_sleep(action.duration_ms / 1000.0)
                if not self._stop_event.is_set():
                    self._manager.release_button(ctrl, btn_const)

        elif t == "button_hold":
            trig_side = self._trigger_side_for_button(action.button)
            if trig_side:
                self._manager.set_trigger(ctrl, trig_side, 255)
            else:
                btn_const = BUTTON_NAME_TO_CONST[action.button]
                self._manager.press_button(ctrl, btn_const)

        elif t == "button_release":
            trig_side = self._trigger_side_for_button(action.button)
            if trig_side:
                self._manager.set_trigger(ctrl, trig_side, 0)
            else:
                btn_const = BUTTON_NAME_TO_CONST[action.button]
                self._manager.release_button(ctrl, btn_const)

        elif t == "joystick":
            self._manager.joystick_move(ctrl, action.x, action.y, action.stick)
            self._interruptible_sleep(action.duration_ms / 1000.0)
            if not self._stop_event.is_set():
                self._manager.joystick_move(ctrl, 0.0, 0.0, action.stick)

        elif t == "trigger":
            self._manager.set_trigger(ctrl, action.stick, action.value)
            self._interruptible_sleep(action.duration_ms / 1000.0)
            if not self._stop_event.is_set():
                self._manager.set_trigger(ctrl, action.stick, 0)

        elif t == "wait":
            self._interruptible_sleep(action.duration_ms / 1000.0)

    def _interruptible_sleep(self, seconds: float) -> None:
        """
        可中斷的 sleep：每 50ms 輪詢停止與暫停旗標，
        確保 stop() 呼叫後執行緒可迅速退出，
        且暫停期間不消耗剩餘時間配額。
        """
        deadline = time.monotonic() + seconds
        while not self._stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            # 暫停中：等到 resume() / stop()，但不消耗 deadline
            if not self._pause_event.is_set():
                self._pause_event.wait()
                if self._stop_event.is_set():
                    break
                # resume 後重新計算 deadline（暫停時間不計入）
                deadline = time.monotonic() + remaining
                continue
            time.sleep(min(remaining, 0.05))

    # ── 回呼輔助 ──────────────────────────────────────────────────────────────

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
