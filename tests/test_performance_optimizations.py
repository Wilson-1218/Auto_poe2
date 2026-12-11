"""效能優化項目（#1~#5）單元測試：SIMD/DXGI 截圖、向量化血盾、UI dirty-check、增量補崇高。"""

from __future__ import annotations

import numpy as np

from core.screen_capture import FastScreenCapture, mss_raw_to_bgr
from vision.vital_globe_detector import analyze_globe_in_frame


class _FakeMssRaw:
    def __init__(self, bgra: np.ndarray) -> None:
        self.height, self.width = bgra.shape[:2]
        self.bgra = bgra.tobytes()


def test_mss_raw_to_bgr_matches_legacy_slice() -> None:
    rng = np.random.default_rng(42)
    bgra = rng.integers(0, 256, size=(64, 96, 4), dtype=np.uint8)
    fast = mss_raw_to_bgr(_FakeMssRaw(bgra))
    legacy = np.ascontiguousarray(bgra[:, :, :3])
    assert fast.shape == (64, 96, 3)
    assert fast.flags["C_CONTIGUOUS"]
    assert np.array_equal(fast, legacy)


def test_fast_screen_capture_falls_back_gracefully_when_dxgi_fails(monkeypatch) -> None:
    fake_bgra = np.full((120, 160, 4), 77, dtype=np.uint8)

    class _FakeMss:
        def grab(self, _rect):
            return _FakeMssRaw(fake_bgra)

        def close(self) -> None:
            pass

    monkeypatch.setattr("core.screen_capture.mss.mss", lambda: _FakeMss())
    cap = FastScreenCapture(prefer_dxgi=True)
    # 模擬 DXGI 權限拒絕失敗
    cap._try_init_dxgi = lambda: False  # type: ignore[method-assign]
    frame = cap.grab({"left": 0, "top": 0, "width": 160, "height": 120})
    assert cap.backend_name == "mss-simd"
    assert frame.shape == (120, 160, 3)
    assert int(frame[0, 0, 0]) == 77
    cap.close()


def test_vectorized_es_arc_detection_accuracy() -> None:
    # 建立合成 1080p 畫面：P1 球體（cx=132, cy=956）畫上中央金線 + 紅色滿血 + 青藍滿護盾外弧
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    # 中央金色分隔線 (BGR: 金黃約 30, 180, 230)
    frame[866:1048, 130:135] = (30, 180, 230)
    # 左半圓滿血 (BGR: 鮮紅 20, 20, 220)
    frame[866:1048, 106:125] = (20, 20, 220)
    # 外圈左下護盾青藍弧 (180°..92°, 半徑 107px, BGR 青藍 230, 210, 40)
    for deg in range(92, 180):
        rad = np.deg2rad(deg)
        for rr in (105, 107, 109):
            px = int(round(132 + rr * np.cos(rad)))
            py = int(round(956 + rr * np.sin(rad)))
            frame[py - 1 : py + 2, px - 1 : px + 2] = (230, 210, 40)

    v = analyze_globe_in_frame(frame, player_index=0)
    assert v.hud_visible is True
    assert v.life_pct >= 95.0
    assert v.es_pct >= 90.0
    assert v.has_es is True
    assert v.is_ci_globe is False


def test_fast_screen_capture_defaults_to_safe_mss_simd(monkeypatch) -> None:
    fake_bgra = np.full((60, 80, 4), 42, dtype=np.uint8)

    class _FakeMss:
        def grab(self, _rect):
            return _FakeMssRaw(fake_bgra)

        def close(self) -> None:
            pass

    monkeypatch.setattr("core.screen_capture.mss.mss", lambda: _FakeMss())
    cap = FastScreenCapture()
    frame = cap.grab({"left": 0, "top": 0, "width": 80, "height": 60})
    assert cap.backend_name == "mss-simd"
    assert frame.shape == (60, 80, 3)
    cap.close()


def test_macro_slot_card_activate_and_play_against_real_engine(tmp_path) -> None:
    import json
    import time

    from PySide6.QtWidgets import QApplication

    from ui.macro_page import MacroSlotCard
    from ui.qt_utils import MainThreadDispatcher

    app = QApplication.instance() or QApplication([])
    dispatcher = MainThreadDispatcher()

    class _FakeGamepadManager:
        count = 2

        def press_button(self, idx: int, btn: str) -> None:
            pass

        def release_button(self, idx: int, btn: str) -> None:
            pass

        def set_left_joystick(self, idx: int, x: float, y: float) -> None:
            pass

        def set_right_joystick(self, idx: int, x: float, y: float) -> None:
            pass

        def set_left_trigger(self, idx: int, val: float) -> None:
            pass

        def set_right_trigger(self, idx: int, val: float) -> None:
            pass

        def reset_all(self, idx: int) -> None:
            pass

    script_file = tmp_path / "smoke.json"
    script_file.write_text(
        json.dumps(
            {
                "name": "煙霧巨集",
                "target": "companion",
                "trigger_mode": "toggle_loop",
                "follow_policy": "auto_yield",
                "actions": [
                    {"type": "button_press", "button": "RB", "duration_ms": 20},
                    {"type": "wait", "duration_ms": 50},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    slot = MacroSlotCard(
        slot_index=0,
        dispatcher=dispatcher,
        get_active_player=lambda: 0,
        on_remove=lambda _card: None,
        on_capture_start=lambda: None,
        on_capture_end=lambda: None,
    )
    slot.load_path(str(script_file))
    slot.set_target_override("p2")
    slot.activate(_FakeGamepadManager())  # type: ignore[arg-type]
    slot._on_play()
    app.processEvents()
    assert slot.is_running is True
    assert "失敗" not in slot._status_lbl.text()
    assert "錯誤" not in slot._status_lbl.text()
    time.sleep(0.05)
    app.processEvents()
    slot.stop()
    slot.deactivate()
    assert slot.is_running is False
