"""
熱鍵管理器 (HotkeyManager) - core/hotkey_manager.py

封裝 keyboard.add_hotkey / keyboard.remove_hotkey，以及實體手把按鍵（pad:CODE）：
  - 鍵盤：具名熱鍵的安全註冊 / 取消註冊
  - 手把：以正規化字串 pad:BTN_SOUTH 等註冊，由 PhysicalGamepadListener 回呼內
    呼叫 dispatch_physical_button 觸發
  - 全部清除（供模擬停止時呼叫）
  - 執行緒安全（threading.Lock）

注意事項：
  - 熱鍵回呼在 keyboard 或 XInput 輪詢執行緒中觸發，
    若需更新 GUI，請在回呼中使用 widget.after(0, fn) 或傳入的 schedule。
  - 手把熱鍵僅對目前連線之實體 XInput 手把（與 PhysicalGamepadListener 槽位一致）有效。
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

import keyboard

from core.hotkey_spec import is_pad_hotkey, normalize_hotkey_spec, parse_pad_code

logger = logging.getLogger(__name__)


class HotkeyManager:
    """
    管理全域鍵盤熱鍵與實體手把熱鍵（pad:CODE）。

    使用方式：
        mgr = HotkeyManager()
        mgr.register("f1", my_callback)
        mgr.register("pad:BTN_SOUTH", my_callback)
        mgr.dispatch_physical_button("BTN_SOUTH", 1, lambda cb: root.after(0, cb))
        mgr.unregister("f1")
        mgr.unregister_all()
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # 鍵盤：key_str → (keyboard_handler, callback)
        self._keyboard: dict[str, tuple[Any, Callable]] = {}
        # 手把：正規化 pad:CODE → callback
        self._pad: dict[str, Callable] = {}

    # ── 公開介面 ──────────────────────────────────────────────────────────

    def register(self, spec: str, callback: Callable) -> bool:
        """
        註冊（或更新）指定熱鍵。

        spec 可為鍵盤（如 f9、ctrl+f1）或手把 pad:BTN_SOUTH（CODE 須在常數表內）。
        """
        norm = normalize_hotkey_spec(spec)
        if not norm:
            return False

        with self._lock:
            if is_pad_hotkey(norm):
                if parse_pad_code(norm) is None:
                    logger.info(f"[HotkeyManager] 無效的手把熱鍵規格：{spec!r}")
                    return False
                self._pad.pop(norm, None)
                self._pad[norm] = callback
                return True

            if norm in self._keyboard:
                self._remove_kb_locked(norm)
            try:
                handler = keyboard.add_hotkey(norm, callback, suppress=False)
                self._keyboard[norm] = (handler, callback)
                return True
            except Exception as exc:
                logger.warning(f"[HotkeyManager] 熱鍵 '{norm}' 註冊失敗：{exc}")
                return False

    def unregister(self, spec: str) -> None:
        """取消指定熱鍵（鍵盤或 pad:，若不存在則靜默忽略）。"""
        norm = normalize_hotkey_spec(spec)
        if not norm:
            return
        with self._lock:
            self._pad.pop(norm, None)
            if norm in self._keyboard:
                self._remove_kb_locked(norm)

    def unregister_all(self) -> None:
        """取消所有已註冊的熱鍵（模擬停止時呼叫）。"""
        with self._lock:
            for key_str in list(self._keyboard.keys()):
                self._remove_kb_locked(key_str)
            self._pad.clear()

    def dispatch_physical_button(
        self,
        code: str,
        value: int,
        schedule: Callable[[Callable[[], None]], None],
    ) -> None:
        """
        由實體手把按鍵事件呼叫（通常在背景執行緒）。

        僅在 value==1（按下邊緣）時觸發已註冊之 pad:CODE 回呼。
        schedule 應將回呼排入主執行緒，例如 lambda cb: root.after(0, cb)。
        """
        if value != 1:
            return
        c = (code or "").strip().upper()
        norm = normalize_hotkey_spec(f"pad:{c}")
        with self._lock:
            cb = self._pad.get(norm)
        if cb is not None:
            schedule(cb)

    @property
    def registered_keys(self) -> list[str]:
        """目前已註冊的熱鍵規格快照（鍵盤 + pad）。"""
        with self._lock:
            return list(self._keyboard.keys()) + list(self._pad.keys())

    def is_registered(self, spec: str) -> bool:
        norm = normalize_hotkey_spec(spec)
        with self._lock:
            return norm in self._keyboard or norm in self._pad

    # ── 私有輔助 ──────────────────────────────────────────────────────────

    def _remove_kb_locked(self, key_str: str) -> None:
        entry = self._keyboard.pop(key_str, None)
        if entry is not None:
            handler, _ = entry
            try:
                keyboard.remove_hotkey(handler)
            except Exception:
                pass
