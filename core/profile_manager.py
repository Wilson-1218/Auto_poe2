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

CONTROLLER_COUNT = 2
FOLLOW_SLOT_COUNT = 2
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
        取得巨集熱鍵設定。

        回傳格式：
            {
              "global_stop": "f9",      # 全局停止鍵（可為 None）
              "physical_route_toggle": "f12",  # 實體手把暫切虛擬控制器 2（可省略）
              "physical_dual_sync_toggle": "divide",  # 實體手把雙槽同步（可省略）
              "slot_0": "f1",           # 槽位 0 的切換鍵
              "slot_1": "f2",           # 槽位 1 的切換鍵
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

    # ── 自動跟隨設定 ─────────────────────────────────────────────────────

    _FOLLOW_DEFAULTS: dict = {
        "controller":      1,      # 0-based 索引，預設 Controller 2
        "stop_distance":   15.0,   # px
        "follow_resume_hysteresis_px": 8.0,  # 已停步後需超出 stop_distance+此值才再跟隨
        "stick_magnitude": 1.0,    # 0.1 ~ 1.0
        "invert_y":        False,
        "wall_margin_px":  8,      # A* 牆壁緩衝距離
        "lookahead_px":    20,     # 路徑前瞻距離，減少每幀大轉彎
        "debug_mode":      False,  # 是否開啟偵錯視窗
        "lost_timeout_sec": 30,   # 連續無法偵測自身或目標達此秒數自動停止；0=關閉
        "coast_stick_sec": 1.0,  # 短暫缺標記時維持上一搖桿向量（秒）；0=關閉
        "follow_update_fps": 8.0,  # 跟隨主迴圈每秒更新次數；越高越順、越吃 CPU
        "follow_stick_smoothing_alpha": 0.25,  # 搖桿 EMA；1.0=關閉平滑
        "follow_self_max_jump_px": 70.0,
        "follow_self_jump_dist_delta_px": 35.0,
        "follow_self_tracker_max_jump_px": 50.0,
        "follow_self_tracker_jump_confirm": 6,
        "follow_status_report_margin_px": 12.0,
        "follow_pick_farthest_target": False,  # 雙明顯目標色塊時跟隨離自身較遠者
        "follow_pick_closest_self_center": True,  # 雙明顯自身色塊時選接近畫面中心者
        "follow_blink_enabled": False,           # 遠距自動閃現
        "follow_blink_button": "B",              # 閃現虛擬按鍵（A/B/X/Y 等）
        "follow_blink_min_distance_px": 55.0,    # 小地圖距離超過此值才閃現
        "follow_blink_distance_hysteresis_px": 10.0,  # 閃現距離遲滯，避免在門檻附近抖動
        "follow_blink_cooldown_sec": 2.0,        # 閃現冷卻（秒）
        # ── 回報模式（供 Cursor AI 分析）────────────────────────────
        "follow_report_enabled": False,
        "follow_report_interval_sec": 5.0,
        "follow_report_events_enabled": True,
        "follow_report_output_dir": "reports",
        "follow_report_save_raw": False,
        "follow_report_save_wall_mask": False,
        "follow_report_max_frames": 500,
        # ── 通用化設定（Phase 6）──────────────────────────────────
        "follow_hotkey":    "f6",
        "capture_region":   {"top": 10, "left": 1562, "width": 344, "height": 251},
        "self_hsv_lower":   [50,  160, 180],
        "self_hsv_upper":   [75,  255, 255],
        "target_hsv_lower": [143, 225, 185],
        "target_hsv_upper": [158, 255, 255],
        "wall_hsv_lower":   [24,  175, 175],
        "wall_hsv_upper":   [36,  255, 255],
    }

    # slot 1 預設：controller=0（虛擬手把 1）、follow_hotkey="f11"
    _FOLLOW_DEFAULTS_SLOT_1: dict = {
        **_FOLLOW_DEFAULTS,
        "controller":    0,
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
