"""
設定檔管理器 (Profile Manager)

負責讀取與寫入 config/profiles.json，儲存各控制器的按鍵映射。
首次執行若檔案不存在，會自動建立含有預設映射的設定檔。
"""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

from core.paths import app_base_dir

logger = logging.getLogger(__name__)

CONFIG_DIR = app_base_dir() / "config"
PROFILES_PATH = CONFIG_DIR / "profiles.json"
BUILDS_DIR = CONFIG_DIR / "builds"
ACTIVE_PROFILE_META_PATH = CONFIG_DIR / "active_profile.json"
DEFAULT_PROFILE_NAME = "預設配置"

CONTROLLER_COUNT = 2
FOLLOW_SLOT_COUNT = 1
PROFILE_VERSION = 1

# 程式內建的預設映射（僅在 profiles.json 不存在時使用）
_DEFAULT_PROFILE: dict = {
    "version": PROFILE_VERSION,
    "controllers": [
        {
            "id": 0,
            "name": "Controller 1",
            "bindings": [
                {"key": "w",     "button": "D-PAD UP"},
                {"key": "s",     "button": "D-PAD DOWN"},
                {"key": "space", "button": "A"},
            ],
            # Switch Pro Controller 完整預設映射（透過 Steam / BetterJoy XInput 包裝）
            # Switch B(底)→A, A(右)→B, Y(左)→X, X(頂)→Y
            "physical_bindings": [
                {"physical_button": "BTN_SOUTH",  "button": "A"},
                {"physical_button": "BTN_EAST",   "button": "B"},
                {"physical_button": "BTN_WEST",   "button": "X"},
                {"physical_button": "BTN_NORTH",  "button": "Y"},
                {"physical_button": "BTN_TL",     "button": "LB"},
                {"physical_button": "BTN_TR",     "button": "RB"},
                {"physical_button": "BTN_SELECT", "button": "BACK"},
                {"physical_button": "BTN_START",  "button": "START"},
                {"physical_button": "BTN_THUMBL", "button": "L3"},
                {"physical_button": "BTN_THUMBR", "button": "R3"},
                {"physical_button": "DPAD_UP",    "button": "D-PAD UP"},
                {"physical_button": "DPAD_DOWN",  "button": "D-PAD DOWN"},
                {"physical_button": "DPAD_LEFT",  "button": "D-PAD LEFT"},
                {"physical_button": "DPAD_RIGHT", "button": "D-PAD RIGHT"},
            ],
        },
        {
            "id": 1,
            "name": "Controller 2",
            "bindings": [
                # 方向鍵 → 左搖桿（供自動跟隨 / 手動移動使用）
                {"key": "up",    "button": "LS UP"},
                {"key": "down",  "button": "LS DOWN"},
                {"key": "left",  "button": "LS LEFT"},
                {"key": "right", "button": "LS RIGHT"},
                # 數字鍵盤 1/2 → A/B
                {"key": "num 1", "button": "A"},
                {"key": "num 2", "button": "B"},
            ],
            "physical_bindings": [],
        },
    ],
    "macro_hotkeys": {
        "global_stop": "f12",
        "physical_route_toggle": "f9",
    },
}


def _deep_copy(obj: dict) -> dict:
    """透過 JSON 往返實現簡單深拷貝，避免意外修改預設值。"""
    return json.loads(json.dumps(obj))


def macro_script_to_relative(path: str | Path) -> str:
    """將巨集腳本路徑轉為相對於 app_base_dir() 的字串（無法相對時保留原路徑）。"""
    p = Path(path).resolve()
    base = app_base_dir().resolve()
    try:
        return str(p.relative_to(base)).replace("\\", "/")
    except ValueError:
        return str(p).replace("\\", "/")


def resolve_macro_script_path(stored: str) -> Path:
    """從設定檔中的路徑（相對或絕對）解析為絕對 Path。"""
    p = Path(stored)
    if p.is_absolute():
        return p
    return (app_base_dir() / p).resolve()


class ProfileManager:
    """
    管理 profiles.json 的讀寫。

    使用方式：
        pm = ProfileManager()
        pm.load()                              # 讀取（或建立）設定檔
        bindings = pm.get_bindings(0)          # 取得 Controller 1 的綁定
        pm.set_bindings(0, new_bindings)       # 更新並立即存檔
    """

    def __init__(self, path: Path = PROFILES_PATH) -> None:
        self.path = path
        self._data: dict | None = None

    def load(self) -> dict:
        """
        讀取設定檔。若不存在則寫入預設值後返回。

        Returns:
            設定資料 dict。
        """
        if not self.path.exists():
            self._data = _deep_copy(_DEFAULT_PROFILE)
            self.save()
            logger.info("已建立預設設定檔：%s", self.path)
        else:
            try:
                with open(self.path, encoding="utf-8") as f:
                    self._data = json.load(f)
                self._validate_and_repair()
            except (json.JSONDecodeError, KeyError, TypeError) as e:
                bak = self.path.with_suffix(self.path.suffix + ".bak")
                try:
                    shutil.copy2(self.path, bak)
                    logger.warning(
                        "設定檔解析失敗（%s），已備份至 %s，使用預設值並覆寫。",
                        e,
                        bak,
                    )
                except OSError as copy_err:
                    logger.warning(
                        "設定檔解析失敗（%s），備份失敗（%s），使用預設值並覆寫。",
                        e,
                        copy_err,
                    )
                self._data = _deep_copy(_DEFAULT_PROFILE)
                self.save()

        return self._data

    def save(self) -> None:
        """將目前資料寫回 JSON 檔案（自動建立目錄）。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2, ensure_ascii=False)

    def reload_from_disk(self) -> dict:
        """丟棄記憶體快取並從檔案重新讀取（若檔案不存在則建立預設）。"""
        self._data = None
        return self.load()

    def export_to_path(self, path: Path) -> None:
        """將目前記憶體中的完整設定寫入指定路徑（備份／分享用）。"""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2, ensure_ascii=False)

    def import_from_path(self, path: Path) -> None:
        """從指定 JSON 讀入並覆寫為主設定檔（寫回預設路徑）。"""
        path = Path(path)
        with open(path, encoding="utf-8") as f:
            self._data = json.load(f)
        self._validate_and_repair()
        self.save()

    @property
    def data(self) -> dict:
        """懶載入：首次存取時自動呼叫 load()。"""
        if self._data is None:
            self.load()
        return self._data

    def get_bindings(self, controller_index: int) -> list[dict]:
        """
        取得指定控制器的綁定清單。

        Args:
            controller_index: 控制器索引 (0-based)。

        Returns:
            綁定清單，每項格式為 {"key": str, "button": str}。
        """
        return self.data["controllers"][controller_index]["bindings"]

    def set_bindings(self, controller_index: int, bindings: list[dict]) -> None:
        """
        更新指定控制器的綁定清單，並立即存檔。

        Args:
            controller_index: 控制器索引 (0-based)。
            bindings: 新的綁定清單。
        """
        self.data["controllers"][controller_index]["bindings"] = bindings
        self.save()
        logger.info(
            f"[ProfileManager] Controller {controller_index + 1} "
            f"綁定已儲存（共 {len(bindings)} 條）。"
        )

    def get_physical_bindings(self, controller_index: int) -> list[dict]:
        """
        取得指定控制器的實體手把映射清單。

        Returns:
            清單每項格式為 {"physical_button": str, "button": str}。
        """
        return self.data["controllers"][controller_index].setdefault(
            "physical_bindings", []
        )

    def set_physical_bindings(
        self, controller_index: int, bindings: list[dict]
    ) -> None:
        """更新實體手把映射清單並立即存檔。"""
        self.data["controllers"][controller_index]["physical_bindings"] = bindings
        self.save()
        logger.info(
            f"[ProfileManager] Controller {controller_index + 1} "
            f"實體映射已儲存（共 {len(bindings)} 條）。"
        )

    def get_macro_hotkeys(self) -> dict:
        """
        取得巨集與全域控制熱鍵設定。

        回傳格式：
            {
              "global_stop": "f12",          # 全局停止巨集鍵（可為 None）
              "physical_route_toggle": "f9", # 切換主控 P1↔P2（同時切換跟隨方向）
              "slot_0": "f1",                # 槽位 0 的觸發鍵
              "slot_1": "f2",                # 槽位 1 的觸發鍵
              ...
            }
        """
        return self.data.setdefault("macro_hotkeys", {})

    def set_macro_hotkeys(self, hotkeys: dict) -> None:
        """更新巨集熱鍵設定並立即存檔。"""
        self.data["macro_hotkeys"] = hotkeys
        self.save()

    def get_macro_scripts(self) -> dict:
        """
        取得各巨集槽位上次載入的腳本路徑（JSON 內為相對路徑優先）。

        回傳值為**解析後的絕對路徑字串**，供執行期載入使用。
        """
        raw = self.data.setdefault("macro_scripts", {})
        resolved: dict = {}
        for key, val in raw.items():
            if val:
                resolved[key] = str(resolve_macro_script_path(str(val)))
        return resolved

    def get_macro_scripts_raw(self) -> dict:
        """取得 macro_scripts 原始儲存值（未 resolve）。"""
        return dict(self.data.setdefault("macro_scripts", {}))

    def set_macro_scripts(self, scripts: dict) -> None:
        """更新巨集腳本路徑並立即存檔（路徑正規化為相對路徑）。"""
        stored: dict = {}
        for key, val in scripts.items():
            if val:
                stored[key] = macro_script_to_relative(val)
            else:
                stored[key] = val
        self.data["macro_scripts"] = stored
        self.save()

    def get_macro_controllers(self) -> dict[str, int]:
        """取得各巨集槽位的目標控制器索引（slot_0 -> 0/1）。"""
        raw = self.data.setdefault("macro_controllers", {})
        out: dict[str, int] = {}
        for k, v in raw.items():
            try:
                ci = int(v)
                if 0 <= ci < CONTROLLER_COUNT:
                    out[str(k)] = ci
            except (TypeError, ValueError):
                continue
        return out

    def set_macro_controllers(self, controllers: dict[str, int]) -> None:
        """更新各巨集槽位的目標控制器索引並存檔（舊版相容欄位）。"""
        self.data["macro_controllers"] = {
            str(k): int(v) for k, v in controllers.items()
        }
        self.save()

    def get_macro_targets(self) -> dict[str, str | None]:
        """取得各巨集槽位的目標覆寫（slot_0 -> None|'p1'|'p2'|'both'|'active'|'companion'）。"""
        valid = {"p1", "p2", "both", "active", "companion"}
        raw = self.data.setdefault("macro_targets", {})
        out: dict[str, str | None] = {}
        for k, v in raw.items():
            if v is None:
                out[str(k)] = None
            elif isinstance(v, str) and v.strip().lower() in valid:
                out[str(k)] = v.strip().lower()
        return out

    def set_macro_targets(self, targets: dict[str, str | None]) -> None:
        """更新各巨集槽位的目標覆寫並立即存檔。"""
        clean: dict[str, str | None] = {}
        for k, v in targets.items():
            clean[str(k)] = str(v).strip().lower() if v else None
        self.data["macro_targets"] = clean
        self.save()

    def get_hardware_remarks(self) -> list[dict[str, str]]:
        """
        取得實體手把外鍵備忘清單（記錄原廠軟體映射至鍵盤的背鍵／特殊鍵）。

        每筆格式：{"physical": str, "key": str, "note": str}
        """
        raw = self.data.setdefault("hardware_remarks", [])
        if not isinstance(raw, list):
            return []
        out: list[dict[str, str]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            phys = str(item.get("physical", "")).strip()
            key = str(item.get("key", "")).strip().lower()
            note = str(item.get("note", "")).strip()
            if phys or key or note:
                out.append({"physical": phys, "key": key, "note": note})
        return out

    def set_hardware_remarks(self, remarks: list[dict[str, str]]) -> None:
        """更新實體手把外鍵備忘清單並立即存檔。"""
        clean: list[dict[str, str]] = []
        for item in remarks:
            if not isinstance(item, dict):
                continue
            phys = str(item.get("physical", "")).strip()
            key = str(item.get("key", "")).strip().lower()
            note = str(item.get("note", "")).strip()
            if phys or key or note:
                clean.append({"physical": phys, "key": key, "note": note})
        self.data["hardware_remarks"] = clean
        self.save()

    def get_hotkey_remark_map(self) -> dict[str, str]:
        """
        以正規化鍵盤熱鍵字串（如 'f9', 'f10'）為鍵，彙整對應的實體手把按鍵名稱。
        若多個實體鍵對應到同一鍵盤鍵（例如左背鍵與右背鍵皆為 f10），自動以 ' / ' 合併。
        """
        grouped: dict[str, list[str]] = {}
        for item in self.get_hardware_remarks():
            k = item["key"].strip().lower()
            label = item["physical"] or item["note"]
            if not k or not label:
                continue
            bucket = grouped.setdefault(k, [])
            if label not in bucket:
                bucket.append(label)
        return {k: " / ".join(v) for k, v in grouped.items()}

    # ── 自動跟隨設定（v2：零改檔雙訊號混合架構）──────────────────────────

    _FOLLOW_DEFAULTS: dict = {
        # 單槽統一跟隨設定（角色方向由目前主控 P1/P2 自動決定）
        "follow_role": "p2_follows_p1",        # 執行期由主控角色動態覆寫
        "controller": 1,                       # 執行期由主控角色動態覆寫
        "stop_distance_px": 130.0,             # 1080p 螢幕等效停步距離（px）
        "resume_hysteresis_px": 65.0,          # 到點後需拉開至此距離才重新移動
        "follow_update_fps": 12.0,             # 跟隨主迴圈刷新率（Hz）
        "stick_magnitude": 1.0,                # 0.1 ~ 1.0
        "stick_smoothing_sec": 0.08,           # 時間基準搖桿平滑（秒）；0=關閉
        "invert_y": False,
        "wall_margin_px": 8,                   # A* 軟牆距緩衝（小地圖像素）
        "lookahead_px": 18,                    # A* 路徑前瞻距離（小地圖像素）
        "lost_timeout_sec": 0,                 # 雙源皆失追逾時停止（秒）；0=關閉（推薦，失明待命不自停）
        "coast_stick_sec": 0.8,                # 短暫雙源失明維持方向（秒）；0=關閉
        "stuck_recovery_enabled": True,        # 卡牆自動側移脫困
        "stuck_timeout_sec": 1.2,              # 推桿無位移觸發脫困秒數
        "blink_enabled": False,                # 路徑感知遠距自動閃現
        "blink_button": "B",                   # 閃現虛擬按鍵（A/B/X/Y）
        "blink_min_distance_px": 450.0,        # 1080p 螢幕等效距離門檻
        "blink_distance_hysteresis_px": 80.0,  # 閃現距離遲滯
        "blink_cooldown_sec": 2.0,             # 閃現冷卻（秒）
        "debug_mode": False,                   # 是否開啟路徑預覽偵錯視窗
        "follow_report_enabled": False,        # 回報模式（輸出 reports/follow_*）
        "follow_report_interval_sec": 5.0,
        "follow_report_events_enabled": True,
        "follow_report_output_dir": "reports",
        "follow_report_save_raw": False,
        "follow_report_save_wall_mask": False,
        "follow_report_max_frames": 500,
        "follow_hotkey": "f6",
        "minimap_region": {"left": 1548, "top": 5, "width": 362, "height": 275},
        "minimap_palette": "vanilla",
        "follow_stance": "tight",              # tight（緊貼光環）| safe_behind（後方安全站位）
        "stance_offset_px": 180.0,             # 後方安全站位偏移距離（1080p 螢幕等效 px）
        "auto_pause_on_menu": False,           # 開啟全螢幕介面（倉庫／天賦／輿圖）自動暫停跟隨
    }

    # slot 1 預設：P1 跟隨 P2、controller=0（虛擬手把 1）、follow_hotkey="f11"
    _FOLLOW_DEFAULTS_SLOT_1: dict = {
        **_FOLLOW_DEFAULTS,
        "follow_role": "p1_follows_p2",
        "controller": 0,
        "follow_hotkey": "f11",
    }

    def get_follow_settings(self, slot: int = 0) -> dict:
        """
        取得指定槽位的自動跟隨設定。首次存取時以預設值填充缺少的欄位。

        Args:
            slot: 槽位索引（0-based）。slot=0 使用 "follow_settings" 鍵（向後相容），
                  slot>0 使用 "follow_settings_{slot}" 鍵。

        回傳格式：
            {
              "controller":      int,
              "stop_distance":   float,
              "stick_magnitude": float,
              "invert_y":        bool,
              "wall_margin_px":  int,
              "debug_mode":      bool,
              "lost_timeout_sec": int | float,  # 秒；0 表示關閉自動停止
              "coast_stick_sec": float,  # 秒；維持期內暫停 lost_timeout 累計；0=關閉
              "follow_update_fps": float,  # 主迴圈 Hz；對應 FollowController.update_fps
              "follow_pick_farthest_target": bool,  # 雙目標 HSV 時選較遠
              "follow_pick_closest_self_center": bool,  # 雙自身 HSV 時選近中心
              "follow_hotkey":   str,
              "capture_region":  dict,
              ...HSV fields...
            }
        """
        key = "follow_settings" if slot == 0 else f"follow_settings_{slot}"
        defaults = self._FOLLOW_DEFAULTS if slot == 0 else self._FOLLOW_DEFAULTS_SLOT_1
        saved = self.data.setdefault(key, {})
        # 向後相容：補上缺少的欄位
        for k, v in defaults.items():
            saved.setdefault(k, v)
        return saved

    def set_follow_settings(
        self, settings: dict, slot: int = 0, *, persist: bool = True
    ) -> None:
        """更新指定槽位的自動跟隨設定；persist=False 時只改記憶體（供 UI debounce 批次寫檔）。"""
        key = "follow_settings" if slot == 0 else f"follow_settings_{slot}"
        self.data[key] = settings
        if persist:
            self.save()

    # ── 副手智慧保命監控設定（1080p 球體像素監控）─────────────────────────

    _SURVIVAL_DEFAULTS: dict = {
        "auto_start": False,
        "target_mode": "companion",       # companion | p1 | p2 | both
        "monitor_mode": "life",           # life | es | life_or_es
        "life_threshold_pct": 55.0,
        "es_threshold_pct": 45.0,
        "flask_button": "D-PAD LEFT",
        "flask_cooldown_sec": 3.5,
        "confirm_frames": 2,
        "mana_enabled": False,
        "mana_threshold_pct": 30.0,
        "mana_button": "D-PAD RIGHT",
        "mana_cooldown_sec": 4.0,
        "update_fps": 6.0,
    }

    def get_survival_settings(self) -> dict:
        saved = self.data.setdefault("survival_settings", {})
        for k, v in self._SURVIVAL_DEFAULTS.items():
            saved.setdefault(k, v)
        return saved

    def set_survival_settings(self, settings: dict, *, persist: bool = True) -> None:
        self.data["survival_settings"] = settings
        if persist:
            self.save()

    # ── 祭祀快速選貨（Beta · 鍵鼠自動化）設定 ─────────────────────────────

    _RITUAL_DEFAULTS: dict = {
        "ritual_hotkey": "f7",
        "control_mode": "gamepad",
        "gamepad_target_players": "auto_both",
        "league": "",
        "min_value_exalted": 30.0,
        "max_rerolls": 0,
        "dry_run": True,
        "defer_first": True,
        "tribute_to_king_at_end": True,
        "include_omens_currency": True,
        "include_uniques": True,
        "use_custom_rules": False,
        "whitelist_items": [],
        "blacklist_items": [],
        "whitelist_text": "",
        "blacklist_text": "",
        "auto_refresh_prices": True,
    }

    def get_ritual_settings(self) -> dict:
        saved = self.data.setdefault("ritual_settings", {})
        for k, v in self._RITUAL_DEFAULTS.items():
            saved.setdefault(k, _deep_copy(v) if isinstance(v, (dict, list)) else v)
        return saved

    def set_ritual_settings(self, settings: dict, *, persist: bool = True) -> None:
        self.data["ritual_settings"] = settings
        if persist:
            self.save()

    # ── 半自動做裝（Beta · 通貨倉）設定 ───────────────────────────────────

    _CRAFT_DEFAULTS: dict = {
        "craft_hotkey": "f8",
        "workflow": "chaos_spam",
        "primary_orb": "chaos_1",
        "max_attempts": 10,
        "dry_run": True,
        "chaos_when_full": False,
        "match_all": True,
        "min_match_count": 1,
        "conditions": [
            {"pattern": "%精魂", "min_value": 35.0, "kind": "prefix", "min_tier": None},
        ],
        "forbid_text": "",
    }

    def get_craft_settings(self) -> dict:
        saved = self.data.setdefault("craft_settings", {})
        for k, v in self._CRAFT_DEFAULTS.items():
            saved.setdefault(k, _deep_copy(v) if isinstance(v, (dict, list)) else v)
        return saved

    def set_craft_settings(self, settings: dict, *, persist: bool = True) -> None:
        self.data["craft_settings"] = settings
        if persist:
            self.save()

    # ── 換界石自動製作與分類（Beta）設定 ──────────────────────────────────

    _WAYSTONE_DEFAULTS: dict = {
        "waystone_hotkey": "",
        "mode": "pipeline_simple",
        "source_grid": "inventory_12x5",
        "extract_category": "danger",
        "min_tier": 15,
        "min_pack_size_pct": 20,
        "min_rarity_pct": 0,
        "min_drop_pct": 80,
        "danger_mods_text": "點燃地面, 玩家有#%更少冷卻時間恢復率, 減少#%玩家獲得的藥劑充能, 無法回復, 元素要害, 時間鎖鏈",
        "craft_exalt_to_6": False,
        "craft_vaal_safe": False,
        "max_orbs": 30,
        # 全自動 5 階段流水線參數
        "batch_count": 30,
        "source_tier": 15,
        "pipeline_vaal": True,
        "pipeline_auto_sort": True,
        "selected_omens": ["chaotic_rarity"],
        "exalted_orb_key": "exalted_1",
        "chaos_orb_key": "chaos_1",
        "stash_tabs_1080": {
            "currency": [760, 102],
            "waystone_map": [760, 290],
            "ritual": [760, 412],
            "waystone_folder": [760, 582],
        },
        "active_scoring_profile": "預設均衡刷圖",
        "scoring_profiles": [],
    }

    def get_waystone_settings(self) -> dict:
        saved = self.data.setdefault("waystone_settings", {})
        for k, v in self._WAYSTONE_DEFAULTS.items():
            saved.setdefault(k, _deep_copy(v) if isinstance(v, (dict, list)) else v)
        return saved

    def set_waystone_settings(self, settings: dict, *, persist: bool = True) -> None:
        self.data["waystone_settings"] = settings
        if persist:
            self.save()

    # ── 新賽季更新備忘（可自由編輯清單＋記事本）────────────────────────────

    _SEASON_MEMO_DEFAULTS: dict = {
        "checklist": [
            {
                "done": False,
                "text": "更新官方繁中詞綴庫（半自動做裝 / 換界石 → 從詞綴庫選取 → 🔄 更新官方詞綴庫）",
                "page": "craft",
            },
            {
                "done": False,
                "text": "切換新賽季 League 並同步 poe2scout 線上物價與繁中譯名庫",
                "page": "ritual",
            },
            {
                "done": False,
                "text": "重整祭祀黑白名單（依新季行情重新勾選高價預兆與傳奇裝備）",
                "page": "ritual",
            },
            {
                "done": False,
                "text": "檢查倉庫頁面順序並校準點位（地圖倉／通貨倉／祭祀倉／WayStones，確認右側清單已釘選 🔒）",
                "page": "waystone",
            },
            {
                "done": False,
                "text": "核對新季通貨倉與祭祀倉槽位有無改版移位（必要時更新 core/grid_layout.py 座標）",
                "page": "waystone",
            },
            {
                "done": False,
                "text": "調整換界石評分權重、危險詞與 WayStones 子頁 1～6 分數門檻（依新季輿圖 Meta）",
                "page": "waystone",
            },
            {
                "done": False,
                "text": "更新半自動做裝目標詞綴、階級與防燒光通貨上限（依新季流派基底）",
                "page": "craft",
            },
            {
                "done": False,
                "text": "確認自動跟隨小地圖色彩／擷取區域（若安裝新季補丁或更換解析度需重新校準）",
                "page": "follow",
            },
            {
                "done": False,
                "text": "匯出備份上一季設定檔（JSON），並於左側上方建立新季流派配置",
                "page": "settings",
            },
            {
                "done": False,
                "text": "首次開季執行祭祀／做裝／換界石前，先開 Dry-Run 安全試跑確認座標無誤",
                "page": "ritual",
            },
        ],
        "notes": (
            "【新賽季自由記事】\n"
            "- 新季聯賽名稱：\n"
            "- 本季重點預兆／傳奇：\n"
            "- 本季換界石刷圖策略與分頁規劃：\n"
            "- 其他備註："
        ),
    }

    def get_season_memo(self) -> dict:
        saved = self.data.setdefault("season_memo", _deep_copy(self._SEASON_MEMO_DEFAULTS))
        if not isinstance(saved.get("checklist"), list):
            saved["checklist"] = _deep_copy(self._SEASON_MEMO_DEFAULTS["checklist"])
        if not isinstance(saved.get("notes"), str):
            saved["notes"] = str(self._SEASON_MEMO_DEFAULTS["notes"])
        return saved

    def set_season_memo(self, memo: dict, *, persist: bool = True) -> None:
        self.data["season_memo"] = memo
        if persist:
            self.save()

    # ── 迷你 HUD 與副手互動設定 ───────────────────────────────────────────

    _HUD_DEFAULTS: dict = {
        "visible": True,
        "click_through": False,
        "compact": False,
        "x": 28,
        "y": 22,
    }

    def get_hud_settings(self) -> dict:
        saved = self.data.setdefault("hud_settings", {})
        for k, v in self._HUD_DEFAULTS.items():
            saved.setdefault(k, v)
        return saved

    def set_hud_settings(self, settings: dict, *, persist: bool = True) -> None:
        self.data["hud_settings"] = settings
        if persist:
            self.save()

    # ── 倉庫清點與分類（Stash Sorter）設定 ─────────────────────────────────

    _STASH_SORTER_DEFAULTS: dict = {
        "source_tab": "temp1",
        "source_grid_key": "stash_24x24",
        "dry_run": True,
        "click_source_tab_first": True,
        "human_mode": True,
        "verify_placements": True,
        "use_ocr_tabs": True,
        "enable_health_check": True,
        "auto_bg_trade_pricing": True,
        "fallback_target_tab": "keep",
        "stash_sorter_hotkey": "",
        "plan_a_params": {},
        "rules": [],  # 空陣列時由 UI / 引擎自動載入方案 A 預設規則
    }

    def get_stash_sorter_settings(self) -> dict:
        saved = self.data.setdefault("stash_sorter_settings", {})
        for k, v in self._STASH_SORTER_DEFAULTS.items():
            if k not in saved:
                saved[k] = _deep_copy(v) if isinstance(v, (dict, list)) else v
        return saved

    def set_stash_sorter_settings(self, settings: dict, *, persist: bool = True) -> None:
        self.data["stash_sorter_settings"] = settings
        if persist:
            self.save()

    # ── 系統保護、系統匣與雙人同步閃避設定 ─────────────────────────────────

    _APP_DEFAULTS: dict = {
        "capture_monitor": "auto",
        "only_when_game_focused": False,
        "game_window_keyword": "Path of Exile",
        "minimize_to_tray": False,
        "coop_dodge_enabled": False,
        "coop_dodge_trigger_button": "B",
        "coop_dodge_companion_button": "B",
        "coop_dodge_delay_ms": 40,
        "coop_dodge_cooldown_sec": 0.8,
    }

    def get_app_settings(self) -> dict:
        saved = self.data.setdefault("app_settings", {})
        for k, v in self._APP_DEFAULTS.items():
            saved.setdefault(k, v)
        return saved

    def set_app_settings(self, settings: dict, *, persist: bool = True) -> None:
        self.data["app_settings"] = settings
        if persist:
            self.save()

    # ── 多流派設定檔管理（config/builds/*.json）────────────────────────────

    @staticmethod
    def _sanitize_profile_name(name: str) -> str:
        bad = '<>:"/\\|?*'
        clean = "".join("_" if c in bad else c for c in (name or "").strip()).strip(". ")
        return clean[:40]

    def builds_dir(self) -> Path:
        return self.path.parent / "builds" if self.path.parent.name != "builds" else self.path.parent

    def default_profile_path(self) -> Path:
        if self.path.parent.name == "builds":
            return self.path.parent.parent / "profiles.json"
        return self.path

    def active_meta_path(self) -> Path:
        return self.default_profile_path().parent / "active_profile.json"

    def current_profile_name(self) -> str:
        if self.path.resolve() == self.default_profile_path().resolve():
            return DEFAULT_PROFILE_NAME
        return self.path.stem

    def list_named_profiles(self) -> list[tuple[str, Path]]:
        """列出預設配置與所有 config/builds/*.json 流派設定檔。"""
        base = self.default_profile_path()
        out: list[tuple[str, Path]] = [(DEFAULT_PROFILE_NAME, base)]
        bdir = self.builds_dir()
        if bdir.is_dir():
            for p in sorted(bdir.glob("*.json"), key=lambda x: x.stem.lower()):
                out.append((p.stem, p))
        return out

    def restore_last_active_profile(self) -> None:
        """啟動時若上次選擇了自訂流派設定檔且檔案存在，自動切換至該檔。"""
        meta = self.active_meta_path()
        if not meta.is_file():
            return
        try:
            raw = json.loads(meta.read_text(encoding="utf-8"))
            name = str(raw.get("active_name", "")).strip()
            if not name or name == DEFAULT_PROFILE_NAME:
                return
            cand = self.builds_dir() / f"{name}.json"
            if cand.is_file():
                self.path = cand
                self._data = None
        except Exception:
            return

    def _write_active_meta(self, name: str) -> None:
        meta = self.active_meta_path()
        try:
            meta.parent.mkdir(parents=True, exist_ok=True)
            meta.write_text(
                json.dumps({"active_name": name}, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    def switch_profile(self, target_path: Path) -> dict:
        """儲存目前配置並切換讀取指定的流派設定檔。"""
        if self._data is not None:
            self.save()
        self.path = Path(target_path)
        self._data = None
        loaded = self.load()
        self._write_active_meta(self.current_profile_name())
        return loaded

    def create_profile_from_current(self, name: str) -> Path:
        """以目前設定為基底建立新的流派設定檔並立即切換過去。"""
        safe = self._sanitize_profile_name(name)
        if not safe or safe == DEFAULT_PROFILE_NAME:
            raise ValueError("請輸入有效的流派名稱（不可為空或與預設名稱重複）。")
        bdir = self.builds_dir()
        bdir.mkdir(parents=True, exist_ok=True)
        dst = bdir / f"{safe}.json"
        if dst.exists():
            raise FileExistsError(f"流派設定檔「{safe}」已存在。")
        snapshot = _deep_copy(self.data)
        dst.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
        self.path = dst
        self._data = snapshot
        self._write_active_meta(safe)
        return dst

    def delete_named_profile(self, target_path: Path) -> None:
        """刪除自訂流派設定檔（不可刪除預設配置），若為目前使用中則自動切回預設。"""
        default_p = self.default_profile_path().resolve()
        target_p = Path(target_path).resolve()
        if target_p == default_p:
            raise ValueError("預設配置不可刪除。")
        if self.path.resolve() == target_p:
            self.path = self.default_profile_path()
            self._data = None
            self.load()
            self._write_active_meta(DEFAULT_PROFILE_NAME)
        if target_p.is_file():
            target_p.unlink()

    def _validate_and_repair(self) -> None:
        """
        檢查 JSON 結構完整性。
        若缺少 controllers 欄位或數量不足，補全至 CONTROLLER_COUNT 個。
        """
        if "controllers" not in self._data:
            self._data = _deep_copy(_DEFAULT_PROFILE)
            return

        self._data.setdefault("version", PROFILE_VERSION)

        controllers: list = self._data["controllers"]
        while len(controllers) < CONTROLLER_COUNT:
            idx = len(controllers)
            controllers.append({
                "id": idx,
                "name": f"Controller {idx + 1}",
                "bindings": [],
                "physical_bindings": [],
            })
        # 為舊格式的 controller 補上 physical_bindings 欄位
        for ctrl in controllers:
            ctrl.setdefault("physical_bindings", [])
