"""FollowReporter 單元測試。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from automation.follow_controller import FollowState
from automation.follow_reporter import FollowReporter, compute_flags


def test_compute_flags_no_path() -> None:
    state = FollowState(path=[(0, 0), (10, 10)], path_margin=8, status="following")
    assert "no_path" in compute_flags(state, wall_margin_px=8)


def test_compute_flags_margin_skip() -> None:
    state = FollowState(
        path=[(0, 0), (5, 5), (10, 10)],
        path_margin=0,
        status="following",
    )
    flags = compute_flags(state, wall_margin_px=8)
    assert "margin_skip" in flags


def test_compute_flags_skips_blink_cooldown_at_target() -> None:
    state = FollowState(
        status="at_target",
        blink_cooldown_remaining=2.0,
        distance=12.0,
    )
    assert "blink_cooldown" not in compute_flags(state, wall_margin_px=8)


def test_reporter_ignores_at_target_status_event(tmp_path: Path) -> None:
    reporter = FollowReporter(
        0,
        tmp_path,
        interval_sec=60.0,
        events_enabled=True,
        max_frames=10,
    )
    reporter.start_session({"controller": 1})
    reporter._last_status = "following"

    state = FollowState(
        self_pos=(10, 20),
        target_pos=(12, 20),
        path=[(10, 20), (12, 20)],
        distance=12.0,
        status="at_target",
    )
    triggers = reporter._collect_triggers(state, wall_margin_px=8, now=1.0)
    assert not any(t.startswith("status:at_target") for t in triggers)


def test_reporter_ignores_hysteresis_following_resume(tmp_path: Path) -> None:
    reporter = FollowReporter(
        0,
        tmp_path,
        interval_sec=60.0,
        events_enabled=True,
        max_frames=10,
    )
    reporter.start_session({
        "stop_distance": 15.0,
        "follow_resume_hysteresis_px": 8.0,
        "follow_status_report_margin_px": 12.0,
    })
    reporter._last_status = "at_target"

    state = FollowState(
        self_pos=(10, 20),
        target_pos=(35, 20),
        path=[(10, 20), (35, 20)],
        distance=27.0,
        status="following",
    )
    triggers = reporter._collect_triggers(state, wall_margin_px=8, now=1.0)
    assert not any(t.startswith("status:following") for t in triggers)


def test_reporter_skips_distance_jump_when_self_jump_rejected(tmp_path: Path) -> None:
    reporter = FollowReporter(
        0,
        tmp_path,
        interval_sec=60.0,
        events_enabled=True,
        max_frames=10,
    )
    reporter.start_session({"controller": 1})
    reporter._last_distance = 20.0
    reporter._last_status = "following"

    state = FollowState(
        self_pos=(10, 20),
        target_pos=(100, 20),
        path=[(10, 20), (100, 20)],
        distance=80.0,
        status="following",
        self_jump_rejected=True,
    )
    triggers = reporter._collect_triggers(state, wall_margin_px=8, now=10.0)
    assert "distance_jump" not in triggers


def test_reporter_emits_distance_jump_when_legitimate(tmp_path: Path) -> None:
    reporter = FollowReporter(
        0,
        tmp_path,
        interval_sec=60.0,
        events_enabled=True,
        max_frames=10,
    )
    reporter.start_session({"controller": 1})
    reporter._last_distance = 20.0
    reporter._last_status = "following"

    state = FollowState(
        self_pos=(10, 20),
        target_pos=(100, 20),
        path=[(10, 20), (100, 20)],
        distance=80.0,
        status="following",
        self_jump_rejected=False,
    )
    triggers = reporter._collect_triggers(state, wall_margin_px=8, now=10.0)
    assert "distance_jump" in triggers


def test_follow_reporter_session_writes_files(tmp_path: Path) -> None:
    reporter = FollowReporter(
        0,
        tmp_path,
        interval_sec=1.0,
        events_enabled=True,
        max_frames=10,
    )
    session = reporter.start_session({"controller": 1, "stop_distance": 25.0})
    assert session.is_dir()
    assert (session / "config_snapshot.json").is_file()
    assert (session / "README_for_agent.md").is_file()

    frame = np.zeros((40, 60, 3), dtype=np.uint8)
    state = FollowState(
        self_pos=(10, 20),
        target_pos=(50, 20),
        path=[(10, 20), (50, 20)],
        distance=40.0,
        status="following",
        fps=5.0,
        path_margin=8,
        stick_x=0.5,
        stick_y=-0.3,
        analyze_ms=12.0,
        find_path_ms=3.0,
    )

    class _FakeCtrl:
        wall_margin_px = 8

        @staticmethod
        def _draw_overlay(f: np.ndarray, s: FollowState) -> np.ndarray:
            return f

    reporter._last_timer_at = 0.0
    reporter.on_frame(_FakeCtrl(), frame, None, state, analyze_ms=12.0, find_path_ms=3.0)

    reporter.finish_session("test")
    manifest = session / "manifest.jsonl"
    assert manifest.is_file()
    lines = manifest.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert "timer" in row["trigger"]
    assert row["stick_x"] == 0.5
    assert row["flags"] == ["no_path"]

    summary = json.loads((session / "summary.json").read_text(encoding="utf-8"))
    assert summary["frame_count"] == 1
    assert summary["reason"] == "test"
