"""Auto-Follow v2 FollowReporter 單元測試。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from automation.follow_controller import FollowState
from automation.follow_reporter import FollowReporter, compute_anomaly_flags


def test_compute_flags_detects_stuck_and_no_path() -> None:
    st_stuck = FollowState(status="recovering_stuck", source="hybrid")
    assert "stuck_recovery" in compute_anomaly_flags(st_stuck, None)

    st_np = FollowState(
        status="following_astar",
        source="hybrid",
        path=[(0, 0), (50, 50)],
        path_margin=0,
    )
    assert "no_path" in compute_anomaly_flags(st_np, None)


def test_compute_flags_skips_distance_jump_when_self_jump_rejected() -> None:
    prev = FollowState(status="following_direct", distance=150.0)
    cur = FollowState(
        status="following_direct",
        distance=550.0,
        self_jump_rejected=True,
    )
    assert "distance_jump" not in compute_anomaly_flags(cur, prev)

    cur_legit = FollowState(
        status="following_direct",
        distance=550.0,
        self_jump_rejected=False,
    )
    assert "distance_jump" in compute_anomaly_flags(cur_legit, prev)


def test_reporter_session_writes_manifest_overlay_and_summary(tmp_path: Path) -> None:
    rep = FollowReporter(
        slot_index=0,
        output_dir=tmp_path,
        interval_sec=0.5,
        events_enabled=True,
    )
    session_dir = rep.start_session({"follow_role": "p2_follows_p1"})
    ctrl = SimpleNamespace(stop_distance_px=130.0, resume_hysteresis_px=65.0)
    raw = np.zeros((100, 100, 3), dtype=np.uint8)
    state = FollowState(
        status="following_direct",
        source="hybrid",
        distance=240.0,
        self_pos=(10, 10),
        target_pos=(30, 10),
        frame_bgr=raw.copy(),
    )
    rep.on_frame(ctrl, raw, None, state, analyze_ms=12.5, find_path_ms=1.2)
    summary_path = rep.finish_session("stopped")

    assert summary_path is not None and summary_path.is_file()
    assert (session_dir / "config_snapshot.json").is_file()
    manifest = (session_dir / "manifest.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(manifest) == 1
    row = json.loads(manifest[0])
    assert row["source"] == "hybrid"
    assert row["distance"] == 240.0
    assert (session_dir / row["overlay"]).is_file()
