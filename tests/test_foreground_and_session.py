"""前景視窗保護、實戰統計與極速 HUD 檢測單元測試。"""

from __future__ import annotations

import numpy as np

from core.foreground_guard import is_game_window_foreground
from core.session_stats import SessionStats
from vision.vital_globe_detector import (
    GLOBE_Y_BOT,
    GLOBE_Y_TOP,
    P1_GLOBE_CX,
    is_game_hud_visible,
)


def test_is_game_window_foreground_matches_keywords() -> None:
    assert is_game_window_foreground("Path of Exile", title="Path of Exile 2")
    assert is_game_window_foreground("path of exile 2, poe2", title="POE2 Client")
    assert not is_game_window_foreground("Path of Exile", title="Google Chrome - Trade")
    assert not is_game_window_foreground("Path of Exile", title="")


def test_session_stats_tracks_follow_ratio_stuck_and_elapsed() -> None:
    st = SessionStats()
    st.reset(running=True)
    st.started_at = 100.0
    assert st.elapsed_str(now=165.0) == "01:05"

    for _ in range(3):
        st.record_follow_status("following_direct")
    st.record_follow_status("following_astar")
    # 連續多幀 recovering_stuck 只計 1 次脫困事件
    st.record_follow_status("recovering_stuck")
    st.record_follow_status("recovering_stuck")
    st.record_follow_status("following_direct")
    st.record_follow_status("recovering_stuck")

    assert st.stuck_recoveries == 2
    assert st.follow_direct_ratio_text() == "直走 80% / 繞牆 20%"


def test_is_game_hud_visible_fast_check() -> None:
    black = np.zeros((1080, 1920, 3), dtype=np.uint8)
    assert not is_game_hud_visible(black)

    with_hud = black.copy()
    # 繪製 P1 球體中央金色分隔線
    with_hud[GLOBE_Y_TOP:GLOBE_Y_BOT + 1, P1_GLOBE_CX - 2:P1_GLOBE_CX + 3] = (45, 160, 200)
    assert is_game_hud_visible(with_hud)
