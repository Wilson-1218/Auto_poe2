"""
依系統上實際裝置類型建立實體手把監聽器。

優先順序：
  1. SDL 可見的「非虛擬」HID 手把（IINE Avant T1 等）
  2. XInput 槽位（Xbox / 已包裝為 XInput 的裝置）
"""

from __future__ import annotations

import logging
from typing import Callable, Union

from core.physical_gamepad import (
    AnalogState,
    PhysicalEvent,
    PhysicalGamepadListener,
    XINPUT_AVAILABLE,
)
from core.physical_gamepad_sdl import (
    SdlPhysicalGamepadListener,
    pick_physical_joystick_index,
    scan_hid_gamepads,
    sdl_available,
)

logger = logging.getLogger(__name__)

PhysicalListener = Union[PhysicalGamepadListener, SdlPhysicalGamepadListener]


def probe_physical_devices() -> dict:
    """
    診斷用：彙整 XInput 與 HID 手把掃描結果。

    Returns:
        {
          "xinput_slots": [0, 1, ...],
          "hid_gamepads": [{"index", "name", "is_virtual"}, ...],
          "hid_physical": [...],  # 非虛擬 HID
          "recommended_backend": "SDL" | "XInput" | None,
          "recommended_label": str,
        }
    """
    xinput_slots: list[int] = []
    if XINPUT_AVAILABLE:
        xinput_slots = PhysicalGamepadListener.scan_connected_controllers()

    hid_all = scan_hid_gamepads() if sdl_available() else []
    hid_physical = [d for d in hid_all if not d["is_virtual"]]

    backend = None
    label = "未偵測到可讀取的實體手把"
    if hid_physical:
        names = "、".join(d["name"] for d in hid_physical)
        backend = "SDL"
        label = f"HID：{names}"
    elif xinput_slots:
        backend = "XInput"
        slots_str = "、".join(f"槽位 {i}" for i in xinput_slots)
        label = f"XInput：{slots_str}"

    return {
        "xinput_slots": xinput_slots,
        "hid_gamepads": hid_all,
        "hid_physical": hid_physical,
        "recommended_backend": backend,
        "recommended_label": label,
    }


def create_physical_gamepad_listener(
    on_button_event: Callable[[PhysicalEvent], None],
    on_analog_event: Callable[[AnalogState], None] | None = None,
    *,
    xinput_slot: int = 0,
) -> PhysicalListener:
    """
    建立最適合目前硬體的實體手把監聽器。

    若存在 IINE 等 HID 手把，使用 SDL；否則退回 XInput。
    """
    hid_idx = pick_physical_joystick_index()
    if hid_idx is not None and sdl_available():
        devices = scan_hid_gamepads()
        name = next(
            (d["name"] for d in devices if d["index"] == hid_idx),
            "",
        )
        logger.info(
            f"[physical_gamepad_factory] 偵測到 HID 手把「{name}」，"
            "使用 SDL 後端（非 XInput）。"
        )
        return SdlPhysicalGamepadListener(
            on_button_event=on_button_event,
            on_analog_event=on_analog_event,
            joystick_index=hid_idx,
            device_name=name,
        )

    return PhysicalGamepadListener(
        on_button_event=on_button_event,
        on_analog_event=on_analog_event,
        gamepad_index=xinput_slot,
    )


def create_physical_gamepad_listener_for_current_devices(
    on_button_event: Callable[[PhysicalEvent], None],
    on_analog_event: Callable[[AnalogState], None] | None = None,
    *,
    xinput_slot: int = 0,
    physical_slots_pre_vgem: list[int] | None = None,
) -> PhysicalListener:
    """依目前 probe 結果建立 listener（刷新／重連時用）。"""
    probe = probe_physical_devices()
    if probe["recommended_backend"] == "SDL":
        return create_physical_gamepad_listener(
            on_button_event,
            on_analog_event,
        )

    slot = xinput_slot
    if physical_slots_pre_vgem:
        slot = physical_slots_pre_vgem[0]
    elif probe["xinput_slots"]:
        slot = probe["xinput_slots"][0]

    return create_physical_gamepad_listener(
        on_button_event,
        on_analog_event,
        xinput_slot=slot,
    )


def refresh_physical_listener(listener: PhysicalListener) -> bool:
    """執行中斷線後手動重連；回傳是否成功。"""
    reconnect_fn = getattr(listener, "reconnect", None)
    if callable(reconnect_fn):
        return bool(reconnect_fn())
    listener.stop()
    return bool(listener.start())
