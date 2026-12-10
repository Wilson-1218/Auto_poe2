"""
跟隨回報模式：定時／事件觸發儲存小地圖 overlay + 結構化 manifest。

Session 目錄結構：
  reports/follow_<slot>_<timestamp>/
    config_snapshot.json
    manifest.jsonl
    summary.json
    README_for_agent.md
    frames/000001_overlay.png
"""

from __future__ import annotations

import json
import queue
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from automation.follow_controller import FollowController, FollowState

README_FOR_AGENT = """# 跟隨回報 Session（供 Cursor Agent 分析）

## 檔案

- `config_snapshot.json`：跟隨開始時的設定
- `manifest.jsonl`：每行一筆快照 metadata（JSON）
- `frames/*_overlay.png`：小地圖 + A* 路徑疊圖
- `summary.json`：session 結束統計

## manifest 欄位

| 欄位 | 說明 |
|------|------|
| ts | ISO 時間 |
| frame_id | 序號 |
| trigger | timer / event:* |
| status | following, coasting, no_target, lost_timeout 等 |
| distance | 與目標距離 px |
| path_len | 路徑點數 |
| path_margin | 本次 A* 實際 margin（0=降級） |
| flags | no_path, margin_skip, coasting 等 |
| stick_x, stick_y | 左搖桿輸出 |
| analyze_ms, find_path_ms | 單幀耗時 |

## 圖上標記

- 橙色路徑：正常 A*
- 橘紅 + MARGIN SKIP：wall_margin 過大，走廊封死
- 灰色直線 + NO PATH：A* 失敗
- 綠點：自身；紅點：目標

## 常見優化方向

1. NO PATH / 路徑貼牆 → 調 HSV 牆色、grid_scale、wall_margin_px
2. 標記跳動 → HSV 或模板、雙目標選擇策略
3. 長時間 coasting → coast_stick_sec、偵測穩定度
"""


def _iso_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


def _pos_pair(pos: tuple[int, int] | None) -> list[int] | None:
    if pos is None:
        return None
    return [int(pos[0]), int(pos[1])]


def compute_flags(state: FollowState, wall_margin_px: int) -> list[str]:
    """從 FollowState 推導問題 flags。"""
    flags: list[str] = []
    if state.status == "coasting":
        flags.append("coasting")
    if state.status == "lost_timeout":
        flags.append("lost_timeout")
    if state.status in ("no_self", "no_target"):
        flags.append(state.status)

    path_len = len(state.path)
    if path_len == 2:
        flags.append("no_path")
    elif (
        path_len > 2
        and state.path_margin == 0
        and wall_margin_px > 0
    ):
        flags.append("margin_skip")

    if state.blink_cooldown_remaining > 0 and state.status != "at_target":
        flags.append("blink_cooldown")
    if state.self_jump_rejected:
        flags.append("self_jump_rejected")
    return flags


class FollowReporter:
    """跟隨 session 回報：PNG + jsonl manifest + 結束 summary。"""

    def __init__(
        self,
        slot_index: int,
        output_root: Path,
        *,
        interval_sec: float = 5.0,
        events_enabled: bool = True,
        event_throttle_sec: float = 1.0,
        max_frames: int = 500,
        save_raw: bool = False,
        save_wall_mask: bool = False,
    ) -> None:
        self.slot_index = slot_index
        self.output_root = Path(output_root)
        self.interval_sec = max(1.0, float(interval_sec))
        self.events_enabled = bool(events_enabled)
        self.event_throttle_sec = max(0.2, float(event_throttle_sec))
        self.max_frames = max(10, int(max_frames))
        self.save_raw = bool(save_raw)
        self.save_wall_mask = bool(save_wall_mask)

        self._session_dir: Path | None = None
        self._manifest_path: Path | None = None
        self._frames_dir: Path | None = None
        self._frame_count = 0
        self._started_at: float | None = None
        self._last_timer_at: float = 0.0
        self._last_status: str | None = None
        self._last_distance: float | None = None
        self._last_event_at: dict[str, float] = {}
        self._config_snapshot: dict[str, Any] = {}
        self._stats: dict[str, int] = {
            "total_frames": 0,
            "timer_frames": 0,
            "event_frames": 0,
            "no_path_frames": 0,
            "margin_skip_frames": 0,
            "coasting_frames": 0,
        }
        self._write_queue: queue.Queue | None = None
        self._writer_thread: threading.Thread | None = None
        self._write_queue_max = 32
        self._dropped_writes = 0

    @property
    def active(self) -> bool:
        return self._session_dir is not None

    @property
    def session_dir(self) -> Path | None:
        return self._session_dir

    def start_session(self, config_snapshot: dict[str, Any]) -> Path:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = f"follow_{self.slot_index + 1}_{ts}"
        self.output_root.mkdir(parents=True, exist_ok=True)
        session = self.output_root / name
        session.mkdir(parents=True, exist_ok=True)
        frames = session / "frames"
        frames.mkdir(exist_ok=True)

        self._session_dir = session
        self._manifest_path = session / "manifest.jsonl"
        self._frames_dir = frames
        self._frame_count = 0
        self._started_at = time.monotonic()
        self._last_timer_at = 0.0
        self._last_status = None
        self._last_distance = None
        self._last_event_at.clear()
        self._config_snapshot = dict(config_snapshot)
        for k in self._stats:
            self._stats[k] = 0
        self._dropped_writes = 0

        self._write_queue = queue.Queue(maxsize=self._write_queue_max)
        self._writer_thread = threading.Thread(
            target=self._writer_loop,
            name=f"FollowReporterWriter-{self.slot_index}",
            daemon=True,
        )
        self._writer_thread.start()

        config_path = session / "config_snapshot.json"
        with config_path.open("w", encoding="utf-8") as f:
            json.dump(config_snapshot, f, ensure_ascii=False, indent=2)

        readme = session / "README_for_agent.md"
        readme.write_text(README_FOR_AGENT, encoding="utf-8")

        return session

    def finish_session(self, reason: str = "stopped") -> None:
        if not self.active or self._session_dir is None:
            return

        q = self._write_queue
        if q is not None:
            try:
                q.put_nowait(None)
            except queue.Full:
                pass
            if self._writer_thread is not None:
                self._writer_thread.join(timeout=5.0)
        self._write_queue = None
        self._writer_thread = None

        duration = time.monotonic() - (self._started_at or time.monotonic())
        summary = {
            "reason": reason,
            "slot_index": self.slot_index,
            "duration_sec": round(duration, 2),
            "frame_count": self._frame_count,
            "stats": dict(self._stats),
            "dropped_writes": self._dropped_writes,
            "finished_at": _iso_now(),
        }
        summary_path = self._session_dir / "summary.json"
        with summary_path.open("w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)

        self._session_dir = None
        self._manifest_path = None
        self._frames_dir = None

    def _writer_loop(self) -> None:
        q = self._write_queue
        if q is None:
            return
        while True:
            item = q.get()
            if item is None:
                break
            try:
                self._persist_job(item)
            except Exception:
                pass

    def _persist_job(self, job: dict[str, Any]) -> None:
        frames_dir: Path = job["frames_dir"]
        manifest_path: Path = job["manifest_path"]
        stem: str = job["stem"]
        overlay = job["overlay"]
        cv2.imwrite(str(frames_dir / f"{stem}_overlay.png"), overlay)
        if job.get("raw") is not None:
            cv2.imwrite(str(frames_dir / f"{stem}_raw.png"), job["raw"])
        if job.get("wall_mask") is not None:
            cv2.imwrite(
                str(frames_dir / f"{stem}_wall_mask.png"), job["wall_mask"]
            )
        with manifest_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(job["entry"], ensure_ascii=False) + "\n")

    def on_frame(
        self,
        controller: FollowController,
        raw_frame: np.ndarray,
        wall_mask: np.ndarray | None,
        state: FollowState,
        *,
        analyze_ms: float,
        find_path_ms: float,
    ) -> None:
        """每幀呼叫：依定時／事件決定是否寫入快照。"""
        if not self.active or self._manifest_path is None or self._frames_dir is None:
            return
        if self._frame_count >= self.max_frames:
            return

        now = time.monotonic()
        triggers = self._collect_triggers(state, controller.wall_margin_px, now)
        if not triggers:
            return

        trigger = triggers[0]
        if len(triggers) > 1:
            trigger = f"event:{','.join(triggers)}"

        self._write_snapshot(
            controller,
            raw_frame,
            wall_mask,
            state,
            analyze_ms=analyze_ms,
            find_path_ms=find_path_ms,
            trigger=trigger,
        )

        for t in triggers:
            if t == "timer":
                self._stats["timer_frames"] += 1
            else:
                self._stats["event_frames"] += 1

    def _collect_triggers(
        self,
        state: FollowState,
        wall_margin_px: int,
        now: float,
    ) -> list[str]:
        triggers: list[str] = []

        if self._started_at is not None:
            if now - self._last_timer_at >= self.interval_sec:
                triggers.append("timer")
                self._last_timer_at = now

        if self.events_enabled:
            flags = compute_flags(state, wall_margin_px)

            if self._last_status is not None and state.status != self._last_status:
                if self._should_report_status_change(
                    self._last_status, state
                ) and self._throttle_ok("status_change", now):
                    triggers.append(f"status:{state.status}")

            if "no_path" in flags and self._throttle_ok("no_path", now):
                triggers.append("no_path")

            if "margin_skip" in flags and self._throttle_ok("margin_skip", now):
                triggers.append("margin_skip")

            if self._last_distance is not None and state.distance > 0:
                jump = state.distance - self._last_distance
                # 自身跳變被拒時距離常假性暴增，勿記為 distance_jump
                if (
                    jump >= 50.0
                    and not state.self_jump_rejected
                    and self._throttle_ok("distance_jump", now)
                ):
                    triggers.append("distance_jump")

            if state.status == "lost_timeout" and self._throttle_ok("lost_timeout", now):
                triggers.append("lost_timeout")

        self._last_status = state.status
        if state.distance > 0:
            self._last_distance = state.distance

        return triggers

    def _should_report_status_change(
        self, prev_status: str, state: FollowState
    ) -> bool:
        if state.status == "at_target":
            return False
        if prev_status == "at_target" and state.status == "following":
            stop = float(self._config_snapshot.get("stop_distance", 15.0))
            resume = float(
                self._config_snapshot.get("follow_resume_hysteresis_px", 8.0)
            )
            margin = float(
                self._config_snapshot.get("follow_status_report_margin_px", 12.0)
            )
            if state.distance <= stop + resume + margin:
                return False
        return True

    def _throttle_ok(self, key: str, now: float) -> bool:
        last = self._last_event_at.get(key, 0.0)
        if now - last < self.event_throttle_sec:
            return False
        self._last_event_at[key] = now
        return True

    def _write_snapshot(
        self,
        controller: FollowController,
        raw_frame: np.ndarray,
        wall_mask: np.ndarray | None,
        state: FollowState,
        *,
        analyze_ms: float,
        find_path_ms: float,
        trigger: str,
    ) -> None:
        assert self._frames_dir is not None
        assert self._manifest_path is not None
        assert self._write_queue is not None

        self._frame_count += 1
        fid = self._frame_count
        stem = f"{fid:06d}"

        if state.frame_bgr is not None:
            overlay = state.frame_bgr
        else:
            overlay = controller._draw_overlay(raw_frame.copy(), state)
        overlay_rel = f"frames/{stem}_overlay.png"

        raw_rel: str | None = None
        raw_copy = None
        if self.save_raw:
            raw_rel = f"frames/{stem}_raw.png"
            raw_copy = raw_frame.copy()

        mask_rel: str | None = None
        mask_copy = None
        if self.save_wall_mask and wall_mask is not None:
            mask_rel = f"frames/{stem}_wall_mask.png"
            mask_copy = wall_mask.copy()

        flags = compute_flags(state, controller.wall_margin_px)
        for f in flags:
            if f == "no_path":
                self._stats["no_path_frames"] += 1
            elif f == "margin_skip":
                self._stats["margin_skip_frames"] += 1
            elif f == "coasting":
                self._stats["coasting_frames"] += 1

        entry: dict[str, Any] = {
            "ts": _iso_now(),
            "frame_id": fid,
            "trigger": trigger,
            "status": state.status,
            "distance": state.distance,
            "fps": state.fps,
            "self_pos": _pos_pair(state.self_pos),
            "target_pos": _pos_pair(state.target_pos),
            "path_len": len(state.path),
            "path_margin": state.path_margin,
            "path": [[int(x), int(y)] for x, y in state.path] if state.path else [],
            "stick_x": round(state.stick_x, 4) if state.stick_x is not None else None,
            "stick_y": round(state.stick_y, 4) if state.stick_y is not None else None,
            "flags": flags,
            "analyze_ms": round(analyze_ms, 2),
            "find_path_ms": round(find_path_ms, 2),
            "blink_enabled": state.blink_enabled,
            "blink_cooldown_remaining": round(state.blink_cooldown_remaining, 2),
            "png": overlay_rel,
        }
        if raw_rel:
            entry["raw_png"] = raw_rel
        if mask_rel:
            entry["wall_mask_png"] = mask_rel

        job = {
            "frames_dir": self._frames_dir,
            "manifest_path": self._manifest_path,
            "stem": stem,
            "overlay": overlay.copy() if state.frame_bgr is not None else overlay,
            "raw": raw_copy,
            "wall_mask": mask_copy,
            "entry": entry,
        }
        try:
            self._write_queue.put_nowait(job)
        except queue.Full:
            self._dropped_writes += 1
            self._frame_count -= 1
            return

        self._stats["total_frames"] += 1
