"""Auto-Follow v2 FollowController 單元測試。"""

from __future__ import annotations

import math
from unittest.mock import MagicMock

import numpy as np

from automation.follow_controller import FollowController
from vision.follow_types import FollowObservation, PlayerDetection


def _obs(
    p1_scr=(1100, 400),
    p2_scr=(750, 400),
    p1_mm=(210, 130),
    p2_mm=(160, 130),
    wall_mask=None,
    p2_method="template",
    p1_method="template",
    source="hybrid",
) -> FollowObservation:
    wm = np.zeros((90, 120), dtype=np.uint8) if wall_mask is None else wall_mask
    return FollowObservation(
        p1_screen=PlayerDetection(pos=p1_scr, confidence=0.95, method=p1_method) if p1_scr else None,
        p2_screen=PlayerDetection(pos=p2_scr, confidence=0.95, method=p2_method) if p2_scr else None,
        p1_minimap=PlayerDetection(pos=p1_mm, confidence=0.95, method=p1_method) if p1_mm else None,
        p2_minimap=PlayerDetection(pos=p2_mm, confidence=0.95, method=p2_method) if p2_mm else None,
        wall_mask=wm,
        wall_path_pixel_step=1 if wall_mask is not None else 3,
        source=source,
    )


def test_direct_follow_uses_screen_vector_when_los_clear() -> None:
    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.follow_role = "p2_follows_p1"
    fc.stop_distance_px = 100.0
    fc.stick_smoothing_sec = 0.0

    fs = fc._process(_obs(p1_scr=(1100, 400), p2_scr=(750, 400)), now=1.0)
    assert fs.status == "following_direct"
    assert fs.distance == 350.0
    # P2(750,400) -> P1(1100,400) 應向右推桿 (+1, 0)
    args = mgr.joystick_move.call_args[0]
    assert args[1] > 0.95 and abs(args[2]) < 0.05


def test_astar_follow_activates_when_wall_blocks_los() -> None:
    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.grid_scale = 1
    fc.wall_margin_px = 2
    fc.stop_distance_px = 50.0
    fc.stick_smoothing_sec = 0.0

    # 在 x=30 放一面 y=0..40 的牆，逼迫角色從下方繞過
    wm = np.zeros((60, 60), dtype=np.uint8)
    wm[0:42, 30] = 255
    obs = _obs(
        p1_scr=(1100, 400),
        p2_scr=(750, 400),
        p1_mm=(45, 20),
        p2_mm=(15, 20),
        wall_mask=wm,
    )
    fs = fc._process(obs, now=1.0)
    assert fs.status == "following_astar"
    assert len(fs.path) >= 3
    # 因下方繞行，左搖桿應有明顯向下分量（y < 0）
    args = mgr.joystick_move.call_args[0]
    assert args[2] < -0.2


def test_arrival_and_resume_hysteresis() -> None:
    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.stop_distance_px = 120.0
    fc.resume_hysteresis_px = 60.0

    # 距離 100 <= 120 → 停步
    fs1 = fc._process(_obs(p1_scr=(850, 400), p2_scr=(750, 400)), now=1.0)
    assert fs1.status == "at_target"

    # 距離拉開到 150（仍 <= 120 + 60 = 180）→ 維持停步不抖動
    fs2 = fc._process(_obs(p1_scr=(900, 400), p2_scr=(750, 400)), now=1.2)
    assert fs2.status == "at_target"

    # 距離拉開到 200（> 180）→ 恢復跟隨
    fs3 = fc._process(_obs(p1_scr=(950, 400), p2_scr=(750, 400)), now=1.4)
    assert fs3.status == "following_direct"


def test_stuck_detection_triggers_sidestep_recovery() -> None:
    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.stuck_recovery_enabled = True
    fc.stuck_timeout_sec = 1.0
    fc.stuck_sidestep_sec = 0.4
    fc.stick_smoothing_sec = 0.0

    obs = _obs(p1_scr=(1100, 400), p2_scr=(750, 400))
    fs0 = fc._process(obs, now=1.0)
    assert fs0.status == "following_direct"

    # 1.2 秒後原地未動 → 觸發卡牆側移脫困
    fs1 = fc._process(obs, now=2.2)
    assert fs1.status == "recovering_stuck"
    assert fs1.stuck_recovering is True
    # 側移方向應明顯偏離原本純向右 (+1, 0)
    sx, sy = mgr.joystick_move.call_args[0][1:3]
    assert abs(sy) > 0.7

    # 脫困時間（0.4s）結束後恢復正常跟隨
    fs2 = fc._process(obs, now=2.7)
    assert fs2.status == "following_direct"


def test_stick_smoothing_preserves_magnitude_on_turn() -> None:
    fc = FollowController(MagicMock())
    fc.stick_magnitude = 1.0
    fc.stick_smoothing_sec = 0.1
    s1 = fc._apply_stick_smoothing((1.0, 0.0), dt=0.05)
    s2 = fc._apply_stick_smoothing((0.0, 1.0), dt=0.05)
    assert math.isclose(math.hypot(*s1), 1.0, rel_tol=1e-3)
    assert math.isclose(math.hypot(*s2), 1.0, rel_tol=1e-3)
    assert 0.0 < s2[0] < 1.0 and 0.0 < s2[1] < 1.0


def test_smart_blink_aims_fires_and_releases_on_stop() -> None:
    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.blink_enabled = True
    fc.blink_min_distance_px = 300.0
    fc.blink_distance_hysteresis_px = 50.0
    fc.blink_cooldown_sec = 2.0
    fc.blink_face_sec = 0.15
    fc.blink_press_ms = 80

    far = _obs(p1_scr=(1300, 400), p2_scr=(750, 400))
    fc._process(far, now=1.0)
    assert mgr.press_button.call_count == 0  # 先轉向瞄準

    fc._process(far, now=1.2)
    assert mgr.press_button.call_count == 1  # 到時按下閃現

    fc.stop()
    assert mgr.release_button.call_count == 1  # stop 立刻釋放按鍵


def test_blind_memory_coasts_then_stops() -> None:
    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.coast_stick_sec = 0.5
    fc._last_stick_xy = (1.0, 0.0)

    blind = _obs(p1_scr=None, p2_scr=None, p1_mm=None, p2_mm=None, source="lost")
    fs1 = fc._process(blind, now=1.0)
    assert fs1.status == "coasting"
    fs2 = fc._process(blind, now=1.6)
    assert fs2.status == "no_self"


def test_switch_role_live_handoff_resets_old_controller_and_flips_direction() -> None:
    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.follow_role = "p2_follows_p1"
    fc.controller = 1
    fc.stop_distance_px = 100.0
    fc.stick_smoothing_sec = 0.0

    # 先執行一次 P2(750,400) -> P1(1100,400)：控制器 1 向右推 (+1, 0)
    fs1 = fc._process(_obs(p1_scr=(1100, 400), p2_scr=(750, 400)), now=1.0)
    assert fs1.status == "following_direct"
    assert mgr.joystick_move.call_args[0][0] == 1
    assert mgr.joystick_move.call_args[0][1] > 0.9

    # 模擬 F9 切換主控至 P2 → 立刻切為 P1 跟隨 P2（控制器 0）
    fc.switch_role(follow_role="p1_follows_p2", controller=0)
    # 舊控制器 1 的左搖桿應立刻歸零
    assert mgr.joystick_move.call_args[0][:3] == (1, 0.0, 0.0)

    # 下一幀執行 P1(1100,400) -> P2(750,400)：控制器 0 應向左推 (-1, 0)
    fs2 = fc._process(_obs(p1_scr=(1100, 400), p2_scr=(750, 400)), now=1.1)
    assert fs2.status == "following_direct"
    assert mgr.joystick_move.call_args[0][0] == 0
    assert mgr.joystick_move.call_args[0][1] < -0.9


def test_safe_behind_stance_positions_companion_behind_leader_heading() -> None:
    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.follow_role = "p2_follows_p1"
    fc.follow_stance = "safe_behind"
    fc.stance_offset_px = 200.0
    fc.stop_distance_px = 60.0
    fc.stick_smoothing_sec = 0.0

    # 領隊向右移動 (900,400) -> (1100,400)，建立向右行進朝向 (+1, 0)
    fc._process(_obs(p1_scr=(900, 400), p2_scr=(1090, 400)), now=1.0)
    fs = fc._process(_obs(p1_scr=(1100, 400), p2_scr=(1090, 400)), now=1.2)
    # 副手原本緊貼領隊右側 (1090,400)，安全錨點應在領隊身後約 (900,450)，故副手應向左退 (sx < -0.8)
    assert fs.status == "following_direct"
    sx, sy = mgr.joystick_move.call_args[0][1:3]
    assert sx < -0.8
    assert sy < 0.0  # 同時略向螢幕下方微偏側邊（stick y 負值）


def test_external_pause_zeroes_stick_and_never_kills_thread() -> None:
    import time

    mgr = MagicMock()
    fc = FollowController(mgr)
    fc.update_fps = 40.0
    fc.stick_smoothing_sec = 0.0

    # 預設不啟用失追自動停止（lost_timeout_sec == 0）
    assert fc.lost_timeout_sec == 0.0

    fake_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    fake_obs = _obs(p1_scr=(1100, 400), p2_scr=(750, 400))

    class _StubVision:
        def set_minimap_region(self, _r) -> None:
            pass

        def set_minimap_palette(self, _p) -> None:
            pass

        def attach(self) -> None:
            pass

        def detach(self) -> None:
            pass

        def get_latest(self):
            return fake_frame, fake_obs

    statuses: list[str] = []
    fc.shared_vision = _StubVision()  # type: ignore[assignment]
    fc.on_update = lambda st: statuses.append(st.status)
    fc.start(controller=1)
    try:
        # 模擬高頻按住巨集（每 30ms 切一次暫停／恢復），跟隨執行緒絕不可意外中止
        for _ in range(10):
            fc.set_external_pause(True, reason="paused_macro")
            assert fc.is_externally_paused is True
            assert mgr.joystick_move.call_args[0][:3] == (1, 0.0, 0.0)
            time.sleep(0.025)
            fc.set_external_pause(False)
            assert fc.is_externally_paused is False
            time.sleep(0.03)
        assert fc.is_running is True
        assert "paused_macro" in statuses
        assert "following_direct" in statuses
    finally:
        fc.stop(join=True)


def test_coop_dodge_direction_vector_and_intuitive_body_units() -> None:
    import math

    from ui.app_window import compute_dodge_stick_vector
    from ui.follow_page import format_screen_body_dist, format_wall_margin_body

    # 1. 搖桿在死區內 → None（不強制覆寫副手朝向）
    assert compute_dodge_stick_vector(0, 0) is None
    assert compute_dodge_stick_vector(2000, -1500) is None

    # 2. 主控往右上方 45° 推桿 → 回傳標準單位向量 (+0.707, +0.707)
    vec = compute_dodge_stick_vector(20000, 20000)
    assert vec is not None
    assert abs(vec[0] - math.sqrt(0.5)) < 1e-3
    assert abs(vec[1] - math.sqrt(0.5)) < 1e-3

    # 3. 1080p 直觀身位與畫面比例格式化
    assert format_screen_body_dist(130, with_tier=True) == "1.3 身位 (近距)"
    assert format_screen_body_dist(450, with_screen_pct=True) == "4.5 身位 (42%屏)"
    assert format_wall_margin_body(0) == "貼牆 (0)"
    assert "標準" in format_wall_margin_body(8) and "身位" in format_wall_margin_body(8)
