#!/usr/bin/env python3
"""
實體手把按鍵探測工具

即時顯示程式收到的 PhysicalEvent 代碼，用於確認背鍵（L4/R4）在手把韌體
重映射後對應哪一顆 pad:BTN_*，以便設定巨集熱鍵。

用法（專案根目錄）：
    python scripts/probe_physical_buttons.py

按 Ctrl+C 結束。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.constants import PHYSICAL_BUTTON_DISPLAY
from core.physical_gamepad import PhysicalEvent
from core.physical_gamepad_factory import (
    create_physical_gamepad_listener,
    probe_physical_devices,
)
from core.physical_gamepad_sdl import SdlPhysicalGamepadListener


def _print_probe_summary() -> None:
    probe = probe_physical_devices()
    print("=== 裝置掃描 ===")
    print(f"建議後端：{probe['recommended_backend'] or '無'}")
    print(f"說明：{probe['recommended_label']}")
    if probe["xinput_slots"]:
        print(f"XInput 槽位：{probe['xinput_slots']}")
    for d in probe["hid_physical"]:
        print(f"  HID：{d['name']} (index={d['index']})")
    print()
    print(
        "提示：XInput 模式（如 GameSir 有線/2.4G）下，背鍵不會出現 BTN_PADDLE_*，\n"
        "      需在手把上用 M+L4/R4 映射到 Back/Start 等，再觀察下方代碼。\n"
        "      SDL 模式且驅動有 paddle 映射時，可能顯示 BTN_PADDLE_L / BTN_PADDLE_R。\n"
    )


def _print_sdl_mapping(listener: object) -> None:
    if not isinstance(listener, SdlPhysicalGamepadListener):
        return
    mapping = getattr(listener, "_mapping", None)
    if not mapping:
        return
    paddles = {
        k: mapping[k]
        for k in ("paddle1", "paddle2", "paddle3", "paddle4")
        if mapping.get(k)
    }
    if paddles:
        print("SDL mapping 背鍵：", paddles)
    print()


def main() -> int:
    _print_probe_summary()

    def on_button(event: PhysicalEvent) -> None:
        label = PHYSICAL_BUTTON_DISPLAY.get(event.code, event.code)
        action = "按下" if event.value else "放開"
        ts = time.strftime("%H:%M:%S")
        print(f"[{ts}] {action:4s}  {event.code:16s}  ({label})")

    listener = create_physical_gamepad_listener(on_button)
    backend = getattr(listener, "backend", type(listener).__name__)
    device = getattr(listener, "device_name", "") or ""

    print("=== 監聽中 ===")
    print(f"後端：{backend}" + (f" · {device}" if device else ""))
    _print_sdl_mapping(listener)
    print("請按手把各鍵（含背鍵）… Ctrl+C 結束\n")

    if not listener.start():
        print("無法啟動手把監聽。請確認手把已連接且未被其他程式獨佔。")
        return 1

    try:
        while True:
            time.sleep(0.25)
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        listener.stop()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
