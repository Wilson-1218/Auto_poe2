"""虛擬手把輸入所有權：避免巨集與跟隨同時寫同一支控制器。"""

from __future__ import annotations

import threading
from typing import Callable


OwnerKind = str  # "follow" | "macro"


class ControllerGate:
    """
    每支虛擬控制器同時僅允許一個擁有者（follow 或 macro）。

    claim 時若已有其他擁有者，先呼叫其 on_evict 再移交。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._owners: dict[int, tuple[OwnerKind, str, Callable[[], None] | None]] = {}

    def claim(
        self,
        controller_index: int,
        kind: OwnerKind,
        owner_id: str,
        *,
        on_evict: Callable[[], None] | None = None,
    ) -> None:
        evict_cb: Callable[[], None] | None = None
        with self._lock:
            prev = self._owners.get(controller_index)
            if prev is not None:
                prev_kind, prev_id, prev_evict = prev
                if prev_kind == kind and prev_id == owner_id:
                    self._owners[controller_index] = (kind, owner_id, on_evict)
                    return
                evict_cb = prev_evict
            self._owners[controller_index] = (kind, owner_id, on_evict)
        if evict_cb is not None:
            try:
                evict_cb()
            except Exception:
                pass

    def release(self, controller_index: int, kind: OwnerKind, owner_id: str) -> None:
        with self._lock:
            prev = self._owners.get(controller_index)
            if prev is None:
                return
            prev_kind, prev_id, _ = prev
            if prev_kind == kind and prev_id == owner_id:
                del self._owners[controller_index]

    def owner(self, controller_index: int) -> tuple[OwnerKind, str] | None:
        with self._lock:
            prev = self._owners.get(controller_index)
            if prev is None:
                return None
            return prev[0], prev[1]
