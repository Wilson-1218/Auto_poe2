"""
core/calibration_store.py
本機跨電腦／新賽季「可變數據」統一校準儲存層（config/machine_calibration.json）。

用途：
  - 將所有會隨「不同電腦解析度／DPI／UI 縮放／帳號倉庫順序／新賽季改版」變動的座標與區域，
    集中收斂於本機獨立的 config/machine_calibration.json（已被 .gitignore 忽略，不影響版控）。
  - core/grid_layout.py 會依檔案 mtime 自動快取並熱套用覆寫值；檔案不存在或未校準項目則無縫退回內建預設。
  - 可一鍵同步寫回 config/profiles.json（目標螢幕、倉庫 4 頁籤、小地圖擷取區域），換電腦 1 分鐘完成全部調校！
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from core.paths import app_base_dir

CALIBRATION_VERSION = 1


def default_calibration_path() -> Path:
    return app_base_dir() / "config" / "machine_calibration.json"


@dataclass(frozen=True)
class CalibrationItemSpec:
    """單一可校準項目的規格定義（供跨電腦快速校準精靈導引使用）。"""

    key: str
    group: str          # "stash_tabs" | "grids" | "ritual_btns" | "currency_omens" | "minimap"
    group_label: str
    title: str
    kind: str           # "point" | "grid_2pt" | "rect_2pt"
    default_value: Any  # point: (x, y) | grid/rect: {"left","top","width","height"}
    hint: str
    cols: int = 0
    rows: int = 0
    anchor: str = "left"


# 全部可變座標與區域清單（新電腦／新賽季一站式調校目錄）
CALIBRATION_ITEMS: list[CalibrationItemSpec] = [
    # 1. 倉庫 4 大釘選頁籤（每帳號順序幾乎不同）
    CalibrationItemSpec(
        key="stash_tab.currency",
        group="stash_tabs",
        group_label="📁 倉庫頁籤",
        title="通貨倉頁籤（Currency）",
        kind="point",
        default_value=(760, 102),
        hint="釘選倉庫右側清單（🔒），游標指到「通貨倉」頁籤名稱上按 F3",
    ),
    CalibrationItemSpec(
        key="stash_tab.waystone_map",
        group="stash_tabs",
        group_label="📁 倉庫頁籤",
        title="地圖倉頁籤（Waystone / Map）",
        kind="point",
        default_value=(760, 290),
        hint="游標指到右側清單「地圖／換界石專用倉」頁籤名稱上按 F3",
    ),
    CalibrationItemSpec(
        key="stash_tab.ritual",
        group="stash_tabs",
        group_label="📁 倉庫頁籤",
        title="祭祀預兆倉頁籤（Ritual）",
        kind="point",
        default_value=(760, 412),
        hint="游標指到右側清單「祭祀／預兆倉」頁籤名稱上按 F3",
    ),
    CalibrationItemSpec(
        key="stash_tab.waystone_folder",
        group="stash_tabs",
        group_label="📁 倉庫頁籤",
        title="換界石分類資料夾（WayStones）",
        kind="point",
        default_value=(760, 582),
        hint="游標指到右側清單「WayStones」資料夾名稱上按 F3",
    ),
    # 2. 兩點極速網格校準（適配不同螢幕比例／UI 縮放）
    CalibrationItemSpec(
        key="grid.inventory_12x5",
        group="grids",
        group_label="📐 網格兩點",
        title="右側玩家背包（12×5）",
        kind="grid_2pt",
        default_value={"left": 1271, "top": 590, "width": 632, "height": 263},
        hint="先指背包「左上第 1 格中心」按 F3 → 再指「右下最後 1 格中心」按 F3",
        cols=12,
        rows=5,
        anchor="right",
    ),
    CalibrationItemSpec(
        key="grid.ritual_12x10",
        group="grids",
        group_label="📐 網格兩點",
        title="祭祀恩賜之物（12×10）",
        kind="grid_2pt",
        default_value={"left": 306, "top": 266, "width": 632, "height": 527},
        hint="開啟祭祀視窗：先指「左上第 1 格中心」按 F3 → 再指「右下最後 1 格中心」按 F3",
        cols=12,
        rows=10,
    ),
    CalibrationItemSpec(
        key="grid.stash_folder_12x12",
        group="grids",
        group_label="📐 網格兩點",
        title="資料夾內倉庫（12×12）",
        kind="grid_2pt",
        default_value={"left": 16, "top": 160, "width": 632, "height": 632},
        hint="點開 WayStones 內任一子頁：先指「左上第 1 格」按 F3 → 再指「右下最後 1 格」按 F3",
        cols=12,
        rows=12,
    ),
    CalibrationItemSpec(
        key="grid.waystone_tab_12x8",
        group="grids",
        group_label="📐 網格兩點",
        title="換界石專用倉（12×8）",
        kind="grid_2pt",
        default_value={"left": 41, "top": 338, "width": 585, "height": 390},
        hint="切到地圖倉 T15：先指下方網格「左上第 1 格」按 F3 → 再指「右下最後 1 格」按 F3",
        cols=12,
        rows=8,
    ),
    # 3. 祭祀介面 3 大功能按鈕
    CalibrationItemSpec(
        key="ritual.reroll_btn",
        group="ritual_btns",
        group_label="🕯 祭祀按鈕",
        title="祭祀「重骰／刷新」按鈕",
        kind="point",
        default_value=(384, 222),
        hint="游標指到祭祀視窗上方「刷新恩賜（重骰）」按鈕中心按 F3",
    ),
    CalibrationItemSpec(
        key="ritual.defer_btn",
        group="ritual_btns",
        group_label="🕯 祭祀按鈕",
        title="祭祀右上「延後模式」按鈕",
        kind="point",
        default_value=(860, 222),
        hint="游標指到祭祀視窗右上角切換延後模式的按鈕中心按 F3",
    ),
    CalibrationItemSpec(
        key="ritual.bottom_btn",
        group="ritual_btns",
        group_label="🕯 祭祀按鈕",
        title="祭祀下方主鈕（暫緩道具／向王上貢）",
        kind="point",
        default_value=(624, 880),
        hint="游標指到祭祀視窗最下方中央確認按鈕中心按 F3",
    ),
    # 4. 通貨倉與祭祀倉核心槽位
    CalibrationItemSpec(
        key="currency.craft_slot",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="通貨倉「中央做裝格」",
        kind="point",
        default_value=(331, 445),
        hint="開啟通貨倉，游標指到中央放置裝備的大格中心按 F3",
    ),
    CalibrationItemSpec(
        key="currency.alchemy",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="通貨倉「點金石」",
        kind="point",
        default_value=(268, 178),
        hint="游標指到通貨倉「點金石」格子中心按 F3",
    ),
    CalibrationItemSpec(
        key="currency.exalted_1",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="通貨倉「崇高石（普通）」",
        kind="point",
        default_value=(63, 378),
        hint="游標指到通貨倉「崇高石」格子中心按 F3",
    ),
    CalibrationItemSpec(
        key="currency.chaos_1",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="通貨倉「混沌石（普通）」",
        kind="point",
        default_value=(63, 444),
        hint="游標指到通貨倉「混沌石」格子中心按 F3",
    ),
    CalibrationItemSpec(
        key="currency.vaal",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="通貨倉「瓦爾寶珠」",
        kind="point",
        default_value=(333, 178),
        hint="游標指到通貨倉「瓦爾寶珠」格子中心按 F3",
    ),
    CalibrationItemSpec(
        key="currency.regal_1",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="通貨倉「富豪石（普通）」",
        kind="point",
        default_value=(63, 311),
        hint="游標指到通貨倉「富豪石」格子中心按 F3",
    ),
    CalibrationItemSpec(
        key="currency.transmute_1",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="通貨倉「蛻變石（普通）」",
        kind="point",
        default_value=(63, 178),
        hint="游標指到通貨倉「蛻變石」格子中心按 F3",
    ),
    CalibrationItemSpec(
        key="currency.augment_1",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="通貨倉「增幅石（普通）」",
        kind="point",
        default_value=(63, 244),
        hint="游標指到通貨倉「增幅石」格子中心按 F3",
    ),
    CalibrationItemSpec(
        key="currency.annul",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="通貨倉「無效石」",
        kind="point",
        default_value=(398, 178),
        hint="游標指到通貨倉「無效石」格子中心按 F3",
    ),
    CalibrationItemSpec(
        key="ritual_omen.0",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="祭祀倉「混沌預兆格 #1」",
        kind="point",
        default_value=(344, 424),
        hint="開啟祭祀倉，游標指到混沌換界石預兆第 1 格中心按 F3",
    ),
    CalibrationItemSpec(
        key="ritual_omen.1",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="祭祀倉「混沌預兆格 #2」",
        kind="point",
        default_value=(406, 424),
        hint="游標指到混沌換界石預兆第 2 格中心按 F3",
    ),
    CalibrationItemSpec(
        key="ritual_omen.2",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="祭祀倉「混沌預兆格 #3」",
        kind="point",
        default_value=(468, 424),
        hint="游標指到混沌換界石預兆第 3 格中心按 F3",
    ),
    CalibrationItemSpec(
        key="ritual_omen.3",
        group="currency_omens",
        group_label="🔨 通貨與預兆",
        title="祭祀倉「混沌預兆格 #4」",
        kind="point",
        default_value=(530, 424),
        hint="游標指到混沌換界石預兆第 4 格中心按 F3",
    ),
    # 5. 自動跟隨小地圖擷取框
    CalibrationItemSpec(
        key="minimap_region",
        group="minimap",
        group_label="🧭 小地圖",
        title="右上角小地圖區域（兩點框選）",
        kind="rect_2pt",
        default_value={"left": 1590, "top": 20, "width": 310, "height": 270},
        hint="開啟右上小地圖：先指「左上角」按 F3 → 再指「右下角」按 F3",
        anchor="right",
    ),
]

CALIBRATION_SPEC_MAP: dict[str, CalibrationItemSpec] = {
    item.key: item for item in CALIBRATION_ITEMS
}

# 由預設 1080p 點位反查 point_key（讓現有 Bot 呼叫 scale_point_to_screen 時零改動自動吃本機校準！）
DEFAULT_POINT_TO_KEY: dict[tuple[int, int], str] = {
    tuple(item.default_value): item.key
    for item in CALIBRATION_ITEMS
    if item.kind == "point" and isinstance(item.default_value, tuple)
}

# mtime 快取，避免在熱迴圈中重複讀取磁碟
_cache_path: Path | None = None
_cache_mtime: float = -1.0
_cache_data: dict[str, Any] = {}


def empty_calibration_data() -> dict[str, Any]:
    return {
        "version": CALIBRATION_VERSION,
        "updated_at": "",
        "machine_note": "",
        "capture_monitor": "auto",
        "grids_1080": {},
        "points_1080": {},
        "minimap_region": None,
    }


def load_machine_calibration(
    path: Path | None = None, *, force_reload: bool = False
) -> dict[str, Any]:
    """讀取本機校準 JSON（自動以 mtime 快取；檔案不存在時回傳空校準結構）。"""
    global _cache_path, _cache_mtime, _cache_data
    target = path if path is not None else default_calibration_path()

    if not target.is_file():
        if path is None:
            _cache_path = target
            _cache_mtime = -1.0
            _cache_data = empty_calibration_data()
        return empty_calibration_data()

    try:
        st_mtime = target.stat().st_mtime
    except OSError:
        return empty_calibration_data()

    if (
        not force_reload
        and path is None
        and _cache_path == target
        and _cache_mtime == st_mtime
    ):
        return _cache_data

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raw = {}
    except Exception:
        raw = {}

    data = empty_calibration_data()
    data.update(raw)
    if not isinstance(data.get("grids_1080"), dict):
        data["grids_1080"] = {}
    if not isinstance(data.get("points_1080"), dict):
        data["points_1080"] = {}

    if path is None:
        _cache_path = target
        _cache_mtime = st_mtime
        _cache_data = data
    return data


def save_machine_calibration(
    data: dict[str, Any], path: Path | None = None
) -> Path:
    """以原子寫入 (.tmp → os.replace) 安全儲存本機校準檔並立即失效快取。"""
    global _cache_mtime
    target = path if path is not None else default_calibration_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    payload = empty_calibration_data()
    payload.update(data)
    payload["version"] = CALIBRATION_VERSION
    payload["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    os.replace(tmp, target)
    if path is None:
        _cache_mtime = -1.0
    return target


def invalidate_calibration_cache() -> None:
    global _cache_mtime
    _cache_mtime = -1.0


def compute_grid_1080_from_two_corners(
    tl_1080: tuple[int, int],
    br_1080: tuple[int, int],
    cols: int,
    rows: int,
) -> dict[str, int]:
    """由「左上第 1 格中心」與「右下最後 1 格中心」的 1080p 座標反推整面網格矩形。"""
    c = max(1, int(cols))
    r = max(1, int(rows))
    cw = abs(br_1080[0] - tl_1080[0]) / (c - 1) if c > 1 else 52.7
    ch = abs(br_1080[1] - tl_1080[1]) / (r - 1) if r > 1 else 52.7
    left = int(round(min(tl_1080[0], br_1080[0]) - 0.5 * cw))
    top = int(round(min(tl_1080[1], br_1080[1]) - 0.5 * ch))
    width = max(10, int(round(cw * c)))
    height = max(10, int(round(ch * r)))
    return {"left": left, "top": top, "width": width, "height": height}


def compute_rect_1080_from_two_corners(
    tl_1080: tuple[int, int],
    br_1080: tuple[int, int],
) -> dict[str, int]:
    """由左上與右下兩點 1080p 座標組裝矩形（供小地圖擷取區域使用）。"""
    x0, x1 = sorted((int(tl_1080[0]), int(br_1080[0])))
    y0, y1 = sorted((int(tl_1080[1]), int(br_1080[1])))
    return {
        "left": x0,
        "top": y0,
        "width": max(40, x1 - x0),
        "height": max(40, y1 - y0),
    }


def get_calibrated_grid_1080(
    grid_name: str, *, calib_path: Path | None = None
) -> dict[str, int] | None:
    """若本機已校準指定網格（如 'inventory_12x5'），回傳 {left, top, width, height}。"""
    data = load_machine_calibration(calib_path)
    grids = data.get("grids_1080") or {}
    val = grids.get(grid_name)
    if isinstance(val, dict) and all(k in val for k in ("left", "top", "width", "height")):
        return {
            "left": int(val["left"]),
            "top": int(val["top"]),
            "width": max(10, int(val["width"])),
            "height": max(10, int(val["height"])),
        }
    return None


def get_calibrated_point_1080(
    pt_1080: tuple[int, int],
    *,
    point_key: str | None = None,
    calib_path: Path | None = None,
) -> tuple[int, int]:
    """若本機已校準該點位（依顯式 point_key 或預設座標反查），回傳覆寫後的 1080p 座標。"""
    key = point_key or DEFAULT_POINT_TO_KEY.get((int(pt_1080[0]), int(pt_1080[1])))
    if not key:
        return pt_1080
    data = load_machine_calibration(calib_path)
    pts = data.get("points_1080") or {}
    val = pts.get(key)
    if isinstance(val, (list, tuple)) and len(val) >= 2:
        return (int(val[0]), int(val[1]))
    return pt_1080


def apply_calibration_to_profile(
    calib_data: dict[str, Any],
    *,
    profile_path: Path | None = None,
) -> list[str]:
    """將本機校準結果同步寫入 config/profiles.json（目標螢幕、倉庫 4 頁籤、小地圖區域）。"""
    from core.profile_manager import ProfileManager

    pm = ProfileManager(profile_path) if profile_path is not None else ProfileManager()
    pm.load()
    applied: list[str] = []

    mon = str(calib_data.get("capture_monitor") or "").strip()
    if mon:
        app_cfg = pm.get_app_settings()
        app_cfg["capture_monitor"] = mon
        pm.set_app_settings(app_cfg, persist=False)
        applied.append(f"擷取螢幕={mon}")

    pts = calib_data.get("points_1080") or {}
    ws_cfg = pm.get_waystone_settings()
    tabs = dict(ws_cfg.get("stash_tabs_1080") or {})
    tab_changed = False
    for short_k in ("currency", "waystone_map", "ritual", "waystone_folder"):
        val = pts.get(f"stash_tab.{short_k}")
        if isinstance(val, (list, tuple)) and len(val) >= 2:
            tabs[short_k] = [int(val[0]), int(val[1])]
            tab_changed = True
    if tab_changed:
        ws_cfg["stash_tabs_1080"] = tabs
        pm.set_waystone_settings(ws_cfg, persist=False)
        applied.append("倉庫 4 頁籤點位")

    mm = calib_data.get("minimap_region")
    if isinstance(mm, dict) and all(k in mm for k in ("left", "top", "width", "height")):
        fcfg = pm.get_follow_settings()
        fcfg["minimap_region"] = {
            "left": int(mm["left"]),
            "top": int(mm["top"]),
            "width": max(40, int(mm["width"])),
            "height": max(40, int(mm["height"])),
        }
        pm.set_follow_settings(fcfg, persist=False)
        applied.append("小地圖擷取區域")

    pm.save()
    return applied
