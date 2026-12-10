"""hotkey_spec 與 hotkey_validator 測試。"""

from __future__ import annotations

from core.hotkey_spec import normalize_hotkey_spec
from core.hotkey_validator import find_hotkey_conflicts
from core.profile_manager import ProfileManager


def test_normalize_pad_hotkey() -> None:
    assert normalize_hotkey_spec("pad:BTN_SOUTH") == "pad:BTN_SOUTH"


def test_hotkey_conflict_detection(tmp_path) -> None:
    path = tmp_path / "profiles.json"
    pm = ProfileManager(path=path)
    pm.load()
    pm.set_macro_hotkeys({"global_stop": "f9", "slot_0": "f9"})
    pm.set_follow_settings({"follow_hotkey": "f10"}, slot=0)
    conflicts = find_hotkey_conflicts(pm)
    assert any(c[2] == "f9" for c in conflicts)
