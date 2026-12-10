"""
熱鍵管理器 (HotkeyManager) - core/hotkey_manager.py

封裝 keyboard 全域熱鍵以及實體手把按鍵（pad:CODE）：
  - 鍵盤：具名熱鍵的安全註冊 / 取消註冊，支援選填 on_release（供「按住連發」巨集用）
  - 手把：以正規化字串 pad:BTN_SOUTH 等註冊，支援按下（value==1）與放開（value==0）邊緣
  - 全部清除（供模擬停止時呼叫）
  - 執行緒安全（threading.Lock）
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

import keyboard

from core.hotkey_spec import (
    is_pad_hotkey,
    normalize_hotkey_spec,
    parse_pad_codes,
)

logger = logging.getLogger(__name__)


class HotkeyManager:
    """管理全域鍵盤熱鍵與實體手把熱鍵（pad:CODE），支援按住與放開邊緣。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # 鍵盤：key_str → (list[unhook_fn], callback, on_release)
        self._keyboard: dict[str, tuple[list[Callable[[], None]], Callable, Callable | None]] = {}
        # 手把：正規化 pad:CODE 或 pad:C1+C2 → (codes_tuple, callback, on_release)
        self._pad: dict[str, tuple[tuple[str, ...], Callable, Callable | None]] = {}
        self._held_pad_codes: set[str] = set()
        self._active_pad_chords: set[str] = set()

    def register(
        self,
        spec: str,
        callback: Callable,
        *,
        on_release: Callable | None = None,
    ) -> bool:
        """
        註冊（或更新）指定熱鍵。

        Args:
            spec: 鍵盤熱鍵（如 f6、f12）或手把熱鍵（pad:BTN_PADDLE_L）。
            callback: 按下邊緣觸發回呼。
            on_release: 選填，放開邊緣觸發回呼（供 hold 按住連發巨集使用）。
        """
        norm = normalize_hotkey_spec(spec)
        if not norm:
            return False

        with self._lock:
            if is_pad_hotkey(norm):
                codes = parse_pad_codes(norm)
                if codes is None:
                    logger.info("[HotkeyManager] 無效的手把熱鍵規格：%r", spec)
                    return False
                self._pad[norm] = (codes, callback, on_release)
                return True

            if norm in self._keyboard:
                self._remove_kb_locked(norm)

            unhooks: list[Callable[[], None]] = []
            try:
                if on_release is None:
                    handler = keyboard.add_hotkey(norm, callback, suppress=False)
                    unhooks.append(lambda h=handler: keyboard.remove_hotkey(h))
                else:
                    # 按住連發模式：去除 OS key repeat，精準分派按下／放開邊緣
                    held = {"down": False}
                    main_key = norm.split("+")[-1].strip() if "+" in norm else norm

                    if "+" in norm:
                        def _on_combo() -> None:
                            if not held["down"]:
                                held["down"] = True
                                callback()

                        h_dn = keyboard.add_hotkey(norm, _on_combo, suppress=False)
                        unhooks.append(lambda h=h_dn: keyboard.remove_hotkey(h))
                    else:
                        def _on_press(_evt: Any) -> None:
                            if not held["down"]:
                                held["down"] = True
                                callback()

                        h_dn = keyboard.on_press_key(main_key, _on_press, suppress=False)
                        unhooks.append(lambda h=h_dn: keyboard.unhook(h))

                    def _on_up(_evt: Any) -> None:
                        if held["down"]:
                            held["down"] = False
                            on_release()

                    h_up = keyboard.on_release_key(main_key, _on_up, suppress=False)
                    unhooks.append(lambda h=h_up: keyboard.unhook(h))

                self._keyboard[norm] = (unhooks, callback, on_release)
                return True
            except Exception as exc:
                for fn in unhooks:
                    try:
                        fn()
                    except Exception:
                        pass
                logger.warning("[HotkeyManager] 熱鍵 '%s' 註冊失敗：%s", norm, exc)
                return False

    def unregister(self, spec: str) -> None:
        norm = normalize_hotkey_spec(spec)
        if not norm:
            return
        with self._lock:
            self._pad.pop(norm, None)
            self._active_pad_chords.discard(norm)
            if norm in self._keyboard:
                self._remove_kb_locked(norm)

    def unregister_all(self) -> None:
        with self._lock:
            for key_str in list(self._keyboard.keys()):
                self._remove_kb_locked(key_str)
            self._pad.clear()
            self._held_pad_codes.clear()
            self._active_pad_chords.clear()

    def dispatch_physical_button(
        self,
        code: str,
        value: int,
        schedule: Callable[[Callable[[], None]], None],
    ) -> None:
        """
        由實體手把事件呼叫：
          - 支援單鍵（pad:CODE）與雙鍵組合（pad:CODE1+CODE2）
          - value==1 觸發 press（組合鍵優先於單鍵），value==0 觸發 on_release（若有）
        """
        if value not in (0, 1):
            return
        c = (code or "").strip().upper()
        if not c:
            return

        callbacks_to_fire: list[Callable] = []
        with self._lock:
            if value == 1:
                self._held_pad_codes.add(c)
                chord_fired = False
                for norm, (codes, on_press, _) in self._pad.items():
                    if len(codes) >= 2 and c in codes and norm not in self._active_pad_chords:
                        if all(req in self._held_pad_codes for req in codes):
                            self._active_pad_chords.add(norm)
                            callbacks_to_fire.append(on_press)
                            chord_fired = True
                if not chord_fired:
                    single_norm = normalize_hotkey_spec(f"pad:{c}")
                    entry = self._pad.get(single_norm)
                    if entry is not None:
                        callbacks_to_fire.append(entry[1])
            else:
                self._held_pad_codes.discard(c)
                for norm in list(self._active_pad_chords):
                    entry = self._pad.get(norm)
                    if entry is None:
                        self._active_pad_chords.discard(norm)
                        continue
                    codes, _, on_release = entry
                    if c in codes:
                        self._active_pad_chords.discard(norm)
                        if on_release is not None:
                            callbacks_to_fire.append(on_release)
                single_norm = normalize_hotkey_spec(f"pad:{c}")
                entry = self._pad.get(single_norm)
                if entry is not None and entry[2] is not None:
                    callbacks_to_fire.append(entry[2])

        for cb in callbacks_to_fire:
            schedule(cb)

    @property
    def registered_keys(self) -> list[str]:
        with self._lock:
            return list(self._keyboard.keys()) + list(self._pad.keys())

    def is_registered(self, spec: str) -> bool:
        norm = normalize_hotkey_spec(spec)
        with self._lock:
            return norm in self._keyboard or norm in self._pad

    def _remove_kb_locked(self, key_str: str) -> None:
        entry = self._keyboard.pop(key_str, None)
        if entry is not None:
            unhooks, _, _ = entry
            for fn in unhooks:
                try:
                    fn()
                except Exception:
                    pass
