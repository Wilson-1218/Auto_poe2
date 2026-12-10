"""跨電腦通用性（多解析度／超寬螢幕／多螢幕／中文路徑／環境體檢／HUD 夾限）單元測試。"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from core.display_utils import (
    MonitorInfo,
    adapt_minimap_region_for_frame,
    compute_globe_capture_regions,
    desktop_region_to_normalized_1080,
    normalize_frame_to_1080p_height,
    resolve_capture_rect,
)
from core.env_diagnostics import run_environment_diagnostics
from core.profile_manager import ProfileManager
from ui.mini_hud import clamp_point_to_rects
from vision.follow_types import (
    DEFAULT_MINIMAP_REGION,
    cv_imread,
    cv_imwrite,
    template_dir,
)
from vision.hybrid_tracker import HybridFollowVision
from vision.vital_globe_detector import (
    DEFAULT_SCREEN_H,
    DEFAULT_SCREEN_W,
    GLOBE_Y_BOT,
    GLOBE_Y_TOP,
    P1_GLOBE_CX,
    P2_GLOBE_CX,
    analyze_globe_in_frame,
    is_game_hud_visible,
)


def test_cv_unicode_path_roundtrip(tmp_path: Path) -> None:
    unicode_dir = tmp_path / "測試資料夾_中文 路徑"
    img_path = unicode_dir / "範本_P1.png"
    src = np.zeros((24, 32, 3), dtype=np.uint8)
    src[4:20, 6:26] = (40, 180, 240)

    assert cv_imwrite(img_path, src) is True
    assert img_path.is_file()

    loaded = cv_imread(img_path, cv2.IMREAD_COLOR)
    assert loaded is not None
    assert loaded.shape == src.shape
    assert np.array_equal(loaded, src)


def test_normalize_frame_to_1080p_height_various_resolutions() -> None:
    # 1080p 零拷貝快路徑
    f1080 = np.zeros((1080, 1920, 3), dtype=np.uint8)
    out, sc = normalize_frame_to_1080p_height(f1080)
    assert out is f1080
    assert sc == 1.0

    # 1440p (2K 16:9) -> 1920x1080
    f1440 = np.zeros((1440, 2560, 3), dtype=np.uint8)
    out1440, sc1440 = normalize_frame_to_1080p_height(f1440)
    assert out1440.shape == (1080, 1920, 3)
    assert abs(sc1440 - 0.75) < 1e-6

    # 4K (2160p 16:9) -> 1920x1080
    f4k = np.zeros((2160, 3840, 3), dtype=np.uint8)
    out4k, sc4k = normalize_frame_to_1080p_height(f4k)
    assert out4k.shape == (1080, 1920, 3)
    assert abs(sc4k - 0.5) < 1e-6

    # 21:9 超寬螢幕 (3440x1440) -> 等比例高度 1080，寬度 2580
    fuw = np.zeros((1440, 3440, 3), dtype=np.uint8)
    outuw, _ = normalize_frame_to_1080p_height(fuw)
    assert outuw.shape == (1080, 2580, 3)


def test_adapt_minimap_region_for_16x9_and_ultrawide() -> None:
    r1080 = adapt_minimap_region_for_frame(DEFAULT_MINIMAP_REGION, 1920, 1080)
    assert r1080 == DEFAULT_MINIMAP_REGION

    # 21:9 正規化後寬度 2580，右上小地圖應自動貼齊右緣 (2580 - 372 = 2208)
    ruw = adapt_minimap_region_for_frame(DEFAULT_MINIMAP_REGION, 2580, 1080)
    assert ruw == {"left": 2208, "top": 5, "width": 362, "height": 275}

    # 原始 1440p 未縮放畫面也應等比例放大且貼齊右緣
    r1440 = adapt_minimap_region_for_frame(DEFAULT_MINIMAP_REGION, 2560, 1440)
    assert r1440["left"] == 2560 - round(372 * (1440 / 1080))
    assert r1440["width"] == round(362 * (1440 / 1080))


def test_compute_globe_capture_regions_multi_monitor() -> None:
    # 標準 1080p 主螢幕
    p1, p2 = compute_globe_capture_regions(
        {"left": 0, "top": 0, "width": 1920, "height": 1080}
    )
    assert p1 == {"left": 0, "top": 820, "width": 260, "height": 260}
    assert p2 == {"left": 1660, "top": 820, "width": 260, "height": 260}

    # 位於左側負座標的 1440p 副螢幕
    p1_l, p2_l = compute_globe_capture_regions(
        {"left": -2560, "top": 0, "width": 2560, "height": 1440}
    )
    assert p1_l["left"] == -2560
    assert p2_l["left"] + p2_l["width"] == 0
    assert p1_l["height"] == round(260 * (1440 / 1080))
    assert p1_l["top"] + p1_l["height"] == 1440


def test_resolve_capture_rect_explicit_monitor() -> None:
    mons = [
        MonitorInfo(index=1, left=0, top=0, width=1920, height=1080, is_primary=True),
        MonitorInfo(index=2, left=1920, top=0, width=2560, height=1440, is_primary=False),
    ]
    assert resolve_capture_rect("monitor:2", monitors=mons) == {
        "left": 1920,
        "top": 0,
        "width": 2560,
        "height": 1440,
    }
    assert resolve_capture_rect("monitor:99", monitors=mons) == {
        "left": 0,
        "top": 0,
        "width": 1920,
        "height": 1080,
    }


def test_desktop_region_to_normalized_1080_second_monitor_1440p() -> None:
    scr = {"left": 1920, "top": 0, "width": 2560, "height": 1440}
    picked = {"left": 1920 + 2064, "top": 8, "width": 480, "height": 360}
    norm = desktop_region_to_normalized_1080(picked, scr)
    assert norm == {"left": 1548, "top": 6, "width": 360, "height": 270}


def _paint_synthetic_globe(
    frame: np.ndarray, *, player_index: int, life_pct: float, mana_pct: float
) -> None:
    """依 POE2 左／右緣對齊與高度縮放規律繪製合成血魔球（支援 1440p / 21:9）。"""
    h, w = frame.shape[:2]
    sy = h / float(DEFAULT_SCREEN_H)
    cx = (
        int(round(P1_GLOBE_CX * sy))
        if player_index == 0
        else w - int(round((DEFAULT_SCREEN_W - P2_GLOBE_CX) * sy))
    )
    y_top = int(round(GLOBE_Y_TOP * sy))
    y_bot = int(round(GLOBE_Y_BOT * sy))
    span = y_bot - y_top

    # 中央金色分隔線 (BGR 暖金 -> HSV H≈22, S≈180, V≈200)
    dx_div = max(2, int(round(3 * sy)))
    frame[y_top : y_bot + 1, cx - dx_div : cx + dx_div + 1] = (45, 150, 210)

    # 左半圓紅血 (BGR 純紅 -> HSV H≈0)
    life_h = int(round(span * (life_pct / 100.0)))
    lx0 = cx - int(round(30 * sy))
    lx1 = cx - int(round(6 * sy))
    if life_h > 0:
        frame[y_bot - life_h : y_bot + 1, lx0:lx1] = (30, 30, 210)

    # 右半圓藍魔 (BGR 亮藍 -> HSV H≈115)
    mana_h = int(round(span * (mana_pct / 100.0)))
    rx0 = cx + int(round(6 * sy))
    rx1 = cx + int(round(30 * sy))
    if mana_h > 0:
        frame[y_bot - mana_h : y_bot + 1, rx0:rx1] = (220, 80, 25)


def test_vital_globe_detector_1440p_and_ultrawide_21x9() -> None:
    for w, h in ((2560, 1440), (2560, 1080), (3440, 1440)):
        frame = np.zeros((h, w, 3), dtype=np.uint8)
        _paint_synthetic_globe(frame, player_index=0, life_pct=80.0, mana_pct=60.0)
        _paint_synthetic_globe(frame, player_index=1, life_pct=40.0, mana_pct=90.0)

        assert is_game_hud_visible(frame) is True
        v1 = analyze_globe_in_frame(frame, player_index=0)
        v2 = analyze_globe_in_frame(frame, player_index=1)
        assert v1.hud_visible is True
        assert v2.hud_visible is True
        assert abs(v1.life_pct - 80.0) < 6.0
        assert abs(v1.mana_pct - 60.0) < 6.0
        assert abs(v2.life_pct - 40.0) < 6.0
        assert abs(v2.mana_pct - 90.0) < 6.0


def test_hybrid_follow_vision_detects_on_upscaled_1440p_frame() -> None:
    td = template_dir()
    p1_scr = cv_imread(td / "screen_p1.png", cv2.IMREAD_COLOR)
    p2_scr = cv_imread(td / "screen_p2.png", cv2.IMREAD_COLOR)
    p1_mm = cv_imread(td / "minimap_p1.png", cv2.IMREAD_COLOR)
    p2_mm = cv_imread(td / "minimap_p2.png", cv2.IMREAD_COLOR)
    assert p1_scr is not None and p2_scr is not None
    assert p1_mm is not None and p2_mm is not None

    # 建構 1080p 合成畫面並放大成 2560x1440（模擬 2K 螢幕）
    base = np.full((1080, 1920, 3), 24, dtype=np.uint8)
    h1, w1 = p1_scr.shape[:2]
    h2, w2 = p2_scr.shape[:2]
    base[400 : 400 + h1, 800 : 800 + w1] = p1_scr
    base[520 : 520 + h2, 1020 : 1020 + w2] = p2_scr

    mm_l, mm_t = DEFAULT_MINIMAP_REGION["left"], DEFAULT_MINIMAP_REGION["top"]
    mh1, mw1 = p1_mm.shape[:2]
    mh2, mw2 = p2_mm.shape[:2]
    base[mm_t + 120 : mm_t + 120 + mh1, mm_l + 150 : mm_l + 150 + mw1] = p1_mm
    base[mm_t + 135 : mm_t + 135 + mh2, mm_l + 175 : mm_l + 175 + mw2] = p2_mm

    frame_1440p = cv2.resize(base, (2560, 1440), interpolation=cv2.INTER_LINEAR)
    vision = HybridFollowVision()
    obs = vision.analyze(frame_1440p, now=1.0)
    assert obs.source == "hybrid"
    assert obs.p1_screen is not None and obs.p2_screen is not None
    assert obs.p1_minimap is not None and obs.p2_minimap is not None


def test_clamp_point_to_rects_multi_monitor_and_unplugged() -> None:
    dual = [(0, 0, 1920, 1080), (-1920, 0, 1920, 1080)]
    # 位於左側副螢幕應保持原位
    assert clamp_point_to_rects(-1200, 120, 420, 36, dual) == (-1200, 120)

    # 拔除右側副螢幕後，落在 (2300, 80) 的舊座標應自動歸位至主螢幕安全區
    single = [(0, 0, 1920, 1080)]
    assert clamp_point_to_rects(2300, 80, 420, 36, single) == (28, 22)

    # 1366x728 小筆電邊緣夾限不超出螢幕
    laptop = [(0, 0, 1366, 728)]
    cx, cy = clamp_point_to_rects(1200, 710, 400, 36, laptop)
    assert 0 <= cx <= 1366 - 400
    assert 0 <= cy <= 728 - 36


def test_environment_diagnostics_structure() -> None:
    items = run_environment_diagnostics(probe_hardware=False)
    keys = {it.key for it in items}
    assert {"admin", "vigem", "display", "vision"}.issubset(keys)
    for it in items:
        assert it.status in ("ok", "warn", "error")
        assert it.title and it.detail


def test_fresh_profile_has_out_of_box_defaults(tmp_path: Path) -> None:
    pm = ProfileManager(path=tmp_path / "profiles.json")
    pm.load()
    hk = pm.get_macro_hotkeys()
    assert hk.get("global_stop") == "f12"
    assert hk.get("physical_route_toggle") == "f9"
    assert pm.get_app_settings().get("capture_monitor") == "auto"


def test_start_bat_is_ascii_with_crlf() -> None:
    bat_path = Path(__file__).resolve().parent.parent / "start.bat"
    raw = bat_path.read_bytes()
    raw.decode("ascii")  # 不可含非 ASCII 字元，避免 Big5/UTF-8 cmd.exe 語法錯亂
    assert b"\r\n" in raw
    assert b"\n" not in raw.replace(b"\r\n", b"")


def test_vigem_sha256_and_download_verification(tmp_path: Path, monkeypatch) -> None:
    import hashlib
    import io

    import pytest

    from core import vigem_installer as vi

    payload = b"fake-signed-vigembus-installer-binary" * 100
    good_hash = hashlib.sha256(payload).hexdigest()

    class _FakeResp:
        def __init__(self, data: bytes) -> None:
            self._bio = io.BytesIO(data)
            self.headers = {"Content-Length": str(len(data))}

        def read(self, n: int = -1) -> bytes:
            return self._bio.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    # 1. SHA-256 不符應拒絕並清除暫存 .part
    monkeypatch.setattr(vi.urllib.request, "urlopen", lambda req, timeout=45.0: _FakeResp(payload))
    dest_bad = tmp_path / "drivers" / "bad.exe"
    with pytest.raises(RuntimeError, match="SHA-256"):
        vi.download_vigem_installer(dest_bad, expected_sha256="0" * 64)
    assert not dest_bad.exists()
    assert not dest_bad.with_suffix(".exe.part").exists()

    # 2. SHA-256 相符應成功下載並回報進度
    progress_calls: list[tuple[int, int]] = []
    dest_ok = tmp_path / "drivers" / vi.VIGEM_FILENAME
    out = vi.download_vigem_installer(
        dest_ok,
        expected_sha256=good_hash,
        on_progress=lambda d, t: progress_calls.append((d, t)),
    )
    assert out == dest_ok and dest_ok.is_file()
    assert progress_calls and progress_calls[-1] == (len(payload), len(payload))
    assert vi.verify_installer_sha256(dest_ok, expected=good_hash) is True


def test_install_vigembus_offline_success_reboot_and_cancel(tmp_path: Path, monkeypatch) -> None:
    from core import vigem_installer as vi

    fake_exe = tmp_path / vi.VIGEM_FILENAME
    fake_exe.write_bytes(b"stub")
    monkeypatch.setattr(vi, "find_local_installer", lambda require_sha256=True: fake_exe)

    # 成功且服務立即就緒
    monkeypatch.setattr(vi, "launch_elevated_installer", lambda p, silent=True: (True, 0, "ok"))
    monkeypatch.setattr(vi, "check_vigembus_service", lambda: ("ok", "running", ""))
    res = vi.install_vigembus()
    assert res.ok is True and res.needs_reboot is False and res.service_status == "ok"

    # MSI 3010 需要重開機
    monkeypatch.setattr(vi, "launch_elevated_installer", lambda p, silent=True: (True, 3010, "reboot"))
    res_rb = vi.install_vigembus()
    assert res_rb.ok is True and res_rb.needs_reboot is True

    # 使用者取消 UAC (1223)
    monkeypatch.setattr(vi, "launch_elevated_installer", lambda p, silent=True: (False, 1223, "cancelled"))
    monkeypatch.setattr(vi, "check_vigembus_service", lambda: ("error", "missing", ""))
    res_c = vi.install_vigembus()
    assert res_c.ok is False and res_c.cancelled is True


def test_build_restart_command_and_initial_page_parsing(tmp_path: Path) -> None:
    from main import _parse_initial_page
    from ui.app_window import build_restart_command

    cmd_dev = build_restart_command(
        executable="pythonw.exe", frozen=False, base_dir=tmp_path, page="ritual"
    )
    assert cmd_dev == ["pythonw.exe", str(tmp_path / "main.py"), "--page", "ritual"]

    cmd_exe = build_restart_command(
        executable="Auto_POE2.exe", frozen=True, page="settings"
    )
    assert cmd_exe == ["Auto_POE2.exe", "--page", "settings"]

    assert _parse_initial_page(["main.py", "--page", "ritual"]) == "ritual"
    assert _parse_initial_page(["main.py", "--page=follow"]) == "follow"
    assert _parse_initial_page(["main.py"]) is None


