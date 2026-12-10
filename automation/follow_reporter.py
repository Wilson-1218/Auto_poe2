"""
automation/follow_reporter.py
Auto-Follow v2 跟隨回報紀錄器（manifest.jsonl + 疊圖 PNG + summary.json）。
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np

from automation.follow_controller import FollowState
from vision.follow_types import cv_imwrite

logger = logging.getLogger(__name__)


def compute_anomaly_flags(
    state: FollowState,
    prev_state: Optional[FollowState],
    *,
    stop_distance_px: float = 130.0,
    resume_hysteresis_px: float = 65.0,
    distance_jump_px: float = 280.0,
) -> list[str]:
    """依當幀與前幀狀態計算異常標記，供事件截圖與摘要統計。"""
    flags: list[str] = []
    if state.status == "recovering_stuck":
        flags.append("stuck_recovery")
    if state.status == "following_astar" and len(state.path) == 2 and state.path_margin == 0:
        flags.append("no_path")
    elif state.status == "following_astar" and state.path_margin == 0:
        flags.append("narrow_passage")
    if state.source == "lost":
        flags.append("vision_lost")
    if (
        prev_state is not None
        and prev_state.status != state.status
        and state.status not in ("at_target", "following_direct")
    ):
        flags.append(f"status:{prev_state.status}->{state.status}")
    if (
        prev_state is not None
        and not state.self_jump_rejected
        and prev_state.distance > 0.0
        and state.distance > 0.0
        and abs(state.distance - prev_state.distance) > float(distance_jump_px)
    ):
        flags.append("distance_jump")
    return flags


class FollowReporter:
    """跟隨 session 回報紀錄器。"""

    def __init__(
        self,
        *,
        slot_index: int = 0,
        output_dir: str | Path = "reports",
        interval_sec: float = 5.0,
        events_enabled: bool = True,
        save_raw: bool = False,
        save_wall_mask: bool = False,
        max_frames: int = 500,
    ) -> None:
        self.slot_index = int(slot_index)
        self.output_dir = Path(output_dir)
        self.interval_sec = max(0.5, float(interval_sec))
        self.events_enabled = bool(events_enabled)
        self.save_raw = bool(save_raw)
        self.save_wall_mask = bool(save_wall_mask)
        self.max_frames = max(1, int(max_frames))

        self.active: bool = False
        self.session_dir: Optional[Path] = None
        self._frames_dir: Optional[Path] = None
        self._manifest_path: Optional[Path] = None
        self._started_at: float = 0.0
        self._last_saved_at: float = 0.0
        self._saved_count: int = 0
        self._total_frames: int = 0
        self._prev_state: Optional[FollowState] = None
        self._status_counts: Counter[str] = Counter()
        self._source_counts: Counter[str] = Counter()
        self._flag_counts: Counter[str] = Counter()

    def start_session(self, config_snapshot: dict[str, Any]) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.session_dir = self.output_dir / f"follow_{self.slot_index}_{stamp}"
        self._frames_dir = self.session_dir / "frames"
        self._frames_dir.mkdir(parents=True, exist_ok=True)
        self._manifest_path = self.session_dir / "manifest.jsonl"

        with open(self.session_dir / "config_snapshot.json", "w", encoding="utf-8") as f:
            json.dump(config_snapshot, f, indent=2, ensure_ascii=False)

        self._started_at = time.perf_counter()
        self._last_saved_at = 0.0
        self._saved_count = 0
        self._total_frames = 0
        self._prev_state = None
        self._status_counts.clear()
        self._source_counts.clear()
        self._flag_counts.clear()
        self.active = True
        return self.session_dir

    def on_frame(
        self,
        controller: Any,
        raw_frame: np.ndarray,
        wall_mask: Optional[np.ndarray],
        state: FollowState,
        *,
        analyze_ms: float = 0.0,
        find_path_ms: float = 0.0,
    ) -> None:
        if not self.active or self._manifest_path is None or self._frames_dir is None:
            return

        now = time.perf_counter()
        self._total_frames += 1
        self._status_counts[state.status] += 1
        self._source_counts[state.source] += 1

        flags = compute_anomaly_flags(
            state,
            self._prev_state,
            stop_distance_px=float(getattr(controller, "stop_distance_px", 130.0)),
            resume_hysteresis_px=float(getattr(controller, "resume_hysteresis_px", 65.0)),
        )
        for fl in flags:
            self._flag_counts[fl] += 1

        periodic_due = (now - self._last_saved_at) >= self.interval_sec
        event_due = self.events_enabled and bool(flags)
        should_save = (periodic_due or event_due) and (self._saved_count < self.max_frames)

        if should_save:
            self._saved_count += 1
            self._last_saved_at = now
            idx = self._saved_count
            overlay_rel: Optional[str] = None
            if state.frame_bgr is not None:
                ov_path = self._frames_dir / f"{idx:04d}_overlay.png"
                cv_imwrite(ov_path, state.frame_bgr)
                overlay_rel = f"frames/{ov_path.name}"
            if self.save_raw and raw_frame is not None:
                cv_imwrite(self._frames_dir / f"{idx:04d}_raw.png", raw_frame)
            if self.save_wall_mask and wall_mask is not None:
                cv_imwrite(self._frames_dir / f"{idx:04d}_wall.png", wall_mask)

            entry = {
                "seq": idx,
                "t_sec": round(now - self._started_at, 3),
                "trigger": "event" if event_due else "interval",
                "status": state.status,
                "source": state.source,
                "distance": state.distance,
                "distance_px": state.distance,
                "self_pos": list(state.self_pos) if state.self_pos else None,
                "target_pos": list(state.target_pos) if state.target_pos else None,
                "self_screen": list(state.self_screen_pos) if state.self_screen_pos else None,
                "target_screen": list(state.target_screen_pos) if state.target_screen_pos else None,
                "stick": [
                    round(float(state.stick_x or 0.0), 3),
                    round(float(state.stick_y or 0.0), 3),
                ],
                "path_len": len(state.path),
                "path_margin": state.path_margin,
                "analyze_ms": round(float(analyze_ms), 2),
                "find_path_ms": round(float(find_path_ms), 2),
                "flags": flags,
                "overlay": overlay_rel,
            }
            with open(self._manifest_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

        self._prev_state = state

    def finish_session(self, reason: str = "stopped") -> Optional[Path]:
        if not self.active or self.session_dir is None:
            return None
        self.active = False
        summary = {
            "reason": reason,
            "duration_sec": round(max(0.0, time.perf_counter() - self._started_at), 2),
            "total_frames": self._total_frames,
            "saved_frames": self._saved_count,
            "status_counts": dict(self._status_counts),
            "source_counts": dict(self._source_counts),
            "flag_counts": dict(self._flag_counts),
        }
        out = self.session_dir / "summary.json"
        with open(out, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2, ensure_ascii=False)
        return out
