"""
SDL / pygame 實體手把監聽器

使用 pygame._sdl2.controller（SDL GameController DB）讀取 HID 手把，
避免 raw joystick 索引因裝置而異（例如 IINE Avant T1 在系統中為 STK-7024X）。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable

from core.physical_gamepad import AnalogState, PhysicalEvent
from core.trigger_passthrough import (
    ANALOG_TRIGGER_DELTA,
    normalize_sdl_trigger_axis,
    normalize_sdl_trigger_button,
    should_trigger_heartbeat,
)

logger = logging.getLogger(__name__)

_POLL_INTERVAL = 0.008
_STICK_SCALE = 32767
_STICK_DEADZONE = 0.08

_VIRTUAL_NAME_MARKERS: tuple[str, ...] = (
    "xbox 360",
    "microsoft x-box 360 pad",
    "vigem",
    "virtual gamepad",
)

# SDL 語意按鍵（位置制，需 SDL_GAMECONTROLLER_USE_BUTTON_LABELS=0）→ 專案事件碼
_CTRL_BUTTON_TO_CODE: dict[int, str] = {}

_pygame = None
_ctl = None
_pygame_init_lock = threading.Lock()


def _ensure_pygame():
    global _pygame, _ctl, _CTRL_BUTTON_TO_CODE
    if _pygame is not None:
        return _pygame
    with _pygame_init_lock:
        if _pygame is not None:
            return _pygame
        os.environ.setdefault("SDL_JOYSTICK_HIDAPI", "1")
        os.environ.setdefault("SDL_GAMECONTROLLER_USE_BUTTON_LABELS", "0")
        try:
            import pygame
            from pygame._sdl2 import controller as controller_mod
        except ImportError:
            return None
        if not pygame.get_init():
            pygame.init()
        if not controller_mod.get_init():
            controller_mod.init()
        _CTRL_BUTTON_TO_CODE = {
            pygame.CONTROLLER_BUTTON_A: "BTN_SOUTH",
            pygame.CONTROLLER_BUTTON_B: "BTN_EAST",
            pygame.CONTROLLER_BUTTON_X: "BTN_WEST",
            pygame.CONTROLLER_BUTTON_Y: "BTN_NORTH",
            pygame.CONTROLLER_BUTTON_LEFTSHOULDER: "BTN_TL",
            pygame.CONTROLLER_BUTTON_RIGHTSHOULDER: "BTN_TR",
            pygame.CONTROLLER_BUTTON_BACK: "BTN_SELECT",
            pygame.CONTROLLER_BUTTON_START: "BTN_START",
            pygame.CONTROLLER_BUTTON_LEFTSTICK: "BTN_THUMBL",
            pygame.CONTROLLER_BUTTON_RIGHTSTICK: "BTN_THUMBR",
            pygame.CONTROLLER_BUTTON_DPAD_UP: "DPAD_UP",
            pygame.CONTROLLER_BUTTON_DPAD_DOWN: "DPAD_DOWN",
            pygame.CONTROLLER_BUTTON_DPAD_LEFT: "DPAD_LEFT",
            pygame.CONTROLLER_BUTTON_DPAD_RIGHT: "DPAD_RIGHT",
        }
        _pygame = pygame
        _ctl = controller_mod
        return _pygame


def sdl_available() -> bool:
    return _ensure_pygame() is not None


def is_likely_virtual_name(name: str) -> bool:
    lower = (name or "").lower()
    return any(marker in lower for marker in _VIRTUAL_NAME_MARKERS)


def _get_ctl():
    _ensure_pygame()
    return _ctl


def scan_hid_gamepads() -> list[dict]:
    """掃描 SDL GameController 可見的實體手把。"""
    pygame = _ensure_pygame()
    ctl = _get_ctl()
    if pygame is None or ctl is None:
        return []
    results: list[dict] = []
    for i in range(ctl.get_count()):
        if not ctl.is_controller(i):
            continue
        c = None
        try:
            c = ctl.Controller(i)
            name = c.name or ""
            joy = c.as_joystick()
            joy_name = name
            try:
                joy.init()
                joy_name = joy.get_name() or name
            except Exception:
                pass
            display = joy_name if joy_name else name
            results.append(
                {
                    "index": i,
                    "name": display,
                    "sdl_name": name,
                    "guid": joy.get_guid() if hasattr(joy, "get_guid") else "",
                    "is_virtual": is_likely_virtual_name(name)
                    or is_likely_virtual_name(display),
                    "layout": "gamecontroller",
                }
            )
        except Exception:
            continue
        finally:
            if c is not None:
                try:
                    c.quit()
                except Exception:
                    pass
    return results


def pick_physical_joystick_index(
    prefer_substrings: tuple[str, ...] = (
        "IINE",
        "STK-7024",
        "Switch",
        "Nintendo",
    ),
) -> int | None:
    """選取第一個非虛擬 GameController 索引。"""
    devices = [d for d in scan_hid_gamepads() if not d["is_virtual"]]
    if not devices:
        return None
    lower_prefs = tuple(s.lower() for s in prefer_substrings)
    for pref in lower_prefs:
        for d in devices:
            blob = f"{d['name']} {d.get('sdl_name', '')}".lower()
            if pref in blob:
                return d["index"]
    return devices[0]["index"]


def sdl_button_map_for_device(name: str) -> dict[int, str]:
    """向後相容：改由 GameController 語意讀取，不再依賴手寫索引表。"""
    return {}


def is_nintendo_layout_name(name: str) -> bool:
    return False


@dataclass(frozen=True)
class _StickCalibration:
    """原始軸 -1..1 乘數，對齊 XInput（+X 右、+Y 上）。"""

    lx: float = 1.0
    ly: float = -1.0
    rx: float = 1.0
    ry: float = -1.0


# IINE Avant T1 / STK-7024X：左右搖桿使用相同軸向校正
_STK7024X_STICKS = _StickCalibration(lx=1.0, ly=-1.0, rx=1.0, ry=-1.0)
_DEFAULT_STICKS = _StickCalibration()


def _stick_calibration_for(device_name: str, sdl_name: str) -> _StickCalibration:
    blob = f"{device_name} {sdl_name}".lower()
    if "stk-7024" in blob or "iine" in blob:
        return _STK7024X_STICKS
    return _DEFAULT_STICKS


def _raw_mapped_axis(mapping: dict[str, str], joy, key: str) -> float:
    src = mapping.get(key, "")
    if src.startswith("a") and src[1:].isdigit():
        return float(joy.get_axis(int(src[1:])))
    return 0.0


def _apply_stick_deadzone(value: float) -> float:
    if abs(value) < _STICK_DEADZONE:
        return 0.0
    sign = 1.0 if value >= 0 else -1.0
    return sign * (abs(value) - _STICK_DEADZONE) / (1.0 - _STICK_DEADZONE)


def _stick_to_int(value: float) -> int:
    clamped = max(-1.0, min(1.0, value))
    return int(clamped * _STICK_SCALE)


def _read_stick_axes(
    mapping: dict[str, str],
    joy,
    *,
    device_name: str,
    sdl_name: str,
) -> tuple[int, int, int, int]:
    """依 SDL 映射讀原始軸，轉為 AnalogState 整數（+Y 上）。"""
    cal = _stick_calibration_for(device_name, sdl_name)
    lx = _apply_stick_deadzone(_raw_mapped_axis(mapping, joy, "leftx"))
    ly = _apply_stick_deadzone(_raw_mapped_axis(mapping, joy, "lefty"))
    rx = _apply_stick_deadzone(_raw_mapped_axis(mapping, joy, "rightx"))
    ry = _apply_stick_deadzone(_raw_mapped_axis(mapping, joy, "righty"))
    return (
        _stick_to_int(lx * cal.lx),
        _stick_to_int(ly * cal.ly),
        _stick_to_int(rx * cal.rx),
        _stick_to_int(ry * cal.ry),
    )


# SDL GameController mapping 的 paddle1/paddle2 → 專案事件碼
_PADDLE_MAPPING_KEYS: tuple[tuple[str, str], ...] = (
    ("paddle1", "BTN_PADDLE_L"),
    ("paddle2", "BTN_PADDLE_R"),
)


def _parse_binding(src: str) -> tuple[str, int] | None:
    if not src:
        return None
    if src.startswith("b") and src[1:].isdigit():
        return ("button", int(src[1:]))
    if src.startswith("a") and src[1:].isdigit():
        return ("axis", int(src[1:]))
    if src.startswith("h") and "." in src:
        part = src[1:].split(".", 1)
        if len(part) == 2 and part[0].isdigit() and part[1].isdigit():
            return ("hat", int(part[0]), int(part[1]))
    return None


def _hat_dir_to_code(hat_idx: int, direction: int) -> str | None:
    if hat_idx != 0:
        return None
    return {
        1: "DPAD_UP",
        2: "DPAD_RIGHT",
        4: "DPAD_DOWN",
        8: "DPAD_LEFT",
    }.get(direction)


class SdlPhysicalGamepadListener:
    """以 SDL GameController API 輪詢 HID 手把。"""

    def __init__(
        self,
        on_button_event: Callable[[PhysicalEvent], None],
        on_analog_event: Callable[[AnalogState], None] | None = None,
        joystick_index: int = 0,
        button_map: dict[int, str] | None = None,
        device_name: str = "",
    ) -> None:
        self._callback = on_button_event
        self._analog_callback = on_analog_event
        self._controller_index = joystick_index
        self._device_name = device_name
        self._thread: threading.Thread | None = None
        self._running = False
        self._controller = None
        self._joy = None
        self._mapping: dict[str, str] = {}
        self._device_lock = threading.Lock()
        self._logged_disconnect = False

    @property
    def device_name(self) -> str:
        return self._device_name

    @property
    def backend(self) -> str:
        return "SDL-GameController"

    @property
    def button_layout(self) -> str:
        return "gamecontroller"

    @property
    def available(self) -> bool:
        pygame = _ensure_pygame()
        ctl = _get_ctl()
        if pygame is None or ctl is None:
            return False
        try:
            if self._controller is not None and self._controller.attached():
                return True
            if self._controller_index >= ctl.get_count():
                return False
            if not ctl.is_controller(self._controller_index):
                return False
            c = ctl.Controller(self._controller_index)
            return c.attached()
        except Exception:
            return False

    def start(self) -> bool:
        pygame = _ensure_pygame()
        ctl = _get_ctl()
        if pygame is None or ctl is None:
            logger.info(
                "[SdlPhysicalGamepadListener] 需要 pygame 才能讀取 HID 手把。\n"
                "  請執行：pip install pygame"
            )
            return False

        if not self._open_device():
            logger.info(
                "[SdlPhysicalGamepadListener] 未找到可用的 GameController 手把。"
            )
            return False

        self._running = True
        idx = self._controller_index
        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name=f"SdlGC-{idx}-{self._device_name}",
        )
        self._thread.start()
        logger.info(
            f"[SdlPhysicalGamepadListener] 「{self._device_name}」"
            f"（SDL GameController #{idx} / {self._controller.name}）監聽已啟動。"
        )
        return True

    def stop(self) -> None:
        self._running = False
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        self._thread = None
        with self._device_lock:
            self._close_device_unlocked()
        logger.info("[SdlPhysicalGamepadListener] 監聽已停止。")

    def reconnect(self) -> bool:
        """手動重連：關閉並重新開啟裝置（不重啟輪詢執行緒）。"""
        with self._device_lock:
            self._close_device_unlocked()
            ok = self._open_device_unlocked()
        if ok:
            logger.info(
                f"[SdlPhysicalGamepadListener] 手把已重新連接："
                f"「{self._device_name}」（#{self._controller_index}）。"
            )
        return ok

    def _close_device_unlocked(self) -> None:
        if self._joy is not None:
            try:
                self._joy.quit()
            except Exception:
                pass
        self._controller = None
        self._joy = None
        self._mapping = {}

    def _open_device(self) -> bool:
        """掃描並開啟 GameController；失敗時清空 handle。"""
        with self._device_lock:
            return self._open_device_unlocked()

    def _open_device_unlocked(self) -> bool:
        pygame = _ensure_pygame()
        ctl = _get_ctl()
        if pygame is None or ctl is None:
            return False

        idx = self._controller_index
        if idx is None or idx >= ctl.get_count() or not ctl.is_controller(idx):
            picked = pick_physical_joystick_index()
            if picked is None:
                return False
            idx = picked
            self._controller_index = idx

        try:
            controller = ctl.Controller(idx)
            if not controller.attached():
                return False
            joy = controller.as_joystick()
            joy.init()
            mapping = controller.get_mapping()
            joy_name = joy.get_name()
            sdl_name = controller.name
        except Exception as e:
            logger.info(f"[SdlPhysicalGamepadListener] 無法開啟手把 #{idx}：{e}")
            self._close_device_unlocked()
            return False

        self._controller = controller
        self._joy = joy
        self._mapping = mapping
        self._device_name = joy_name or sdl_name or self._device_name
        self._logged_disconnect = False
        return True

    def _emit_button(self, code: str, val: int) -> None:
        try:
            self._callback(PhysicalEvent(code=code, value=val))
        except Exception as e:
            logger.warning(f"[SdlPhysicalGamepadListener] button callback 錯誤：{e}")

    def _trigger_from_mapping(self, side: str) -> int:
        pygame = _ensure_pygame()
        if pygame is None or self._controller is None or self._joy is None:
            return 0
        key = "lefttrigger" if side == "left" else "righttrigger"
        src = self._mapping.get(key, "")
        parsed = _parse_binding(src)
        if parsed is None:
            axis_id = (
                pygame.CONTROLLER_AXIS_TRIGGERLEFT
                if side == "left"
                else pygame.CONTROLLER_AXIS_TRIGGERRIGHT
            )
            try:
                val = self._controller.get_axis(axis_id)
                return normalize_sdl_trigger_axis(float(val))
            except Exception:
                return 0
        kind = parsed[0]
        if kind == "button":
            return normalize_sdl_trigger_button(
                bool(self._joy.get_button(parsed[1]))
            )
        if kind == "axis":
            val = self._joy.get_axis(parsed[1])
            return normalize_sdl_trigger_axis(float(val))
        return 0

    def _run(self) -> None:
        pygame = _ensure_pygame()
        assert pygame is not None

        prev_ctrl: dict[int, int] = {}
        prev_hat_bits: set[int] = set()
        prev_paddle: dict[str, int] = {}
        prev_axes: tuple[int, int, int, int, int, int] | None = None
        last_analog_at: float = 0.0

        def _reset_state_caches() -> None:
            nonlocal prev_ctrl, prev_hat_bits, prev_paddle, prev_axes, last_analog_at
            prev_ctrl = {}
            prev_hat_bits = set()
            prev_paddle = {}
            prev_axes = None
            last_analog_at = 0.0

        while self._running:
            controller = self._controller
            joy = self._joy
            if controller is None or joy is None or not controller.attached():
                if not self._logged_disconnect:
                    logger.info(
                        "[SdlPhysicalGamepadListener] 手把已斷線，等待重新連接…"
                    )
                    self._logged_disconnect = True
                with self._device_lock:
                    self._close_device_unlocked()
                time.sleep(0.5)
                if self._open_device():
                    logger.info(
                        f"[SdlPhysicalGamepadListener] 手把已重新連接："
                        f"「{self._device_name}」（#{self._controller_index}）。"
                    )
                    _reset_state_caches()
                continue

            try:
                pygame.event.pump()
                mapping = self._mapping
                sdl_name = controller.name if controller else ""

                for btn_id, code in _CTRL_BUTTON_TO_CODE.items():
                    val = 1 if controller.get_button(btn_id) else 0
                    if prev_ctrl.get(btn_id) != val:
                        prev_ctrl[btn_id] = val
                        self._emit_button(code, val)

                hat_src = mapping.get("dpup", "")
                if hat_src.startswith("h"):
                    hat_val = joy.get_hat(0) if joy.get_numhats() else (0, 0)
                    bits: set[int] = set()
                    if hat_val[1] == 1:
                        bits.add(1)
                    if hat_val[1] == -1:
                        bits.add(4)
                    if hat_val[0] == -1:
                        bits.add(8)
                    if hat_val[0] == 1:
                        bits.add(2)
                    for bit in prev_hat_bits - bits:
                        code = _hat_dir_to_code(0, bit)
                        if code:
                            self._emit_button(code, 0)
                    for bit in bits - prev_hat_bits:
                        code = _hat_dir_to_code(0, bit)
                        if code:
                            self._emit_button(code, 1)
                    prev_hat_bits = bits

                for map_key, code in _PADDLE_MAPPING_KEYS:
                    src = mapping.get(map_key, "")
                    parsed = _parse_binding(src)
                    if parsed is None or parsed[0] != "button":
                        continue
                    val = 1 if joy.get_button(parsed[1]) else 0
                    if prev_paddle.get(map_key) != val:
                        prev_paddle[map_key] = val
                        self._emit_button(code, val)

                if self._analog_callback is not None:
                    lx, ly, rx, ry = _read_stick_axes(
                        mapping,
                        joy,
                        device_name=self._device_name,
                        sdl_name=sdl_name,
                    )
                    lt = self._trigger_from_mapping("left")
                    rt = self._trigger_from_mapping("right")
                    snap = (lx, ly, rx, ry, lt, rt)
                    now = time.monotonic()
                    sticks_changed = prev_axes is not None and any(
                        abs(snap[i] - prev_axes[i]) > 512 for i in range(4)
                    )
                    triggers_changed = prev_axes is None or (
                        abs(lt - prev_axes[4]) >= ANALOG_TRIGGER_DELTA
                        or abs(rt - prev_axes[5]) >= ANALOG_TRIGGER_DELTA
                    )
                    heartbeat = should_trigger_heartbeat(
                        lt, rt, last_push_at=last_analog_at, now=now
                    )
                    if (
                        prev_axes is None
                        or sticks_changed
                        or triggers_changed
                        or heartbeat
                    ):
                        prev_axes = snap
                        last_analog_at = now
                        self._analog_callback(
                            AnalogState(
                                left_x=lx,
                                left_y=ly,
                                right_x=rx,
                                right_y=ry,
                                left_trigger=lt,
                                right_trigger=rt,
                            )
                        )
            except Exception as e:
                logger.warning(f"[SdlPhysicalGamepadListener] 輪詢錯誤：{e}")

            time.sleep(_POLL_INTERVAL)
