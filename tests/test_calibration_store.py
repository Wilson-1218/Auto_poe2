"""跨電腦本機校準儲存層（machine_calibration.json）與 grid_layout 熱覆寫單元測試。"""

from __future__ import annotations

from core.calibration_store import (
    CALIBRATION_ITEMS,
    apply_calibration_to_profile,
    compute_grid_1080_from_two_corners,
    compute_rect_1080_from_two_corners,
    empty_calibration_data,
    get_calibrated_grid_1080,
    get_calibrated_point_1080,
    invalidate_calibration_cache,
    load_machine_calibration,
    save_machine_calibration,
)
from core.grid_layout import (
    CURRENCY_TAB_SLOTS_1080,
    INVENTORY_GRID_1080,
    RITUAL_REROLL_BTN_1080,
    scale_grid_to_screen,
    scale_point_to_screen,
)
from core.profile_manager import ProfileManager


def test_two_corner_grid_and_rect_math() -> None:
    # 模擬 12x5 網格，每格 50x50，左上第 1 格中心 (1025, 625)，右下第 12x5 格中心 (1575, 825)
    g = compute_grid_1080_from_two_corners((1025, 625), (1575, 825), cols=12, rows=5)
    assert g == {"left": 1000, "top": 600, "width": 600, "height": 250}

    r = compute_rect_1080_from_two_corners((1890, 290), (1600, 20))
    assert r == {"left": 1600, "top": 20, "width": 290, "height": 270}


def test_save_load_and_grid_layout_override(tmp_path, monkeypatch) -> None:
    calib_file = tmp_path / "machine_calibration.json"
    monkeypatch.setattr("core.calibration_store.default_calibration_path", lambda: calib_file)
    invalidate_calibration_cache()

    # 尚未建立校準檔前應完全維持內建預設值
    screen = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    assert scale_point_to_screen(RITUAL_REROLL_BTN_1080, screen) == RITUAL_REROLL_BTN_1080
    assert get_calibrated_grid_1080("inventory_12x5") is None

    data = empty_calibration_data()
    data["points_1080"]["ritual.reroll_btn"] = [410, 235]
    data["points_1080"]["currency.alchemy"] = [280, 190]
    data["grids_1080"]["inventory_12x5"] = {
        "left": 1200,
        "top": 580,
        "width": 640,
        "height": 260,
    }
    save_machine_calibration(data)

    loaded = load_machine_calibration()
    assert loaded["points_1080"]["ritual.reroll_btn"] == [410, 235]
    assert get_calibrated_point_1080(RITUAL_REROLL_BTN_1080) == (410, 235)
    assert get_calibrated_point_1080(CURRENCY_TAB_SLOTS_1080["alchemy"]) == (280, 190)

    # scale_point_to_screen 與 scale_grid_to_screen 自動吃到覆寫並依解析度縮放
    assert scale_point_to_screen(RITUAL_REROLL_BTN_1080, screen) == (410, 235)
    rect_1440 = {"left": 0, "top": 0, "width": 2560, "height": 1440}
    scaled_pt = scale_point_to_screen(RITUAL_REROLL_BTN_1080, rect_1440)
    assert scaled_pt == (round(410 * 1440 / 1080), round(235 * 1440 / 1080))

    grid = scale_grid_to_screen(INVENTORY_GRID_1080, screen)
    assert int(round(grid.width)) == 640
    assert int(round(grid.top)) == 580
    invalidate_calibration_cache()


def test_apply_calibration_to_profile_syncs_all_sections(tmp_path) -> None:
    prof_file = tmp_path / "profiles.json"
    data = empty_calibration_data()
    data["capture_monitor"] = "monitor_2"
    data["points_1080"]["stash_tab.currency"] = [777, 111]
    data["points_1080"]["stash_tab.waystone_folder"] = [777, 600]
    data["minimap_region"] = {"left": 1600, "top": 30, "width": 300, "height": 260}

    applied = apply_calibration_to_profile(data, profile_path=prof_file)
    assert len(applied) == 3

    pm = ProfileManager(prof_file)
    pm.load()
    assert pm.get_app_settings()["capture_monitor"] == "monitor_2"
    assert pm.get_waystone_settings()["stash_tabs_1080"]["currency"] == [777, 111]
    assert pm.get_waystone_settings()["stash_tabs_1080"]["waystone_folder"] == [777, 600]
    assert pm.get_follow_settings()["minimap_region"]["left"] == 1600


def test_calibration_wizard_tab_in_asset_collector(tmp_path, monkeypatch) -> None:
    from PySide6.QtWidgets import QApplication

    from scripts.asset_collector import AssetCollectorWindow

    app = QApplication.instance() or QApplication([])
    calib_file = tmp_path / "machine_calibration.json"
    win = AssetCollectorWindow(session_dir=tmp_path / "pack", calib_path=calib_file)
    win._hk_enable_cb.setChecked(False)
    win.show()
    app.processEvents()

    assert win._tabs.count() == 2
    assert win._calib_table.rowCount() == len(CALIBRATION_ITEMS)

    # 模擬單點校準（第一列 stash_tab.currency）
    monkeypatch.setattr("scripts.asset_collector.get_cursor_pos", lambda: (755, 108))
    monkeypatch.setattr(
        "scripts.asset_collector.resolve_capture_rect",
        lambda *_a, **_kw: {"left": 0, "top": 0, "width": 1920, "height": 1080},
    )
    win._calib_auto_next_cb.setChecked(False)
    win._calib_table.selectRow(0)
    win._calib_table.setCurrentCell(0, 0)
    win.action_calibrate_selected()
    assert win._calib_data["points_1080"]["stash_tab.currency"] == [755, 108]

    win.close()
    app.processEvents()
