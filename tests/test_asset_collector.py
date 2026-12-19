"""新賽季素材快速收集核心與獨立小工具單元測試。"""

from __future__ import annotations

import json

import numpy as np

from core.asset_collector_core import (
    SeasonAssetSession,
    normalize_to_1080p,
    sample_pixel_colors,
)

_SAMPLE_WAYSTONE_TEXT = """物品種類: 換界石
稀有度: 稀有
刺骨 遺地
換界石（階級 15）
--------
物品等級: 81
--------
{ 前綴 "短暫的"(階層：1) }
怪物增加11(10-15)%攻擊、施放、移動速度
"""


def test_normalize_to_1080p_handles_1440p_and_multi_monitor_offset() -> None:
    rect = {"left": 1920, "top": 0, "width": 2560, "height": 1440}
    x1080, y1080, rx, ry = normalize_to_1080p(1920 + 1280, 720, rect)
    assert (x1080, y1080) == (960, 540)
    assert rx == 0.5 and ry == 0.5


def test_sample_pixel_colors_returns_exact_bgr_rgb_hsv() -> None:
    img = np.zeros((40, 40, 3), dtype=np.uint8)
    img[10, 20] = (0, 0, 255)  # 純紅 BGR
    bgr, rgb, hsv = sample_pixel_colors(img, 20, 10)
    assert bgr == [0, 0, 255]
    assert rgb == [255, 0, 0]
    assert hsv == [0, 255, 255]


def test_season_asset_session_saves_screenshot_point_item_and_manifest(tmp_path) -> None:
    sess = SeasonAssetSession(tmp_path / "season_pack_test")
    frame = np.full((1080, 1920, 3), (40, 120, 200), dtype=np.uint8)

    shot = sess.save_screenshot(frame, category="stash", tag="通貨倉測試")
    assert shot.path.is_file()
    assert shot.width == 1920 and shot.height == 1080

    pt = sess.record_point(
        frame,
        cursor_xy=(960, 540),
        capture_rect={"left": 0, "top": 0, "width": 1920, "height": 1080},
        category="stash",
        label="點金石中心",
    )
    assert pt.index == 1
    assert pt.norm_1080_xy == (960, 540)
    assert pt.rgb == [200, 120, 40]
    assert pt.crop_path.is_file()

    it1 = sess.record_item_text(_SAMPLE_WAYSTONE_TEXT, note="T15測試")
    assert it1.duplicate is False
    assert it1.index == 1
    assert it1.rarity == "rare"

    # 重複物品自動去重
    it2 = sess.record_item_text(_SAMPLE_WAYSTONE_TEXT, note="重複")
    assert it2.duplicate is True
    assert sess.counts == (1, 1, 1)

    pts_data = json.loads(sess.points_json_path.read_text(encoding="utf-8"))
    assert len(pts_data) == 1 and pts_data[0]["label"] == "點金石中心"

    manifest = sess.manifest_path.read_text(encoding="utf-8")
    assert "通貨倉測試" in manifest
    assert "點金石中心" in manifest
    assert "刺骨 遺地" in manifest


def test_asset_collector_window_smoke_offscreen(tmp_path) -> None:
    from PySide6.QtWidgets import QApplication

    from scripts.asset_collector import AssetCollectorWindow

    app = QApplication.instance() or QApplication([])
    win = AssetCollectorWindow(session_dir=tmp_path / "pack")
    win._hk_enable_cb.setChecked(False)
    win.show()
    app.processEvents()
    assert win.isVisible()
    assert win._preset_combo.count() >= 8
    win.close()
    app.processEvents()
