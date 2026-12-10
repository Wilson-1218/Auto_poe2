"""
core/session_stats.py
本次模擬實戰統計追蹤器（純記憶體、零磁碟開銷，供儀表板即時顯示）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class SessionStats:
    """記錄單次模擬階段的跟隨、保命、閃避與巨集實戰統計。"""

    started_at: float | None = None
    follow_direct_frames: int = 0
    follow_astar_frames: int = 0
    stuck_recoveries: int = 0
    macro_cycles: int = 0
    coop_dodges: int = 0
    companion_interacts: int = 0
    survival_life_triggers: int = 0
    survival_mana_triggers: int = 0
    _prev_stuck: bool = field(default=False, repr=False)

    def reset(self, *, running: bool = False) -> None:
        self.started_at = time.monotonic() if running else None
        self.follow_direct_frames = 0
        self.follow_astar_frames = 0
        self.stuck_recoveries = 0
        self.macro_cycles = 0
        self.coop_dodges = 0
        self.companion_interacts = 0
        self.survival_life_triggers = 0
        self.survival_mana_triggers = 0
        self._prev_stuck = False

    def record_follow_status(self, status: str) -> None:
        if status == "following_direct":
            self.follow_direct_frames += 1
            self._prev_stuck = False
        elif status == "following_astar":
            self.follow_astar_frames += 1
            self._prev_stuck = False
        elif status == "recovering_stuck":
            if not self._prev_stuck:
                self.stuck_recoveries += 1
                self._prev_stuck = True
        else:
            self._prev_stuck = False

    def elapsed_str(self, *, now: float | None = None) -> str:
        if self.started_at is None:
            return "00:00"
        sec = max(0, int((time.monotonic() if now is None else now) - self.started_at))
        m, s = divmod(sec, 60)
        h, m = divmod(m, 60)
        return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"

    def follow_direct_ratio_text(self) -> str:
        tot = self.follow_direct_frames + self.follow_astar_frames
        if tot == 0:
            return "—"
        pct = int(round(self.follow_direct_frames / tot * 100.0))
        return f"直走 {pct}% / 繞牆 {100 - pct}%"
