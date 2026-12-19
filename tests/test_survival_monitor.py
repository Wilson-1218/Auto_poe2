"""VitalGlobeDetector 與 SurvivalMonitor 單元測試。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest

from automation.survival_monitor import SurvivalMonitor
from core.constants import BUTTON_NAME_TO_CONST
from vision.vital_globe_detector import (
    GLOBE_Y_BOT,
    GLOBE_Y_TOP,
    P1_GLOBE_CX,
    P2_GLOBE_CX,
    PlayerVitals,
    analyze_globe_in_frame,
)


def _make_synthetic_1080p(
    *,
    p1_life_frac: float = 1.0,
    p1_ci_es_frac: float = 0.0,
    p2_life_frac: float = 1.0,
    p2_mana_frac: float = 1.0,
    draw_hud: bool = True,
) -> np.ndarray:
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    if not draw_hud:
        return img
    h_span = GLOBE_Y_BOT - GLOBE_Y_TOP + 1

    for cx, life_f, ci_f, mana_f in (
        (P1_GLOBE_CX, p1_life_frac, p1_ci_es_frac, 1.0),
        (P2_GLOBE_CX, p2_life_frac, 0.0, p2_mana_frac),
    ):
        # 金色中央分隔線 (BGR: 45, 160, 200 -> H≈22 gold)
        img[GLOBE_Y_TOP:GLOBE_Y_BOT + 1, cx - 2:cx + 3] = (45, 160, 200)
        # 左半圓液面 (紅血或青色 CI 護盾)
        if ci_f > 0:
            rows = int(round(h_span * ci_f))
            if rows > 0:
                img[GLOBE_Y_BOT - rows + 1:GLOBE_Y_BOT + 1, cx - 28:cx - 6] = (210, 195, 45)
        elif life_f > 0:
            rows = int(round(h_span * life_f))
            if rows > 0:
                img[GLOBE_Y_BOT - rows + 1:GLOBE_Y_BOT + 1, cx - 28:cx - 6] = (20, 25, 190)
        # 右半圓魔力藍
        mrows = int(round(h_span * mana_f))
        if mrows > 0:
            img[GLOBE_Y_BOT - mrows + 1:GLOBE_Y_BOT + 1, cx + 6:cx + 28] = (210, 110, 25)
    return img


def test_vital_globe_detector_measures_life_ci_es_mana_and_blackout() -> None:
    frame = _make_synthetic_1080p(p1_ci_es_frac=0.80, p2_life_frac=0.40, p2_mana_frac=0.25)
    v1 = analyze_globe_in_frame(frame, player_index=0)
    v2 = analyze_globe_in_frame(frame, player_index=1)

    assert v1.hud_visible and v1.is_ci_globe
    assert 75.0 <= v1.es_pct <= 85.0
    assert v2.hud_visible and not v2.is_ci_globe
    assert 35.0 <= v2.life_pct <= 45.0
    assert 20.0 <= v2.mana_pct <= 30.0

    # 過場黑畫面應判定 hud_visible=False
    black = _make_synthetic_1080p(draw_hud=False)
    vb = analyze_globe_in_frame(black, player_index=1)
    assert not vb.hud_visible


def test_survival_monitor_confirm_frames_cooldown_and_f9_companion_switch() -> None:
    mgr = MagicMock()
    active = [0]  # P1 主控 -> 監控副手 P2 (index 1)
    mon = SurvivalMonitor(mgr, get_active_player=lambda: active[0])
    mon.target_mode = "companion"
    mon.monitor_mode = "life"
    mon.life_threshold_pct = 55.0
    mon.flask_button = "D-PAD LEFT"
    mon.flask_cooldown_sec = 3.0
    mon.confirm_frames = 2
    mon.press_duration_sec = 0.0

    ok = PlayerVitals(95.0, 0.0, 90.0, False, False, True, 0.75)
    low = PlayerVitals(35.0, 0.0, 90.0, False, False, True, 0.75)

    # 第 1 幀低血：尚未達 confirm_frames=2，不喝水
    s1 = mon.evaluate_vitals(ok, low, now=10.0)
    assert s1.alert_active is True
    assert mgr.press_button.call_count == 0

    # 第 2 幀連續低血：觸發控制器 1 按 D-PAD LEFT
    s2 = mon.evaluate_vitals(ok, low, now=10.2)
    assert s2.life_triggers == 1
    mgr.press_button.assert_called_once_with(1, BUTTON_NAME_TO_CONST["D-PAD LEFT"])
    mgr.release_button.assert_called_once_with(1, BUTTON_NAME_TO_CONST["D-PAD LEFT"])

    # 冷卻中不重複觸發
    mon.evaluate_vitals(ok, low, now=11.0)
    mon.evaluate_vitals(ok, low, now=11.2)
    assert mgr.press_button.call_count == 1

    # F9 切換主控至 P2 -> 自動改監控 P1 (index 0)
    active[0] = 1
    mon.evaluate_vitals(low, ok, now=15.0)
    mon.evaluate_vitals(low, ok, now=15.2)
    assert mgr.press_button.call_count == 2
    assert mgr.press_button.call_args[0][0] == 0


def test_survival_monitor_ci_es_and_optional_mana_flask() -> None:
    mgr = MagicMock()
    mon = SurvivalMonitor(mgr, get_active_player=lambda: 0)
    mon.target_mode = "p1"
    mon.monitor_mode = "es"
    mon.es_threshold_pct = 50.0
    mon.confirm_frames = 1
    mon.flask_button = "B"
    mon.mana_enabled = True
    mon.mana_threshold_pct = 30.0
    mon.mana_button = "D-PAD RIGHT"
    mon.press_duration_sec = 0.0

    ci_low = PlayerVitals(0.0, 32.0, 20.0, True, True, True, 0.75)
    ok = PlayerVitals(100.0, 0.0, 100.0, False, False, True, 0.75)

    snap = mon.evaluate_vitals(ci_low, ok, now=20.0)
    assert snap.life_triggers == 1
    assert snap.mana_triggers == 1
    assert mgr.press_button.call_count == 2


@pytest.mark.skipif(
    not Path("User_remarks/screenshot_new1.png").is_file(),
    reason="本機實機截圖不在 CI repo 中",
)
def test_vital_globe_detector_real_1080p_poe2_screenshot() -> None:
    img = cv2.imread("User_remarks/screenshot_new1.png")
    v1 = analyze_globe_in_frame(img, player_index=0)
    v2 = analyze_globe_in_frame(img, player_index=1)
    assert v1.hud_visible and v1.is_ci_globe and v1.es_pct >= 90.0
    assert v2.hud_visible and not v2.is_ci_globe and v2.life_pct <= 10.0


def test_survival_monitor_ignores_stale_shared_vision_when_follow_stopped(monkeypatch) -> None:
    """跟隨停止後 SharedFollowVision 若停機或影格過期，SurvivalMonitor 必須退回即時截圖而非誤讀舊幀！"""
    from automation import survival_monitor as sm_mod

    full_frame = _make_synthetic_1080p(p1_life_frac=1.0, p2_life_frac=1.0, p2_mana_frac=1.0)
    stale_dead_frame = _make_synthetic_1080p(p1_life_frac=0.05, p2_life_frac=0.05, p2_mana_frac=0.05)

    class _StaleSV:
        is_active = False
        latest_timestamp = 0.0

        def get_latest(self, timeout: float = 0.05):
            return stale_dead_frame, None

    class _FakeRaw:
        def __init__(self, bgr: np.ndarray) -> None:
            self.height, self.width = bgr.shape[:2]
            bgra = cv2.cvtColor(bgr, cv2.COLOR_BGR2BGRA)
            self.bgra = bgra.tobytes()

    class _FakeSct:
        def grab(self, reg: dict[str, int]) -> _FakeRaw:
            l_x, t_y = reg["left"], reg["top"]
            crop = full_frame[t_y : t_y + reg["height"], l_x : l_x + reg["width"]]
            return _FakeRaw(crop)

    monkeypatch.setattr(
        sm_mod,
        "resolve_capture_rect",
        lambda *_a, **_k: {"left": 0, "top": 0, "width": 1920, "height": 1080},
    )
    mon = SurvivalMonitor(MagicMock(), get_active_player=lambda: 0)
    mon.shared_vision = _StaleSV()  # type: ignore[assignment]
    p1, p2 = mon._grab_both_vitals(_FakeSct())  # type: ignore[arg-type]
    assert p1.hud_visible and p1.life_pct >= 95.0
    assert p2.hud_visible and p2.life_pct >= 95.0


@pytest.mark.skipif(
    not Path("User_remarks/screenshot_new2.png").is_file(),
    reason="本機實機截圖不在 CI repo 中",
)
def test_vital_globe_detector_real_screenshot_new2() -> None:
    img = cv2.imdecode(np.fromfile("User_remarks/screenshot_new2.png", dtype=np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    v1 = analyze_globe_in_frame(img, player_index=0)
    v2 = analyze_globe_in_frame(img, player_index=1)
    assert v1.hud_visible and v1.life_pct >= 95.0 and v1.es_pct >= 90.0 and v1.mana_pct >= 88.0
    assert v2.hud_visible and v2.life_pct >= 95.0 and v2.es_pct >= 90.0 and v2.mana_pct >= 88.0
