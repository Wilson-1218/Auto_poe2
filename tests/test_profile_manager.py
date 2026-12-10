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
