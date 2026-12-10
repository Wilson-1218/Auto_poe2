"""ProfileManager 單元測試。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.profile_manager import (
    PROFILE_VERSION,
    ProfileManager,
    macro_script_to_relative,
    resolve_macro_script_path,
)


@pytest.fixture
def tmp_profile(tmp_path: Path) -> ProfileManager:
    path = tmp_path / "profiles.json"
    pm = ProfileManager(path=path)
    pm.load()
    return pm


def test_default_profile_has_version(tmp_profile: ProfileManager) -> None:
    assert tmp_profile.data.get("version") == PROFILE_VERSION


def test_repair_adds_version(tmp_path: Path) -> None:
    path = tmp_path / "profiles.json"
    path.write_text(
        json.dumps({"controllers": [{"id": 0, "name": "C1", "bindings": []}]}),
        encoding="utf-8",
    )
    pm = ProfileManager(path=path)
    pm.load()
    assert pm.data.get("version") == PROFILE_VERSION
    assert len(pm.data["controllers"]) >= 2


def test_macro_script_relative_roundtrip(tmp_path: Path, monkeypatch) -> None:
    from core import profile_manager as pm_mod

    monkeypatch.setattr(pm_mod, "app_base_dir", lambda: tmp_path)
    script = tmp_path / "macros" / "test.json"
    script.parent.mkdir(parents=True)
    script.write_text("{}", encoding="utf-8")

    rel = macro_script_to_relative(script)
    assert rel.replace("\\", "/") == "macros/test.json"
    assert resolve_macro_script_path(rel) == script.resolve()


def test_set_macro_scripts_stores_relative(tmp_path: Path, monkeypatch) -> None:
    from core import profile_manager as pm_mod

    monkeypatch.setattr(pm_mod, "app_base_dir", lambda: tmp_path)
    pm = ProfileManager(path=tmp_path / "profiles.json")
    pm.load()
    script = tmp_path / "macros" / "a.json"
    script.parent.mkdir(parents=True)
    script.write_text("{}", encoding="utf-8")

    pm.set_macro_scripts({"slot_0": str(script)})
    raw = pm.get_macro_scripts_raw()
    assert raw["slot_0"].replace("\\", "/") == "macros/a.json"
    assert pm.get_macro_scripts()["slot_0"] == str(script.resolve())


def test_corrupt_profile_writes_bak(tmp_path: Path) -> None:
    path = tmp_path / "profiles.json"
    path.write_text("{not valid json", encoding="utf-8")
    pm = ProfileManager(path=path)
    pm.load()
    bak = path.with_suffix(".json.bak")
    assert bak.is_file()
    assert bak.read_text(encoding="utf-8") == "{not valid json"
    assert pm.data.get("version") == PROFILE_VERSION


def test_follow_default_hotkeys_differ() -> None:
    from core.profile_manager import FOLLOW_SLOT_COUNT

    assert FOLLOW_SLOT_COUNT == 1
    assert ProfileManager._FOLLOW_DEFAULTS["follow_hotkey"] == "f6"
    assert ProfileManager._FOLLOW_DEFAULTS["minimap_palette"] == "vanilla"


def test_macro_controllers_roundtrip(tmp_profile: ProfileManager) -> None:
    tmp_profile.set_macro_controllers({"slot_0": 1, "slot_1": 0})
    assert tmp_profile.get_macro_controllers() == {"slot_0": 1, "slot_1": 0}


def test_macro_targets_roundtrip(tmp_profile: ProfileManager) -> None:
    tmp_profile.set_macro_targets(
        {"slot_0": None, "slot_1": "both", "slot_2": "companion"}
    )
    assert tmp_profile.get_macro_targets() == {
        "slot_0": None,
        "slot_1": "both",
        "slot_2": "companion",
    }


def test_hardware_remarks_roundtrip_and_hotkey_merge(tmp_profile: ProfileManager) -> None:
    tmp_profile.set_hardware_remarks(
        [
            {"physical": "左背鍵 (L4)", "key": "F10", "note": "巨集 #1"},
            {"physical": "右背鍵 (R4)", "key": "f10", "note": "巨集 #1"},
            {"physical": "Home 左側鍵", "key": "F9", "note": "切換主控"},
        ]
    )
    remarks = tmp_profile.get_hardware_remarks()
    assert len(remarks) == 3
    assert remarks[0]["key"] == "f10"
    rmap = tmp_profile.get_hotkey_remark_map()
    assert rmap["f10"] == "左背鍵 (L4) / 右背鍵 (R4)"
    assert rmap["f9"] == "Home 左側鍵"


def test_survival_settings_roundtrip(tmp_profile: ProfileManager) -> None:
    cfg = tmp_profile.get_survival_settings()
    assert cfg["target_mode"] == "companion"
    assert cfg["flask_button"] == "D-PAD LEFT"
    cfg["monitor_mode"] = "es"
    cfg["es_threshold_pct"] = 50.0
    tmp_profile.set_survival_settings(cfg)
    assert tmp_profile.get_survival_settings()["monitor_mode"] == "es"
    assert tmp_profile.get_survival_settings()["es_threshold_pct"] == 50.0


def test_hud_settings_roundtrip(tmp_profile: ProfileManager) -> None:
    cfg = tmp_profile.get_hud_settings()
    assert cfg["compact"] is False
    cfg.update({"compact": True, "x": 120, "y": 48})
    tmp_profile.set_hud_settings(cfg)
    reloaded = tmp_profile.get_hud_settings()
    assert reloaded["compact"] is True
    assert reloaded["x"] == 120
    assert reloaded["y"] == 48


def test_app_settings_and_named_build_profiles(tmp_path: Path) -> None:
    pm = ProfileManager(path=tmp_path / "profiles.json")
    pm.load()
    acfg = pm.get_app_settings()
    assert acfg["only_when_game_focused"] is False
    acfg["coop_dodge_enabled"] = True
    acfg["coop_dodge_trigger_button"] = "B"
    pm.set_app_settings(acfg)
    assert pm.get_app_settings()["coop_dodge_enabled"] is True

    # 複製建立新流派設定檔並修改獨立設定
    boss_path = pm.create_profile_from_current("打王光環隊")
    assert boss_path.is_file()
    assert pm.current_profile_name() == "打王光環隊"
    pm.set_survival_settings({**pm.get_survival_settings(), "monitor_mode": "es"})

    # 切回預設配置：原預設檔不受影響
    pm.switch_profile(tmp_path / "profiles.json")
    assert pm.current_profile_name() == "預設配置"
    assert pm.get_survival_settings()["monitor_mode"] == "life"

    # 重建實例並切換到打王配置 -> restore_last_active_profile 應自動記住
    pm.switch_profile(boss_path)
    pm2 = ProfileManager(path=tmp_path / "profiles.json")
    pm2.restore_last_active_profile()
    pm2.load()
    assert pm2.current_profile_name() == "打王光環隊"
    assert pm2.get_survival_settings()["monitor_mode"] == "es"

    # 刪除自訂配置應切回預設並刪除檔案
    pm2.delete_named_profile(boss_path)
    assert not boss_path.exists()
    assert pm2.current_profile_name() == "預設配置"
