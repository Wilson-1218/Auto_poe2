"""鍵盤 one-shot 熱鍵捕獲輔助（供 UI 共用）。"""

from __future__ import annotations

from typing import Callable

import keyboard


class KeyboardCaptureSession:
    """
    管理單次 keyboard.hook 捕獲生命週期。

    用法：
        session = KeyboardCaptureSession(on_key=fn, on_start=..., on_end=...)
        session.start()
        ...
        session.cancel()  # 或等待 on_key 觸發後自動 finalize
    """

    def __init__(
        self,
        on_key: Callable[[str], None],
        *,
        on_start: Callable[[], None] | None = None,
        on_end: Callable[[], None] | None = None,
        schedule: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._on_key = on_key
        self._on_start = on_start
        self._on_end = on_end
        self._schedule = schedule or (lambda fn: fn())
        self._hook: Callable | None = None
        self._active = False
        self._hook_fired = False

    @property
    def active(self) -> bool:
        return self._active

    def start(self) -> None:
        if self._active:
            return
        self._active = True
        self._hook_fired = False
        if self._on_start:
            self._on_start()

        def _one_shot(event: keyboard.KeyboardEvent) -> None:
            if event.event_type == keyboard.KEY_DOWN and not self._hook_fired:
                self._hook_fired = True
                captured = event.name or ""
                self._schedule(lambda k=captured: self._finalize(k))

        self._hook = keyboard.hook(_one_shot, suppress=False)

    def _finalize(self, key: str) -> None:
        self._unhook()
        self._active = False
        if self._on_end:
            self._on_end()
        self._on_key(key)

    def cancel(self) -> None:
        """取消捕獲並恢復 mapper paused 等外部狀態。"""
        was_active = self._active
        self._unhook()
        self._active = False
        if was_active and self._on_end:
            self._on_end()

    def _unhook(self) -> None:
        if self._hook is not None:
            try:
                keyboard.unhook(self._hook)
            except Exception:
                pass
            self._hook = None
