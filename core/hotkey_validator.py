"""熱鍵衝突檢查（跨巨集／跟隨／全局停止）。"""

from __future__ import annotations

from core.hotkey_spec import normalize_hotkey_spec
from core.profile_manager import FOLLOW_SLOT_COUNT, ProfileManager


def _norm(spec: str | None) -> str | None:
    if not spec:
        return None
    return normalize_hotkey_spec(str(spec)) or str(spec).lower()


def collect_registered_hotkeys(pm: ProfileManager) -> dict[str, str]:
    """收集所有已設定的熱鍵：label -> normalized spec。"""
    out: dict[str, str] = {}
    macro = pm.get_macro_hotkeys()
    if macro.get("global_stop"):
        out["global_stop"] = _norm(macro["global_stop"]) or ""
    if macro.get("physical_route_toggle"):
        out["physical_route_toggle"] = _norm(macro["physical_route_toggle"]) or ""
    if macro.get("companion_interact"):
        out["companion_interact"] = _norm(macro["companion_interact"]) or ""
    for key, val in macro.items():
        if key.startswith("slot_") and val:
            out[f"macro_{key}"] = _norm(val) or ""
    for slot in range(FOLLOW_SLOT_COUNT):
        fs = pm.get_follow_settings(slot)
        hk = fs.get("follow_hotkey")
        if hk:
            out[f"follow_{slot}"] = _norm(hk) or ""
    rit_hk = pm.get_ritual_settings().get("ritual_hotkey")
    if rit_hk:
        out["ritual"] = _norm(rit_hk) or ""
    craft_hk = pm.get_craft_settings().get("craft_hotkey")
    if craft_hk:
        out["craft"] = _norm(craft_hk) or ""
    ws_hk = pm.get_waystone_settings().get("waystone_hotkey")
    if ws_hk:
        out["waystone"] = _norm(ws_hk) or ""
    ss_hk = pm.get_stash_sorter_settings().get("stash_sorter_hotkey")
    if ss_hk:
        out["stash_sorter"] = _norm(ss_hk) or ""
    return out


def find_hotkey_conflicts(pm: ProfileManager) -> list[tuple[str, str, str]]:
    """
    回傳衝突清單：(label_a, label_b, normalized_spec)。
    """
    mapping = collect_registered_hotkeys(pm)
    by_spec: dict[str, list[str]] = {}
    for label, spec in mapping.items():
        if not spec:
            continue
        by_spec.setdefault(spec, []).append(label)
    conflicts: list[tuple[str, str, str]] = []
    for spec, labels in by_spec.items():
        if len(labels) < 2:
            continue
        for i in range(len(labels)):
            for j in range(i + 1, len(labels)):
                conflicts.append((labels[i], labels[j], spec))
    return conflicts
