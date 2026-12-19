"""
ui/app_window.py
Auto_POE2 2.0 — PySide6 Qt6 主視窗（POE2 暗金戰情指揮中心）。

架構：
  AppWindow (QMainWindow)
  ├── 左側導覽列 (#NavRail)：模擬啟停 CTA、實體手把連線膠囊、5 頁垂直導覽、切換主控快捷鈕
  ├── 右側 QStackedWidget：
  │     ├── DashboardPage    （戰情總覽儀表板：主控切換、統一跟隨、快速巨集、熱鍵速查）
  │     ├── FollowPage       （Auto-Follow v2：統一單槽、隨 F9 主控自動切換方向、巨集禮讓恢復）
  │     ├── MacroCenterPage  （Macro v2：雙軌並行編輯器、實體手把錄製、4 種觸發模式與倒數）
  │     ├── ControllerPage   （互動式向量手把點選映射 + 實體按壓發光 + 鍵盤映射）
  │     └── SettingsPage     （profiles.json 備份管理 + 迷你 HUD 設定 + 快速指南）
  └── MiniHudOverlay         （無邊框置頂半透明遊戲內戰情條，支援滑鼠穿透）
"""

from __future__ import annotations

import logging
import math
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QColor, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from automation.macro_engine import MacroAction, target_from_controller_index
from automation.macro_recorder import MacroRecorder
from core.constants import BUTTON_NAME_TO_CONST, STICK_NAME_TO_AXIS, TRIGGER_BUTTON_NAMES
from core.controller_gate import ControllerGate
from core.env_diagnostics import check_vigembus_service
from core.feedback_sound import (
    play_macro_off,
    play_switch_to_p1,
    play_switch_to_p2,
)
from core.foreground_guard import is_game_window_foreground
from core.gamepad_manager import GamepadManager
from core.hotkey_manager import HotkeyManager
from core.hotkey_spec import format_hotkey_display, normalize_hotkey_spec
from core.hotkey_validator import find_hotkey_conflicts
from core.mapper import ButtonBinding, InputMapper, StickBinding
from core.physical_gamepad import (
    XINPUT_AVAILABLE,
    AnalogState,
    PhysicalEvent,
    PhysicalGamepadListener,
)
from core.physical_gamepad_factory import (
    PhysicalListener,
    create_physical_gamepad_listener_for_current_devices,
    probe_physical_devices,
)
from core.paths import app_base_dir, is_frozen
from core.platform import is_admin
from core.profile_manager import (
    CONTROLLER_COUNT,
    DEFAULT_PROFILE_NAME,
    ProfileManager,
    macro_script_to_relative,
)
from core.session_stats import SessionStats
from ui.bug_report_dialog import BugReportDialog, capture_widget_png
from ui.controller_page import ControllerPage
from ui.craft_page import CraftPage
from ui.dashboard_page import DashboardPage
from ui.follow_page import FollowPage
from ui.macro_page import MacroCenterPage, MacroSlotCard
from ui.mini_hud import MiniHudOverlay
from ui.qt_utils import (
    MainThreadDispatcher,
    load_app_icon,
    load_app_icon_pixmap,
    make_card,
    make_divider,
    make_label,
    repolish,
    set_button_variant,
)
from ui.ritual_page import RitualPage
from ui.season_memo_dialog import SeasonMemoDialog
from ui.settings_page import SettingsPage
from ui.simulation_lifecycle import create_shared_follow_vision
from ui.stash_sorter_page import StashSorterPage
from ui.survival_page import SurvivalPage
from ui.vigem_install_dialog import VigemInstallDialog
from ui.waystone_page import WaystonePage
from vision.shared_follow_vision import SharedFollowVision

logger = logging.getLogger(__name__)

_MAX_MACRO_SLOTS = 8


def build_restart_command(
    *,
    executable: str | None = None,
    frozen: bool | None = None,
    base_dir: Path | None = None,
    page: str | None = None,
) -> list[str]:
    """組裝一鍵重啟指令（自動支援開發模式 python/pythonw 與 PyInstaller 凍結 exe）。"""
    exe = executable or sys.executable
    is_frz = is_frozen() if frozen is None else bool(frozen)
    if is_frz:
        cmd = [exe]
    else:
        entry = (base_dir or app_base_dir()) / "main.py"
        cmd = [exe, str(entry)]
    if page:
        cmd.extend(["--page", page])
    return cmd


def compute_dodge_stick_vector(
    left_x: int, left_y: int, *, deadzone: float = 0.18
) -> tuple[float, float] | None:
    """
    將主控實體左搖桿原始值 (-32768..32767) 換算為同步閃避用的標準單位方向向量 (ux, uy)。
    若主控左搖桿處於死區內（未推方向）則回傳 None，讓副手沿原朝向翻滾。
    """
    nx = max(-1.0, min(1.0, float(left_x) / 32767.0))
    ny = max(-1.0, min(1.0, float(left_y) / 32767.0))
    mag = math.hypot(nx, ny)
    if mag < float(deadzone):
        return None
    return (max(-1.0, min(1.0, nx / mag)), max(-1.0, min(1.0, ny / mag)))


class AppWindow(QMainWindow):
    """Auto_POE2 2.0 Qt6 主視窗。"""

    def __init__(self, *, initial_page: str | None = None) -> None:
        super().__init__()
        self._current_page_key: str = "dashboard"
        self._initial_page: str | None = initial_page
        self.setWindowTitle("Auto_POE2 2.0 — Virtual Gamepad & Co-op Companion")
        app_ico = load_app_icon()
        if not app_ico.isNull():
            self.setWindowIcon(app_ico)
        self._fit_window_to_screen()

        self._dispatcher = MainThreadDispatcher(self)
        self._profiles = ProfileManager()
        self._profiles.restore_last_active_profile()
        self._profiles.load()

        self._manager: Optional[GamepadManager] = None
        self._mapper: Optional[InputMapper] = None
        self._physical_listener: Optional[PhysicalListener] = None
        self._hotkey_manager = HotkeyManager()
        self._controller_gate = ControllerGate()
        self._follow_shared_vision: Optional[SharedFollowVision] = None
        self._is_running: bool = False
        self._active_player: int = 0  # 0 = P1 主控 (P2跟隨), 1 = P2 主控 (P1跟隨)
        self._physical_slots_pre_vgem: list[int] = []
        self._macro_slots: list[MacroSlotCard] = []
        self._macro_recorder = MacroRecorder(
            resolve_button=self._resolve_phys_button_for_recorder
        )
        self._muted_for_record: bool = False
        self._combat_lt_down: bool = False
        self._combat_rt_down: bool = False

        # 前景視窗保護、雙人同步閃避與實戰統計狀態
        self._stats = SessionStats()
        self._focus_paused: bool = False
        self._only_when_game_focused: bool = False
        self._game_window_keyword: str = "Path of Exile"
        self._minimize_to_tray: bool = False
        self._coop_dodge_enabled: bool = False
        self._coop_dodge_trigger_btn: str = "B"
        self._coop_dodge_comp_btn: str = "B"
        self._coop_dodge_delay_ms: int = 40
        self._coop_dodge_cd_sec: float = 0.8
        self._last_coop_dodge_at: float = 0.0
        self._phys_left_stick_raw: tuple[int, int] = (0, 0)
        self._last_rail_running: Optional[bool] = None
        self._last_dash_macros_sig: object = None
        self._last_dash_hk_sig: object = None
        self._last_dash_remarks_sig: object = None
        self._tray: Optional[QSystemTrayIcon] = None
        self._suppress_profile_combo: bool = False
        self._last_crash_dialog_ts: float = 0.0
        self._exclusive_bot_active: bool = False
        self._exclusive_paused_macros: list[MacroSlotCard] = []
        self._exclusive_mapper_was_paused: bool = False

        self._focus_timer = QTimer(self)
        self._focus_timer.setInterval(350)
        self._focus_timer.timeout.connect(self._poll_foreground_focus)

        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(1000)
        self._stats_timer.timeout.connect(self._refresh_session_stats_ui)

        # 全局熱鍵狀態（已移除雙槽同步）
        saved_hk = self._profiles.get_macro_hotkeys()
        self._global_stop_hotkey: str | None = (
            normalize_hotkey_spec(str(saved_hk["global_stop"]))
            if saved_hk.get("global_stop")
            else None
        )
        self._phys_route_hotkey: str | None = (
            normalize_hotkey_spec(str(saved_hk["physical_route_toggle"]))
            if saved_hk.get("physical_route_toggle")
            else None
        )
        self._companion_interact_hotkey: str | None = (
            normalize_hotkey_spec(str(saved_hk["companion_interact"]))
            if saved_hk.get("companion_interact")
            else None
        )

        self._hud = MiniHudOverlay(on_position_changed=self._on_hud_position_changed)
        self._hud_enabled: bool = True

        self._build_ui()
        self._setup_system_tray()
        self._refresh_build_profile_combo()
        self._restore_app_settings()
        self._restore_hud_settings()
        self._init_macro_slots_from_profile()
        self._rescan_physical()
        self._sync_all_status_views(force_full=True)

    def _fit_window_to_screen(self) -> None:
        """依目前主螢幕可用空間調整初始與最小視窗大小，加大寬高以容納完整自動化介面且不超出螢幕。"""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(1440, 880)
            self.setMinimumSize(1120, 700)
            return
        avail = screen.availableGeometry()
        min_w = min(1120, max(860, avail.width() - 24))
        min_h = min(700, max(580, avail.height() - 24))
        init_w = min(1440, max(min_w, avail.width() - 40))
        init_h = min(880, max(min_h, avail.height() - 40))
        self.setMinimumSize(min_w, min_h)
        self.resize(init_w, init_h)

    # ── UI 建構 ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_nav_rail())

        self._pages = QStackedWidget()
        self._page_indices: dict[str, int] = {}

        self._dashboard = DashboardPage(
            on_navigate=self._switch_page,
            on_toggle_active_player=self._toggle_active_player,
            on_stop_all=self._stop_all_macros,
            on_toggle_follow=self._toggle_follow,
            on_toggle_macro=self._trigger_slot_press,
            on_toggle_survival=self._toggle_survival_monitor,
            on_open_remarks=self._open_hardware_remarks,
            on_open_season_memo=self._open_season_memo,
            on_reset_stats=self._reset_session_stats,
        )
        self._follow_page = FollowPage(
            profile_manager=self._profiles,
            get_manager=lambda: self._manager,
            hotkey_manager=self._hotkey_manager,
            dispatcher=self._dispatcher,
            controller_gate=self._controller_gate,
            on_status_changed=self._sync_all_status_views,
        )
        self._follow_page.slot.on_state_sample = self._on_follow_state_sample
        self._survival_page = SurvivalPage(
            profile_manager=self._profiles,
            get_manager=lambda: self._manager,
            get_active_player=lambda: self._active_player,
            dispatcher=self._dispatcher,
            on_status_changed=self._sync_all_status_views,
            on_app_settings_changed=self._reload_app_settings_cache,
        )
        self._macro_page = MacroCenterPage(
            dispatcher=self._dispatcher,
            on_global_hotkey_changed=self._on_global_hotkey_changed,
            on_add_slot=self._add_macro_slot,
            on_start_record=self._on_start_macro_record,
            on_stop_record=self._on_stop_macro_record,
            on_script_saved=self._on_macro_script_saved,
            on_stop_all_macros=self._stop_all_macros,
            on_capture_start=self._on_capture_start,
            on_capture_end=self._on_capture_end,
        )
        self._controller_page = ControllerPage(
            profile_manager=self._profiles,
            dispatcher=self._dispatcher,
            on_bindings_changed=self._on_bindings_changed,
            on_capture_start=self._on_capture_start,
            on_capture_end=self._on_capture_end,
        )
        self._ritual_page = RitualPage(
            profile_manager=self._profiles,
            dispatcher=self._dispatcher,
            get_manager=lambda: self._manager,
            get_active_player=lambda: self._active_player,
            on_hotkey_changed=self._sync_all_status_views,
            on_exclusive_automation_changed=self._on_exclusive_automation_changed,
        )
        self._craft_page = CraftPage(
            profile_manager=self._profiles,
            dispatcher=self._dispatcher,
            on_hotkey_changed=self._sync_all_status_views,
        )
        self._waystone_page = WaystonePage(
            profile_manager=self._profiles,
            dispatcher=self._dispatcher,
            on_hotkey_changed=self._sync_all_status_views,
        )
        self._stash_sorter_page = StashSorterPage(
            profile_manager=self._profiles,
            dispatcher=self._dispatcher,
            on_hotkey_changed=self._sync_all_status_views,
            on_exclusive_automation_changed=self._on_exclusive_automation_changed,
        )
        self._settings_page = SettingsPage(
            on_save_all=self._save_all_profile_settings,
            on_reload_profile=self._reload_profile_from_disk,
            on_export_profile=self._export_profile_json,
            on_import_profile=self._import_profile_json,
            on_toggle_hud_visible=self._on_hud_visibility_toggled,
            on_toggle_hud_click_through=self._on_hud_click_through_toggled,
            on_toggle_hud_compact=self._on_hud_compact_toggled,
            on_reset_hud_pos=self._hud.reset_position,
            on_app_settings_changed=self._on_settings_guard_changed,
            on_open_bug_report=self._open_bug_report,
        )

        for key, widget in [
            ("dashboard", self._dashboard),
            ("follow", self._follow_page),
            ("survival", self._survival_page),
            ("macros", self._macro_page),
            ("ritual", self._ritual_page),
            ("craft", self._craft_page),
            ("waystone", self._waystone_page),
            ("stash_sorter", self._stash_sorter_page),
            ("controllers", self._controller_page),
            ("settings", self._settings_page),
        ]:
            self._page_indices[key] = self._pages.addWidget(widget)

        root.addWidget(self._pages, 1)

        # 初始化全局熱鍵列顯示
        self._macro_page.row_global_stop.set_value(self._global_stop_hotkey)
        self._macro_page.row_phys_route.set_value(self._phys_route_hotkey)
        self._macro_page.row_companion_interact.set_value(self._companion_interact_hotkey)

        start_page = (
            self._initial_page
            if self._initial_page and self._initial_page in self._page_indices
            else "dashboard"
        )
        self._switch_page(start_page)

    def _build_nav_rail(self) -> QFrame:
        rail = QFrame()
        rail.setObjectName("NavRail")
        rail.setFixedWidth(242)
        lay = QVBoxLayout(rail)
        lay.setContentsMargins(14, 16, 14, 14)
        lay.setSpacing(12)

        # 品牌區（專屬暗金雙人徽章 + 標題）
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        icon_pm = load_app_icon_pixmap(40)
        if icon_pm is not None:
            ico_lbl = QLabel()
            ico_lbl.setPixmap(icon_pm)
            ico_lbl.setFixedSize(40, 40)
            brand_row.addWidget(ico_lbl)
        brand = QVBoxLayout()
        brand.setSpacing(2)
        brand.addWidget(make_label("Auto_POE2 2.0", "h1"))
        adm_txt = "Qt6 · 管理員權限" if is_admin() else "Qt6 · 建議管理員執行"
        brand.addWidget(make_label(adm_txt, "muted"))
        brand_row.addLayout(brand, 1)
        lay.addLayout(brand_row)

        # 多流派配置切換器
        prof_row = QHBoxLayout()
        prof_row.setSpacing(4)
        self._build_profile_combo = QComboBox()
        self._build_profile_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._build_profile_combo.setMinimumContentsLength(6)
        self._build_profile_combo.setToolTip("一鍵切換多組流派配置（巨集、保命、跟隨站位與熱鍵）")
        self._build_profile_combo.currentIndexChanged.connect(self._on_build_profile_selected)
        prof_row.addWidget(self._build_profile_combo, 1)

        add_p = QPushButton("+")
        add_p.setFixedSize(30, 30)
        add_p.setToolTip("複製目前設定建立新流派配置")
        set_button_variant(add_p, "icon")
        add_p.clicked.connect(self._create_new_build_profile)
        prof_row.addWidget(add_p)

        self._del_profile_btn = QPushButton("✕")
        self._del_profile_btn.setFixedSize(30, 30)
        self._del_profile_btn.setToolTip("刪除目前自訂流派配置")
        set_button_variant(self._del_profile_btn, "icon")
        self._del_profile_btn.clicked.connect(self._delete_current_build_profile)
        prof_row.addWidget(self._del_profile_btn)
        lay.addLayout(prof_row)

        # 模擬控制主卡
        sim_card = make_card("true")
        sl = QVBoxLayout(sim_card)
        sl.setContentsMargins(12, 10, 12, 10)
        sl.setSpacing(8)

        st_row = QHBoxLayout()
        st_row.addWidget(make_label("模擬引擎", "muted"))
        st_row.addStretch()
        self._rail_status_lbl = QLabel("● 已停止")
        self._rail_status_lbl.setStyleSheet("color: #F87171; font-weight: 700; font-size: 12px;")
        st_row.addWidget(self._rail_status_lbl)
        sl.addLayout(st_row)

        self._start_btn = QPushButton("▶  啟動模擬")
        set_button_variant(self._start_btn, "gold")
        self._start_btn.setMinimumHeight(42)
        self._start_btn.setToolTip(
            "啟動 P1/P2 虛擬 Xbox 360 控制器與實體手把映射引擎\n"
            "注意：需安裝 ViGEmBus 驅動；僅使用祭祀／做裝／換界石鍵鼠自動化時可免啟動"
        )
        self._start_btn.clicked.connect(self._toggle_simulation)
        sl.addWidget(self._start_btn)

        sl.addWidget(make_divider())

        phys_row = QHBoxLayout()
        self._phys_lbl = make_label("🎮 正在偵測手把…", "muted")
        phys_row.addWidget(self._phys_lbl, 1)
        rescan_btn = QPushButton("重連")
        set_button_variant(rescan_btn, "ghost")
        rescan_btn.setStyleSheet("padding: 4px 8px; font-size: 12px;")
        rescan_btn.setFixedWidth(52)
        rescan_btn.setToolTip("重新掃描實體手把（插拔手把或喚醒無線手把後可按此重連）")
        rescan_btn.clicked.connect(self._do_rescan)
        phys_row.addWidget(rescan_btn)
        sl.addLayout(phys_row)
        lay.addWidget(sim_card)

        # 垂直導覽選單（附 Hover 功用與注意事項提示）
        self._nav_btns: dict[str, QPushButton] = {}
        nav_items = [
            (
                "dashboard",
                "⚡  總覽儀表板",
                "雙人同屏主控狀態、統一自動跟隨開關、巨集速覽、熱鍵速查與實戰統計",
            ),
            (
                "follow",
                "🧭  自動跟隨 v2",
                "免改遊戲檔案，透過小地圖自動偵測主控位置並控制副手跟隨、卡牆脫困與遠距閃現\n"
                "注意：需先啟動模擬；若裝小地圖配色補丁請先執行一次畫面校準",
            ),
            (
                "survival",
                "🛡  智慧保命",
                "即時監控 P1/P2 血球、護盾、魔力並自動觸發喝水／防禦，另支援雙人同步閃避\n"
                "注意：需先啟動模擬，且遊戲不可被其他視窗遮住血球區域",
            ),
            (
                "macros",
                "🎬  巨集中心 v3",
                "清爽 2 欄巨集槽管理＋彈出式雙軌時間軸工作台，支援 5 種觸發模式與跟隨協同策略\n"
                "注意：隨時可按 F12 急停所有巨集",
            ),
            (
                "ritual",
                "🕯  祭祀選貨 Beta",
                "連線 poe2scout 即時估價，自動掃描恩賜之物、優先延後高價預兆／傳奇並支援不限次刷新\n"
                "注意：預設開啟 Dry-Run 安全試跑；切窗、按 F12 或晃動滑鼠超過 40px 立即急停",
            ),
            (
                "craft",
                "🔨  半自動做裝 Beta",
                "通貨倉中央格自動點通貨＋解析 Ctrl+Alt+C 前後綴與階層，命中官方詞綴條件立刻停手\n"
                "注意：執行前務必設定防燒光上限，建議先開安全試讀測試條件",
            ),
            (
                "waystone",
                "🗺  換界石分類 Beta",
                "5 階段全自動換界石流水線：地圖倉取未腐化 T15 → 通貨倉 Shift 連點滿 6 詞（高級開預兆＋混沌×1）→ 瓦爾 → 評分 → Ctrl+Shift 分頁放 WayStones 資料夾\n"
                "注意：請先將倉庫右側頁籤清單釘選鎖定（🔒）並確認點位校準",
            ),
            (
                "stash_sorter",
                "📦  倉庫分類 Beta",
                "自動清點 Temp1（24×24 / 12×12）並依自訂優先規則表批次分類搬運至 Temp3～Temp6（可自由新增更多頁）\n"
                "注意：開跑前自動鎖定保護背包原有物品（如第 0 欄通貨），建議先開 Dry-Run 預覽再實戰搬運",
            ),
            (
                "controllers",
                "🎮  控制器映射",
                "設定鍵盤與實體手把對應 P1/P2 虛擬手把按鍵，以及實體手把外鍵備忘",
            ),
            (
                "settings",
                "⚙  設定與教學",
                "系統環境檢查、ViGEmBus 內建安裝、迷你 HUD、前景保護、流派設定匯入／匯出",
            ),
        ]
        nav_col = QVBoxLayout()
        nav_col.setSpacing(4)
        for key, text, tip in nav_items:
            btn = QPushButton(text)
            btn.setProperty("nav", "true")
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _c=False, k=key: self._switch_page(k))
            nav_col.addWidget(btn)
            self._nav_btns[key] = btn
        lay.addLayout(nav_col)
        lay.addStretch()

        lay.addWidget(make_divider())

        # 底部快捷：切換主控 (P1↔P2) + 迷你 HUD + 新賽季備忘 + 重啟
        self._rail_switch_btn = QPushButton("⇄ 主控：P1 [F9]")
        self._rail_switch_btn.setEnabled(False)
        self._rail_switch_btn.setToolTip("切換實體手把主控權（P1 ↔ P2），同時自動反轉跟隨方向（預設熱鍵 F9）")
        self._rail_switch_btn.clicked.connect(self._toggle_active_player)
        lay.addWidget(self._rail_switch_btn)

        self._rail_hud_btn = QPushButton("🖥 顯示迷你 HUD")
        set_button_variant(self._rail_hud_btn, "ghost")
        self._rail_hud_btn.setToolTip("開啟／隱藏置頂迷你狀態條（顯示主控、跟隨、保命與巨集狀態）")
        self._rail_hud_btn.clicked.connect(self._toggle_hud_quick)
        lay.addWidget(self._rail_hud_btn)

        memo_btn = QPushButton("📋 新賽季備忘")
        set_button_variant(memo_btn, "ghost")
        memo_btn.setToolTip("開啟可自由編輯的新賽季更新檢查清單與記事本（詞綴庫／物價／倉庫點位／Meta 評分）")
        memo_btn.clicked.connect(self._open_season_memo)
        lay.addWidget(memo_btn)

        util_row = QHBoxLayout()
        util_row.setSpacing(6)
        bug_btn = QPushButton("🐛 回報")
        set_button_variant(bug_btn, "ghost")
        bug_btn.setToolTip("一鍵打包去敏診斷檔 (.zip)、複製摘要或前往 GitHub 回報 Bug")
        bug_btn.clicked.connect(self._open_bug_report)
        util_row.addWidget(bug_btn, 1)

        restart_btn = QPushButton("↻ 重啟")
        set_button_variant(restart_btn, "ghost")
        restart_btn.setToolTip("立即關閉並重新啟動程式以套用最新程式碼改動（自動回到目前分頁）")
        restart_btn.clicked.connect(self._restart_application)
        util_row.addWidget(restart_btn, 1)
        lay.addLayout(util_row)

        return rail

    def _switch_page(self, key: str) -> None:
        if key not in self._page_indices:
            return
        self._current_page_key = key
        self._pages.setCurrentIndex(self._page_indices[key])
        for k, btn in self._nav_btns.items():
            want = "true" if k == key else "false"
            if btn.property("active") != want:
                btn.setProperty("active", want)
                repolish(btn)
        if key == "dashboard":
            self._sync_all_status_views(force_full=True)
        if key == "settings":
            self._settings_page.ensure_diagnostics_loaded()

    def _open_hardware_remarks(self) -> None:
        self._switch_page("controllers")
        self._controller_page.open_remarks_tab()

    def _open_season_memo(self) -> None:
        dlg = SeasonMemoDialog(
            profile_manager=self._profiles,
            on_navigate=self._switch_page,
            parent=self,
        )
        dlg.exec()

    def _open_bug_report(
        self,
        *,
        crash_file: Path | None = None,
        crash_excerpt: str = "",
    ) -> None:
        app_cfg = self._profiles.get_app_settings()
        kw = str(app_cfg.get("game_window_keyword", "Path of Exile") or "Path of Exile")
        dlg = BugReportDialog(
            active_page=self._current_page_key,
            sim_running=self._is_running,
            profile_path=self._profiles.path,
            game_window_keyword=kw,
            capture_screenshot_fn=lambda: capture_widget_png(self),
            crash_file=crash_file,
            crash_excerpt=crash_excerpt,
            parent=self,
        )
        dlg.exec()

    def notify_unhandled_crash(self, crash_path: Path, full_text: str) -> None:
        """由全域崩潰鉤子呼叫（可能來自背景執行緒）：安全派發至主執行緒彈出回報提示（附 10 秒防洗頻節流）。"""
        now = time.monotonic()
        if now - self._last_crash_dialog_ts < 10.0:
            return
        self._last_crash_dialog_ts = now
        self._dispatcher.post(
            lambda p=crash_path, txt=full_text: self._show_crash_prompt(p, txt)
        )

    def _show_crash_prompt(self, crash_path: Path, full_text: str) -> None:
        ans = QMessageBox.critical(
            self,
            "程式發生未預期例外",
            f"偵測到未捕捉的例外錯誤，詳細堆疊已自動儲存至：\n{crash_path}\n\n"
            "是否立即開啟「問題回報與診斷打包」視窗以便匯出診斷包或提交回報？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._open_bug_report(crash_file=crash_path, crash_excerpt=full_text)

    # ── 模擬啟停生命週期 ──────────────────────────────────────────────

    def _toggle_simulation(self) -> None:
        if self._is_running:
            self._stop_simulation()
        else:
            self._start_simulation()

    def _start_simulation(self) -> None:
        self._physical_slots_pre_vgem = (
            PhysicalGamepadListener.scan_connected_controllers()
            if XINPUT_AVAILABLE
            else []
        )
        try:
            self._manager = GamepadManager(count=CONTROLLER_COUNT)
        except Exception as exc:
            vg_status, _, _ = check_vigembus_service()
            if vg_status != "ok":
                reply = QMessageBox.question(
                    self,
                    "需要安裝 ViGEmBus 虛擬手把驅動",
                    "尚未偵測到運行中的 ViGEmBus 虛擬手把驅動。\n\n"
                    "是否立即由本程式自動一鍵安裝（優先使用隨附離線檔，免手動找載點）？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    dlg = VigemInstallDialog(self)
                    dlg.start_immediately()
                    dlg.exec()
                    self._settings_page.refresh_diagnostics()
                    res = dlg.result_info
                    if res is not None and res.ok and res.service_status == "ok":
                        self._start_simulation()
                return
            QMessageBox.critical(self, "虛擬手把初始化失敗", str(exc))
            return

        self._active_player = 0
        self._mapper = InputMapper(self._manager)
        self._reload_all_bindings()

        phys_slot = self._physical_slots_pre_vgem[0] if self._physical_slots_pre_vgem else 0
        self._physical_listener = create_physical_gamepad_listener_for_current_devices(
            on_button_event=self._on_physical_button_chain,
            on_analog_event=self._on_physical_analog_chain,
            xinput_slot=phys_slot,
            physical_slots_pre_vgem=self._physical_slots_pre_vgem or None,
        )
        self._mapper.set_physical_listener(self._physical_listener)

        try:
            self._mapper.start()
        except Exception as exc:
            self._manager.shutdown()
            self._manager = None
            self._mapper = None
            QMessageBox.critical(self, "鍵盤監聽啟動失敗", str(exc))
            return

        self._is_running = True
        self._focus_paused = False
        self._stats.reset(running=True)
        self._register_all_hotkeys()

        for slot in self._macro_slots:
            slot.activate(self._manager)

        self._follow_shared_vision = create_shared_follow_vision(self._profiles)
        self._follow_page.on_active_player_changed(self._active_player)
        self._follow_page.slot.set_shared_vision(self._follow_shared_vision)
        self._follow_page.slot.on_simulation_start()
        self._survival_page.set_shared_vision(self._follow_shared_vision)
        self._survival_page.on_simulation_start()

        self._focus_timer.start()
        self._stats_timer.start()
        self._update_virtual_slot_labels()
        if self._hud_enabled:
            self._hud.show()
        self._sync_hud_controls()
        self._sync_all_status_views(force_full=True)

    def _stop_simulation(self) -> None:
        self._focus_timer.stop()
        self._stats_timer.stop()
        self._focus_paused = False
        if self._exclusive_bot_active:
            self._ritual_page.stop_bot()
            self._stash_sorter_page.stop_bot()
            self._on_exclusive_automation_changed(False)
        self._controller_page.force_cancel_capture()
        if self._macro_recorder.is_recording:
            self._on_stop_macro_record()
            self._macro_page.editor.force_stop_recording_ui()
        self._muted_for_record = False

        self._survival_page.on_simulation_stop()
        self._survival_page.set_shared_vision(None)
        self._follow_page.slot.on_simulation_stop()
        self._follow_page.slot.set_shared_vision(None)
        self._follow_shared_vision = None
        self._combat_lt_down = False
        self._combat_rt_down = False

        for slot in self._macro_slots:
            slot.deactivate()

        self._hotkey_manager.unregister_all()

        if self._mapper is not None:
            self._mapper.set_physical_output_override(None)
            self._mapper.stop()
            self._mapper = None
        self._physical_listener = None
        if self._manager is not None:
            for i in range(CONTROLLER_COUNT):
                try:
                    self._manager.reset_all(i)
                except Exception:
                    pass
            self._manager.shutdown()
            self._manager = None

        self._active_player = 0
        self._follow_page.on_active_player_changed(0)
        self._is_running = False
        self._update_virtual_slot_labels()
        self._sync_all_status_views(force_full=True)

    # ── 實體手把掃描、錄製與事件鏈 ────────────────────────────────────

    def _resolve_phys_button_for_recorder(self, code: str) -> str | None:
        for b in self._profiles.get_physical_bindings(0):
            if b.get("physical_button") == code:
                return str(b.get("button"))
        return None

    def _on_start_macro_record(self, target: str, mute_game: bool = False) -> bool:
        if not self._is_running:
            return False
        if mute_game and self._mapper is not None:
            self._mapper.flush_physical_held_state()
            self._mapper.paused = True
            self._muted_for_record = True
        self._macro_recorder.start(target=target)
        return True

    def _on_stop_macro_record(self) -> list[MacroAction]:
        actions = self._macro_recorder.stop()
        if self._muted_for_record:
            self._muted_for_record = False
            if self._mapper is not None:
                self._mapper.paused = False
        return actions

    def _on_select_macro_slot(self, slot: MacroSlotCard) -> None:
        if slot in self._macro_slots:
            self._macro_page.select_slot_in_studio(slot, self._macro_slots)

    def _on_open_macro_editor_for_slot(self, slot: MacroSlotCard) -> None:
        if slot in self._macro_slots:
            self._macro_page.open_editor_for_slot(slot, self._macro_slots)

    def _on_macro_script_saved(self, saved_path: str) -> None:
        """雙軌工作台存檔後，自動綁定空槽並熱重載所有指向同一檔案的巨集槽位。"""
        target = Path(saved_path).resolve()
        reloaded = False

        # 若左側選中槽尚未綁定腳本，自動把剛存的腳本綁上去
        sel = self._macro_page.selected_slot
        if sel is not None and sel in self._macro_slots and not sel.script_path:
            sel.load_path(str(target))
            self._on_slot_script_changed(sel, str(target))
            reloaded = True

        for idx, slot in enumerate(self._macro_slots):
            if not slot.script_path:
                continue
            try:
                if Path(slot.script_path).resolve() == target:
                    was_running = slot.is_running
                    if was_running:
                        slot.stop(play_sound=False)
                    slot.load_path(str(target))
                    if self._is_running and slot.get_hotkey():
                        self._register_slot_hotkey(idx)
                    reloaded = True
            except Exception:
                continue
        if reloaded:
            self._sync_all_status_views(force_full=True)

    def _rescan_physical(self) -> None:
        probe = probe_physical_devices()
        hid_phys = probe["hid_physical"]
        x_slots = probe["xinput_slots"]
        if hid_phys:
            name = hid_phys[0].get("name", "HID 手把")
            self._phys_lbl.setText(f"🎮 {name[:18]} (SDL)")
            self._phys_lbl.setStyleSheet("color: #4ADE80; font-size: 12px;")
        elif x_slots:
            self._phys_lbl.setText(f"🎮 XInput Slot {x_slots[0]}")
            self._phys_lbl.setStyleSheet("color: #4ADE80; font-size: 12px;")
        else:
            self._phys_lbl.setText("🎮 未偵測到實體手把")
            self._phys_lbl.setStyleSheet("color: #8B96AD; font-size: 12px;")

    def _do_rescan(self) -> None:
        if not self._is_running:
            self._physical_slots_pre_vgem = (
                PhysicalGamepadListener.scan_connected_controllers()
                if XINPUT_AVAILABLE
                else []
            )
            self._rescan_physical()
            return

        self._rescan_physical()
        if self._mapper is None:
            return
        self._mapper.flush_physical_held_state()
        phys_slot = self._physical_slots_pre_vgem[0] if self._physical_slots_pre_vgem else 0
        new_listener = create_physical_gamepad_listener_for_current_devices(
            on_button_event=self._on_physical_button_chain,
            on_analog_event=self._on_physical_analog_chain,
            xinput_slot=phys_slot,
            physical_slots_pre_vgem=self._physical_slots_pre_vgem or None,
        )
        self._physical_listener = new_listener
        self._mapper.set_physical_listener(new_listener)
        if not (new_listener is not None and getattr(new_listener, "_running", False)):
            QMessageBox.warning(
                self, "重新連接失敗", "未偵測到可用的實體手把，請確認已連線後再試。"
            )

    def _on_physical_button_chain(self, event: PhysicalEvent) -> None:
        # 1. 即時回饋至互動手把圖發光
        code = event.code
        pressed = event.value == 1
        self._dispatcher.post(
            lambda c=code, p=pressed: self._controller_page.set_live_physical_press(c, p)
        )
        # 2. 若正在錄製巨集，同步寫入錄製器
        if self._macro_recorder.is_recording:
            self._macro_recorder.on_physical_button(event.code, event.value)
        # 3. 通知處於「連動觸發（主控開打）」的巨集槽（同步按下與放開狀態，支援「按住XX時」）
        if event.value in (0, 1) and not self._exclusive_bot_active:
            vbtn = self._resolve_phys_button_for_recorder(event.code)
            if vbtn:
                is_down = event.value == 1
                if not self._focus_paused or not is_down:
                    for slot in self._macro_slots:
                        slot.notify_active_input(vbtn, pressed=is_down)
                if is_down and not self._focus_paused:
                    self._maybe_trigger_coop_dodge(vbtn)
        if self._mapper is None:
            return
        # 4. 先分派手把熱鍵，再進 InputMapper
        self._hotkey_manager.dispatch_physical_button(
            event.code, event.value, self._dispatcher.post
        )
        self._mapper.on_physical_event(event)

    def _on_physical_analog_chain(self, state: AnalogState) -> None:
        self._phys_left_stick_raw = (int(state.left_x), int(state.left_y))
        if self._macro_recorder.is_recording:
            self._macro_recorder.on_physical_triggers(
                state.left_trigger, state.right_trigger
            )
        # 偵測主控 LT / RT 板機按下與放開狀態，支援「按下」與「按住XX時」連動觸發
        lt = int(state.left_trigger)
        rt = int(state.right_trigger)
        if not self._combat_lt_down and lt >= 128:
            self._combat_lt_down = True
            if not self._focus_paused and not self._exclusive_bot_active:
                for slot in self._macro_slots:
                    slot.notify_active_input("LT", pressed=True)
                self._maybe_trigger_coop_dodge("LT")
        elif self._combat_lt_down and lt <= 64:
            self._combat_lt_down = False
            for slot in self._macro_slots:
                slot.notify_active_input("LT", pressed=False)

        if not self._combat_rt_down and rt >= 128:
            self._combat_rt_down = True
            if not self._focus_paused and not self._exclusive_bot_active:
                for slot in self._macro_slots:
                    slot.notify_active_input("RT", pressed=True)
                self._maybe_trigger_coop_dodge("RT")
        elif self._combat_rt_down and rt <= 64:
            self._combat_rt_down = False
            for slot in self._macro_slots:
                slot.notify_active_input("RT", pressed=False)

        if self._mapper is not None:
            self._mapper.on_physical_analog(state)

    def _on_exclusive_automation_changed(self, active: bool) -> None:
        """
        祭祀等獨佔型自動化啟動／結束時，統一暫停／恢復所有其他背景功能（絕不砍掉自動跟隨執行緒）：
          - 自動跟隨：零延遲外部暫停（pause_for_macro / resume_after_macro）
          - 執行中巨集：暫停全部運行中巨集並於結束後自動恢復，同時鎖定主控開打連動與雙人同步閃避
          - 智慧保命監控：外部暫停（set_external_pause）避免喝水／防禦搶按手把
          - 實體手把透傳（InputMapper）：釋放殘留按鍵、暫停透傳並重置雙虛擬手把，防止搖桿微飄移干擾游標
        """
        if active:
            if self._exclusive_bot_active:
                return
            self._exclusive_bot_active = True
            self._follow_page.pause_for_macro("__ritual_exclusive__")
            self._survival_page.set_external_pause(True)

            self._exclusive_paused_macros = []
            for slot in self._macro_slots:
                eng = getattr(slot, "_engine", None)
                if eng is not None and eng.is_running and not eng.is_paused:
                    eng.pause()
                    self._exclusive_paused_macros.append(slot)

            if self._mapper is not None:
                self._exclusive_mapper_was_paused = bool(self._mapper.paused)
                self._mapper.flush_physical_held_state()
                self._mapper.paused = True
            if self._manager is not None:
                for i in range(CONTROLLER_COUNT):
                    try:
                        self._manager.reset_all(i)
                    except Exception:
                        pass
        else:
            if not self._exclusive_bot_active:
                return
            self._exclusive_bot_active = False
            if self._mapper is not None:
                self._mapper.paused = self._exclusive_mapper_was_paused
            for slot in self._exclusive_paused_macros:
                eng = getattr(slot, "_engine", None)
                if eng is not None and eng.is_running and eng.is_paused:
                    eng.resume()
            self._exclusive_paused_macros.clear()
            self._survival_page.set_external_pause(self._focus_paused)
            self._follow_page.resume_after_macro("__ritual_exclusive__")
        self._sync_all_status_views(force_full=True)

    # ── 綁定與熱鍵 ────────────────────────────────────────────────────

    def _reload_all_bindings(self) -> None:
        if self._mapper is None:
            return
        kb: dict[str, ButtonBinding] = {}
        stick: dict[str, StickBinding] = {}
        phys: dict[str, ButtonBinding] = {}
        for ci in range(CONTROLLER_COUNT):
            for b in self._profiles.get_bindings(ci):
                key = b["key"].lower()
                btn = b["button"]
                if btn in BUTTON_NAME_TO_CONST:
                    kb[key] = ButtonBinding(ci, BUTTON_NAME_TO_CONST[btn])
                elif btn in STICK_NAME_TO_AXIS:
                    axis, direction = STICK_NAME_TO_AXIS[btn]
                    stick[key] = StickBinding(ci, axis, direction)
            for b in self._profiles.get_physical_bindings(ci):
                btn = b["button"]
                if btn in BUTTON_NAME_TO_CONST:
                    phys[b["physical_button"]] = ButtonBinding(
                        ci, BUTTON_NAME_TO_CONST[btn]
                    )
        self._mapper.reload_bindings(kb)
        self._mapper.reload_stick_bindings(stick)
        self._mapper.reload_physical_bindings(phys)

    def _on_bindings_changed(self) -> None:
        if self._is_running:
            self._reload_all_bindings()
        self._sync_all_status_views()

    def _on_capture_start(self) -> None:
        if self._mapper is not None:
            self._mapper.paused = True

    def _on_capture_end(self) -> None:
        if self._mapper is not None:
            self._mapper.paused = False

    def _register_slot_hotkey(self, idx: int) -> None:
        if not self._is_running or not (0 <= idx < len(self._macro_slots)):
            return
        slot = self._macro_slots[idx]
        hk = slot.get_hotkey()
        if not hk:
            return
        on_rel = (
            (lambda i=idx: self._dispatcher.post(lambda ii=i: self._trigger_slot_release(ii)))
            if slot.is_hold_mode
            else None
        )
        self._hotkey_manager.register(
            hk,
            lambda i=idx: self._dispatcher.post(lambda ii=i: self._trigger_slot_press(ii)),
            on_release=on_rel,
        )

    def _register_all_hotkeys(self) -> None:
        if self._global_stop_hotkey:
            self._hotkey_manager.register(
                self._global_stop_hotkey,
                lambda: self._dispatcher.post(self._stop_all_macros),
            )
        if self._phys_route_hotkey:
            self._hotkey_manager.register(
                self._phys_route_hotkey,
                lambda: self._dispatcher.post(self._toggle_active_player),
            )
        if self._companion_interact_hotkey:
            self._hotkey_manager.register(
                self._companion_interact_hotkey,
                lambda: self._dispatcher.post(self._trigger_companion_interact),
            )
        for idx in range(len(self._macro_slots)):
            self._register_slot_hotkey(idx)

    def _on_global_hotkey_changed(self, profile_key: str, spec: str | None) -> None:
        hk_map = self._profiles.get_macro_hotkeys()
        old = hk_map.get(profile_key)
        if old:
            self._hotkey_manager.unregister(old)
        if spec:
            hk_map[profile_key] = spec
        else:
            hk_map.pop(profile_key, None)
        self._profiles.set_macro_hotkeys(hk_map)

        if profile_key == "global_stop":
            self._global_stop_hotkey = spec
        elif profile_key == "physical_route_toggle":
            self._phys_route_hotkey = spec
        elif profile_key == "companion_interact":
            self._companion_interact_hotkey = spec

        if self._is_running and spec:
            if profile_key == "global_stop":
                self._hotkey_manager.register(
                    spec, lambda: self._dispatcher.post(self._stop_all_macros)
                )
            elif profile_key == "physical_route_toggle":
                self._hotkey_manager.register(
                    spec, lambda: self._dispatcher.post(self._toggle_active_player)
                )
            elif profile_key == "companion_interact":
                self._hotkey_manager.register(
                    spec, lambda: self._dispatcher.post(self._trigger_companion_interact)
                )

        if spec:
            cross = [
                (a, b, s)
                for a, b, s in find_hotkey_conflicts(self._profiles)
                if profile_key in (a, b)
            ]
            if cross:
                others = ", ".join(b if a == profile_key else a for a, b, _ in cross)
                QMessageBox.warning(
                    self,
                    "熱鍵衝突提醒",
                    f"熱鍵 [{format_hotkey_display(spec)}] 與以下功能重複：{others}",
                )
        self._sync_all_status_views()

    # ── 切換主控 (F9)、跟隨禮讓與巨集槽位管理 ─────────────────────────

    def _toggle_active_player(self) -> None:
        """
        一鍵切換主控角色（P1 ↔ P2）：
          1. 實體手把映射切至新的主控虛擬手把（P1=ctrl 0 / P2=ctrl 1）
          2. 同時自動將自動跟隨方向切換為另一隻角色跟隨主控（P2→P1 ↔ P1→P2）
        """
        if not self._is_running or self._mapper is None:
            return
        self._mapper.flush_physical_held_state()
        self._active_player = 1 - self._active_player
        self._mapper.set_physical_output_override(1 if self._active_player == 1 else None)
        self._follow_page.on_active_player_changed(self._active_player)
        if self._active_player == 1:
            play_switch_to_p2()
        else:
            play_switch_to_p1()
        self._sync_all_status_views()

    def _toggle_follow(self) -> None:
        self._follow_page.toggle_follow()

    def _toggle_survival_monitor(self) -> None:
        self._survival_page.toggle_monitoring()

    def _trigger_companion_interact(self) -> None:
        """免切換主控：直接向目前副手（1 - active_player）送出一次 A 鍵互動（進門／撿物／拉人）。"""
        if not self._is_running or self._manager is None:
            return
        comp = 1 - self._active_player
        btn_a = BUTTON_NAME_TO_CONST["A"]
        mgr = self._manager
        try:
            mgr.press_button(comp, btn_a)
        except Exception as exc:
            logger.warning("[AppWindow] 副手互動 press 失敗：%s", exc)
            return

        def _release() -> None:
            if self._manager is mgr:
                try:
                    mgr.release_button(comp, btn_a)
                except Exception:
                    pass

        self._stats.companion_interacts += 1
        QTimer.singleShot(75, _release)
        self._refresh_session_stats_ui()

    def _maybe_trigger_coop_dodge(self, pressed_vbtn: str) -> None:
        """若啟用雙人同步閃避且主控按下翻滾鍵，擷取主控當前左搖桿方向並排程副手同向翻滾躲招。"""
        if not self._coop_dodge_enabled or not self._is_running:
            return
        if pressed_vbtn != self._coop_dodge_trigger_btn:
            return
        now = time.monotonic()
        if (now - self._last_coop_dodge_at) < max(0.2, self._coop_dodge_cd_sec):
            return
        self._last_coop_dodge_at = now
        lx, ly = self._phys_left_stick_raw
        dodge_vec = compute_dodge_stick_vector(lx, ly)
        self._dispatcher.post(lambda v=dodge_vec: self._execute_coop_dodge_on_main(v))

    def _execute_coop_dodge_on_main(
        self, dodge_vec: tuple[float, float] | None = None
    ) -> None:
        if not self._is_running or self._manager is None:
            return
        comp = 1 - self._active_player
        btn_name = self._coop_dodge_comp_btn
        delay = max(0, int(self._coop_dodge_delay_ms))
        mgr = self._manager
        self._stats.coop_dodges += 1

        def _fire_dodge_button() -> None:
            if self._manager is not mgr or not self._is_running:
                return
            if btn_name in TRIGGER_BUTTON_NAMES:
                side = TRIGGER_BUTTON_NAMES[btn_name]
                try:
                    mgr.set_trigger(comp, side, 255)
                except Exception:
                    return
                QTimer.singleShot(
                    75,
                    lambda: mgr.set_trigger(comp, side, 0) if self._manager is mgr else None,
                )
            else:
                btn_c = BUTTON_NAME_TO_CONST.get(btn_name)
                if btn_c is None:
                    return
                try:
                    mgr.press_button(comp, btn_c)
                except Exception:
                    return
                QTimer.singleShot(
                    75,
                    lambda: mgr.release_button(comp, btn_c) if self._manager is mgr else None,
                )

        def _finish_dodge_stick() -> None:
            if self._manager is mgr and self._is_running:
                try:
                    mgr.joystick_move(comp, 0.0, 0.0, stick="left")
                except Exception:
                    pass
            self._follow_page.resume_after_macro("__coop_dodge__")

        def _do_press() -> None:
            if self._manager is not mgr or not self._is_running:
                return
            if dodge_vec is not None:
                # 短暫禮讓自動跟隨（零延遲暫停旗標）並將副手左搖桿推向與主控一致的方向
                self._follow_page.pause_for_macro("__coop_dodge__")
                try:
                    mgr.joystick_move(comp, dodge_vec[0], dodge_vec[1], stick="left")
                except Exception:
                    pass
                # 預留 18ms 讓遊戲吃入副手朝向後再按下翻滾鍵，150ms 後釋放搖桿並恢復跟隨
                QTimer.singleShot(18, _fire_dodge_button)
                QTimer.singleShot(150, _finish_dodge_stick)
            else:
                _fire_dodge_button()

        if delay > 0:
            QTimer.singleShot(delay, _do_press)
        else:
            _do_press()
        self._refresh_session_stats_ui()

    def _on_macro_cycle_start(
        self, owner_id: str, controllers: set[int], pause_follow: bool = True
    ) -> None:
        self._stats.macro_cycles += 1
        companion_ctrl = 1 - self._active_player
        # 僅在巨集確實需要禮讓左搖桿（如含搖桿動作或手動選「暫停跟隨」）時零延遲暫停，絕不砍執行緒；
        # 純按鍵巨集設為「邊走邊放 / 智慧協同」時完全不干擾自動跟隨！
        if pause_follow and companion_ctrl in controllers:
            self._follow_page.pause_for_macro(owner_id)
        for ci in controllers:
            self._controller_gate.claim(ci, "macro", owner_id)
        self._sync_all_status_views()

    def _on_macro_cycle_end(self, owner_id: str, controllers: set[int]) -> None:
        for ci in controllers:
            self._controller_gate.release(ci, "macro", owner_id)
        self._follow_page.resume_after_macro(owner_id)
        self._sync_all_status_views()

    def _stop_all_macros(self) -> None:
        self._ritual_page.stop_bot()
        self._craft_page.stop_bot()
        self._waystone_page.stop_bot()
        self._stash_sorter_page.stop_bot()
        any_running = any(s.is_running for s in self._macro_slots)
        for slot in self._macro_slots:
            slot.stop(play_sound=False)
        self._follow_page.clear_macro_pauses()
        if any_running:
            play_macro_off()
        self._sync_all_status_views()

    def _trigger_slot_press(self, slot_idx: int) -> None:
        if 0 <= slot_idx < len(self._macro_slots):
            self._macro_slots[slot_idx].on_hotkey_press()

    def _trigger_slot_release(self, slot_idx: int) -> None:
        if 0 <= slot_idx < len(self._macro_slots):
            self._macro_slots[slot_idx].on_hotkey_release()

    def _init_macro_slots_from_profile(self) -> None:
        saved_scripts = self._profiles.get_macro_scripts()
        saved_hk = self._profiles.get_macro_hotkeys()
        max_idx = 1
        for k in list(saved_scripts.keys()) + list(saved_hk.keys()):
            if k.startswith("slot_"):
                try:
                    max_idx = max(max_idx, int(k.split("_")[1]))
                except ValueError:
                    pass
        count = min(_MAX_MACRO_SLOTS, max(2, max_idx + 1))
        for _ in range(count):
            self._add_macro_slot()
        if self._macro_slots:
            self._on_select_macro_slot(self._macro_slots[0])

    def _add_macro_slot(self) -> None:
        if len(self._macro_slots) >= _MAX_MACRO_SLOTS:
            return
        idx = len(self._macro_slots)
        card = MacroSlotCard(
            idx,
            dispatcher=self._dispatcher,
            get_active_player=lambda: self._active_player,
            on_remove=self._remove_macro_slot,
            on_capture_start=self._on_capture_start,
            on_capture_end=self._on_capture_end,
            controller_gate=self._controller_gate,
            on_macro_cycle_start=self._on_macro_cycle_start,
            on_macro_cycle_end=self._on_macro_cycle_end,
            on_edit_script=self._macro_page.open_script_in_editor,
            on_select_slot=self._on_select_macro_slot,
            on_open_editor=self._on_open_macro_editor_for_slot,
            on_status_changed=self._sync_all_status_views,
        )
        card.on_hotkey_changed = lambda k, s=card: self._on_slot_hotkey_changed(s, k)
        card.on_script_path_changed = lambda p, s=card: self._on_slot_script_changed(s, p)
        card.on_target_changed = lambda tgt, s=card: self._on_slot_target_changed(s, tgt)

        self._macro_slots.append(card)
        self._macro_page.rebuild_slot_grid(self._macro_slots)

        saved_hk = self._profiles.get_macro_hotkeys().get(f"slot_{idx}")
        if saved_hk:
            card.set_hotkey_display(saved_hk)
        saved_path = self._profiles.get_macro_scripts().get(f"slot_{idx}")
        if saved_path:
            card.load_path(saved_path)

        saved_targets = self._profiles.get_macro_targets()
        if f"slot_{idx}" in saved_targets:
            card.set_target_override(saved_targets[f"slot_{idx}"])
        else:
            # 向後相容：從舊版 macro_controllers 對應至 target 覆寫
            saved_ctrls = self._profiles.get_macro_controllers()
            if f"slot_{idx}" in saved_ctrls:
                card.set_target_override(
                    target_from_controller_index(saved_ctrls[f"slot_{idx}"])
                )

        if self._is_running and self._manager is not None:
            card.activate(self._manager)
            self._register_slot_hotkey(idx)

        self._refresh_macro_slot_count()
        self._sync_all_status_views(force_full=True)

    def _remove_macro_slot(self, slot: MacroSlotCard) -> None:
        if slot not in self._macro_slots:
            return
        hk = slot.get_hotkey()
        if hk:
            self._hotkey_manager.unregister(hk)
        slot.deactivate()
        self._macro_slots.remove(slot)
        slot.hide()
        slot.setParent(None)
        slot.deleteLater()
        self._macro_page.rebuild_slot_grid(self._macro_slots)

        new_hk = {
            k: v
            for k, v in self._profiles.get_macro_hotkeys().items()
            if not k.startswith("slot_")
        }
        new_scripts: dict = {}
        new_targets: dict[str, str | None] = {}
        for i, s in enumerate(self._macro_slots):
            s.update_slot_number(i)
            if s.get_hotkey():
                new_hk[f"slot_{i}"] = s.get_hotkey()
            if s.script_path:
                new_scripts[f"slot_{i}"] = macro_script_to_relative(s.script_path)
            new_targets[f"slot_{i}"] = s.get_target_override()
        self._profiles.set_macro_hotkeys(new_hk)
        self._profiles.set_macro_scripts(new_scripts)
        self._profiles.set_macro_targets(new_targets)
        if self._is_running:
            self._hotkey_manager.unregister_all()
            self._register_all_hotkeys()
            self._follow_page.slot.reregister_follow_hotkey_if_active()
        self._refresh_macro_slot_count()
        if self._macro_page.selected_slot is slot:
            if self._macro_slots:
                self._on_select_macro_slot(self._macro_slots[0])
            else:
                self._macro_page.clear_selected_slot()
        self._sync_all_status_views(force_full=True)

    def _on_slot_hotkey_changed(self, slot: MacroSlotCard, key_str: str | None) -> None:
        if slot not in self._macro_slots:
            return
        idx = self._macro_slots.index(slot)
        hotkeys = self._profiles.get_macro_hotkeys()
        old = hotkeys.get(f"slot_{idx}")
        if old:
            self._hotkey_manager.unregister(old)
        if key_str:
            hotkeys[f"slot_{idx}"] = key_str
        else:
            hotkeys.pop(f"slot_{idx}", None)
        self._profiles.set_macro_hotkeys(hotkeys)

        if key_str:
            my_label = f"macro_slot_{idx}"
            cross = [
                (a, b, s)
                for a, b, s in find_hotkey_conflicts(self._profiles)
                if my_label in (a, b)
            ]
            if cross:
                others = ", ".join(b if a == my_label else a for a, b, _ in cross)
                QMessageBox.warning(
                    self,
                    "熱鍵衝突提醒",
                    f"巨集槽 #{idx + 1} 熱鍵 [{format_hotkey_display(key_str)}] 與以下功能重複：{others}",
                )
        if self._is_running and key_str:
            self._register_slot_hotkey(idx)
        self._sync_all_status_views()

    def _on_slot_script_changed(self, slot: MacroSlotCard, path: str | None) -> None:
        if slot not in self._macro_slots:
            return
        idx = self._macro_slots.index(slot)
        scripts = self._profiles.get_macro_scripts()
        if path:
            scripts[f"slot_{idx}"] = macro_script_to_relative(path)
        else:
            scripts.pop(f"slot_{idx}", None)
        self._profiles.set_macro_scripts(scripts)
        # 腳本可能從一般模式變為 hold 模式，重新註冊熱鍵以掛上／卸除 on_release
        if self._is_running and slot.get_hotkey():
            self._register_slot_hotkey(idx)
        self._sync_all_status_views()

    def _on_slot_target_changed(self, slot: MacroSlotCard, target: str | None) -> None:
        if slot not in self._macro_slots:
            return
        idx = self._macro_slots.index(slot)
        targets = self._profiles.get_macro_targets()
        targets[f"slot_{idx}"] = target
        self._profiles.set_macro_targets(targets)
        self._sync_all_status_views()

    def _refresh_macro_slot_count(self) -> None:
        n = len(self._macro_slots)
        self._macro_page.slot_count_lbl.setText(
            f"{n} / {_MAX_MACRO_SLOTS} 個槽位" + ("（已滿）" if n >= _MAX_MACRO_SLOTS else "")
        )
        self._macro_page.add_slot_btn.setEnabled(n < _MAX_MACRO_SLOTS)

    # ── 設定檔與迷你 HUD 操作 ─────────────────────────────────────────

    def _save_all_profile_settings(self) -> None:
        self._follow_page.slot.flush_pending_save()
        self._survival_page.flush_pending_save()
        self._profiles.save()
        QMessageBox.information(self, "已儲存", f"所有設定已寫入：\n{self._profiles.path}")

    def _reload_profile_from_disk(self) -> None:
        try:
            self._profiles.reload_from_disk()
        except Exception as exc:
            QMessageBox.critical(self, "載入失敗", str(exc))
            return
        self._apply_profile_to_ui()
        QMessageBox.information(self, "已重新載入", "已從 profiles.json 重新載入並更新介面。")

    def _export_profile_json(self) -> None:
        self._follow_page.slot.flush_pending_save()
        path, _ = QFileDialog.getSaveFileName(
            self, "匯出設定檔", "Auto_POE2_profiles_backup.json", "JSON (*.json)"
        )
        if not path:
            return
        try:
            self._profiles.export_to_path(Path(path))
            QMessageBox.information(self, "匯出成功", f"設定已匯出至：\n{path}")
        except Exception as exc:
            QMessageBox.critical(self, "匯出失敗", str(exc))

    def _import_profile_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "匯入設定檔", str(self._profiles.path.parent), "JSON (*.json)"
        )
        if not path:
            return
        try:
            self._profiles.import_from_path(Path(path))
        except Exception as exc:
            QMessageBox.critical(self, "匯入失敗", str(exc))
            return
        self._apply_profile_to_ui()
        QMessageBox.information(self, "匯入完成", "設定檔已成功匯入並套用。")

    def _apply_profile_to_ui(self) -> None:
        self._controller_page.reload_from_profile()
        self._follow_page.slot.reload_ui_from_profile()
        self._survival_page.reload_ui_from_profile()
        self._ritual_page.reload_ui_from_profile()
        self._craft_page.reload_ui_from_profile()
        self._waystone_page.reload_ui_from_profile()
        self._stash_sorter_page.reload_ui_from_profile()
        saved_hk = self._profiles.get_macro_hotkeys()
        self._global_stop_hotkey = (
            normalize_hotkey_spec(str(saved_hk.get("global_stop", ""))) or None
        )
        self._phys_route_hotkey = (
            normalize_hotkey_spec(str(saved_hk.get("physical_route_toggle", ""))) or None
        )
        self._companion_interact_hotkey = (
            normalize_hotkey_spec(str(saved_hk.get("companion_interact", ""))) or None
        )
        self._macro_page.row_global_stop.set_value(self._global_stop_hotkey)
        self._macro_page.row_phys_route.set_value(self._phys_route_hotkey)
        self._macro_page.row_companion_interact.set_value(self._companion_interact_hotkey)
        self._rebuild_macro_slots_from_profile()
        self._restore_app_settings()
        self._restore_hud_settings()
        self._refresh_build_profile_combo()
        if self._is_running:
            self._reload_all_bindings()
            self._hotkey_manager.unregister_all()
            self._register_all_hotkeys()
            self._follow_page.slot.reregister_follow_hotkey_if_active()
        self._sync_all_status_views()

    def _rebuild_macro_slots_from_profile(self) -> None:
        self._macro_page.clear_selected_slot()
        for slot in list(self._macro_slots):
            slot.deactivate()
            slot.hide()
            slot.setParent(None)
            slot.deleteLater()
        self._macro_slots.clear()
        self._macro_page.rebuild_slot_grid(self._macro_slots)
        self._init_macro_slots_from_profile()

    # ── 多流派設定檔管理 ──────────────────────────────────────────────

    def _refresh_build_profile_combo(self) -> None:
        self._suppress_profile_combo = True
        try:
            self._build_profile_combo.clear()
            cur_p = self._profiles.path.resolve()
            sel = 0
            for idx, (name, path) in enumerate(self._profiles.list_named_profiles()):
                self._build_profile_combo.addItem(f"📂 {name}", str(path))
                if path.resolve() == cur_p:
                    sel = idx
            self._build_profile_combo.setCurrentIndex(sel)
            is_default = self._profiles.current_profile_name() == DEFAULT_PROFILE_NAME
            self._del_profile_btn.setEnabled(not is_default)
        finally:
            self._suppress_profile_combo = False

    def _on_build_profile_selected(self, idx: int) -> None:
        if self._suppress_profile_combo or idx < 0:
            return
        path_str = self._build_profile_combo.currentData()
        if not path_str:
            return
        target = Path(str(path_str))
        if target.resolve() == self._profiles.path.resolve():
            return
        self._follow_page.slot.flush_pending_save()
        self._survival_page.flush_pending_save()
        try:
            self._profiles.switch_profile(target)
        except Exception as exc:
            QMessageBox.critical(self, "切換流派失敗", str(exc))
            self._refresh_build_profile_combo()
            return
        self._apply_profile_to_ui()

    def _create_new_build_profile(self) -> None:
        name, ok = QInputDialog.getText(
            self,
            "新增流派設定檔",
            "將複製目前所有巨集、保命、跟隨與熱鍵設定為新配置，請輸入名稱：",
        )
        if not ok or not name.strip():
            return
        self._follow_page.slot.flush_pending_save()
        self._survival_page.flush_pending_save()
        try:
            self._profiles.create_profile_from_current(name.strip())
        except Exception as exc:
            QMessageBox.warning(self, "建立失敗", str(exc))
            return
        self._refresh_build_profile_combo()

    def _delete_current_build_profile(self) -> None:
        name = self._profiles.current_profile_name()
        if name == DEFAULT_PROFILE_NAME:
            return
        ans = QMessageBox.question(
            self,
            "刪除流派配置",
            f"確定要刪除自訂流派設定檔「{name}」並切回預設配置嗎？",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            self._profiles.delete_named_profile(self._profiles.path)
        except Exception as exc:
            QMessageBox.warning(self, "刪除失敗", str(exc))
            return
        self._apply_profile_to_ui()

    # ── 前景保護、系統匣與實戰統計 ────────────────────────────────────

    def _restore_app_settings(self) -> None:
        cfg = self._profiles.get_app_settings()
        self._settings_page.load_app_settings(cfg)
        self._reload_app_settings_cache()

    def _on_settings_guard_changed(self) -> None:
        cfg = dict(self._profiles.get_app_settings())
        cfg.update(self._settings_page.collect_guard_settings())
        self._profiles.set_app_settings(cfg, persist=True)
        self._reload_app_settings_cache()

    def _reload_app_settings_cache(self) -> None:
        cfg = self._profiles.get_app_settings()
        capture_mon = str(cfg.get("capture_monitor", "auto") or "auto")
        self._only_when_game_focused = bool(cfg.get("only_when_game_focused", False))
        self._game_window_keyword = str(cfg.get("game_window_keyword", "Path of Exile"))
        self._minimize_to_tray = bool(cfg.get("minimize_to_tray", False))
        self._coop_dodge_enabled = bool(cfg.get("coop_dodge_enabled", False))
        self._coop_dodge_trigger_btn = str(cfg.get("coop_dodge_trigger_button", "B"))
        self._coop_dodge_comp_btn = str(cfg.get("coop_dodge_companion_button", "B"))
        self._coop_dodge_delay_ms = int(cfg.get("coop_dodge_delay_ms", 40))
        self._coop_dodge_cd_sec = float(cfg.get("coop_dodge_cooldown_sec", 0.8))
        if self._follow_shared_vision is not None:
            self._follow_shared_vision.set_capture_target(
                capture_mon, game_window_keyword=self._game_window_keyword
            )
        self._survival_page.set_capture_target(
            capture_mon, game_window_keyword=self._game_window_keyword
        )
        if not self._only_when_game_focused and self._focus_paused:
            self._set_focus_paused(False)

    def _poll_foreground_focus(self) -> None:
        if not self._is_running or not self._only_when_game_focused:
            if self._focus_paused:
                self._set_focus_paused(False)
            return
        in_game = is_game_window_foreground(self._game_window_keyword)
        if not in_game and not self._focus_paused:
            self._set_focus_paused(True)
        elif in_game and self._focus_paused:
            self._set_focus_paused(False)

    def _set_focus_paused(self, paused: bool) -> None:
        self._focus_paused = bool(paused)
        if self._focus_paused:
            self._follow_page.pause_for_macro("__focus__")
            self._survival_page.set_external_pause(True)
        else:
            self._survival_page.set_external_pause(self._exclusive_bot_active)
            self._follow_page.resume_after_macro("__focus__")
        self._refresh_session_stats_ui()
        self._sync_all_status_views()

    def _on_follow_state_sample(self, state) -> None:
        self._stats.record_follow_status(state.status)

    def _reset_session_stats(self) -> None:
        self._stats.reset(running=self._is_running)
        self._refresh_session_stats_ui()

    def _refresh_session_stats_ui(self) -> None:
        snap = self._survival_page.last_snapshot
        life_cnt = snap.life_triggers if snap is not None else 0
        mana_cnt = snap.mana_triggers if snap is not None else 0
        txt = (
            f"⏱ {self._stats.elapsed_str()}"
            f" · 🧭 {self._stats.follow_direct_ratio_text()}"
            f" · 🔓 脫困 {self._stats.stuck_recoveries}"
            f" · 🧪 保命 {life_cnt + mana_cnt}"
            f" · 🤸 閃避 {self._stats.coop_dodges}"
            f" · 🎬 巨集 {self._stats.macro_cycles}"
        )
        self._dashboard.update_session_stats(txt, focus_paused=self._focus_paused)

    @staticmethod
    def _build_tray_icon() -> QIcon:
        ico = load_app_icon()
        if not ico.isNull():
            return ico
        pm = QPixmap(32, 32)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(QColor("#141820"))
        p.setPen(QColor("#D8A956"))
        p.drawEllipse(2, 2, 28, 28)
        p.setBrush(QColor("#D8A956"))
        p.drawEllipse(10, 10, 12, 12)
        p.end()
        return QIcon(pm)

    def _setup_system_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(self._build_tray_icon(), self)
        tray.setToolTip("Auto_POE2 2.0 — Co-op Companion")
        menu = QMenu(self)
        menu.addAction("顯示主視窗", self._restore_from_tray)
        menu.addAction("⇄ 切換主控 (P1↔P2)", self._toggle_active_player)
        menu.addAction("🖥 顯示／隱藏迷你 HUD", self._toggle_hud_quick)
        menu.addAction("↻ 重啟程式", self._restart_application)
        menu.addSeparator()
        menu.addAction("退出程式", self._quit_from_tray)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray = tray

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.DoubleClick,
            QSystemTrayIcon.ActivationReason.Trigger,
        ):
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _restart_application(self) -> None:
        """安全停止模擬、儲存設定並重新啟動新執行個體（自動回到目前分頁）。"""
        self._ritual_page.stop_bot()
        self._ritual_page.shutdown_hotkeys()
        self._craft_page.stop_bot()
        self._craft_page.shutdown_hotkeys()
        self._waystone_page.stop_bot()
        self._waystone_page.shutdown_hotkeys()
        self._stash_sorter_page.stop_bot()
        self._stash_sorter_page.shutdown_hotkeys()
        self._follow_page.slot.flush_pending_save()
        self._survival_page.flush_pending_save()
        self._stop_simulation()

        cmd = build_restart_command(page=self._current_page_key)
        kwargs: dict = {"cwd": str(app_base_dir()), "close_fds": True}
        if sys.platform == "win32":
            kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        try:
            subprocess.Popen(cmd, **kwargs)
        except Exception as exc:
            QMessageBox.critical(self, "重啟失敗", f"無法重新啟動程式：{exc}")
            return

        if self._tray is not None:
            self._tray.hide()
        self._hud.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _quit_from_tray(self) -> None:
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def changeEvent(self, event: QEvent) -> None:
        if (
            event.type() == QEvent.Type.WindowStateChange
            and self.isMinimized()
            and self._minimize_to_tray
            and self._tray is not None
        ):
            QTimer.singleShot(0, self.hide)
        super().changeEvent(event)

    def _restore_hud_settings(self) -> None:
        cfg = self._profiles.get_hud_settings()
        self._hud_enabled = bool(cfg.get("visible", True))
        click_through = bool(cfg.get("click_through", False))
        compact = bool(cfg.get("compact", False))
        self._hud.restore_position(int(cfg.get("x", 28)), int(cfg.get("y", 22)))
        self._hud.set_click_through(click_through)
        self._hud.set_compact_mode(compact)
        for cb, val in (
            (self._settings_page.hud_show_cb, self._hud_enabled),
            (self._settings_page.hud_pass_cb, click_through),
            (self._settings_page.hud_compact_cb, compact),
        ):
            cb.blockSignals(True)
            cb.setChecked(val)
            cb.blockSignals(False)
        self._sync_hud_controls()

    def _save_hud_settings(self, **updates) -> None:
        cfg = dict(self._profiles.get_hud_settings())
        cfg.update(updates)
        self._profiles.set_hud_settings(cfg, persist=True)

    def _sync_hud_controls(self) -> None:
        vis = self._hud.isVisible()
        self._rail_hud_btn.setText("🖥 隱藏迷你 HUD" if vis else "🖥 顯示迷你 HUD")

    def _on_hud_visibility_toggled(self, visible: bool) -> None:
        self._hud_enabled = bool(visible)
        if self._hud_enabled:
            self._hud.show()
        else:
            self._hud.hide()
        self._save_hud_settings(visible=self._hud_enabled)
        self._sync_hud_controls()

    def _on_hud_click_through_toggled(self, enabled: bool) -> None:
        self._hud.set_click_through(enabled)
        self._save_hud_settings(click_through=bool(enabled))

    def _on_hud_compact_toggled(self, enabled: bool) -> None:
        self._hud.set_compact_mode(enabled)
        self._save_hud_settings(compact=bool(enabled))
        self._sync_all_status_views()

    def _on_hud_position_changed(self, x: int, y: int) -> None:
        self._save_hud_settings(x=int(x), y=int(y))

    def _toggle_hud_quick(self) -> None:
        new_vis = not self._hud.isVisible()
        self._settings_page.hud_show_cb.blockSignals(True)
        self._settings_page.hud_show_cb.setChecked(new_vis)
        self._settings_page.hud_show_cb.blockSignals(False)
        self._on_hud_visibility_toggled(new_vis)

    # ── 全局狀態同步（側邊欄 + 儀表板 + 迷你 HUD）──────────────────────

    def _update_virtual_slot_labels(self) -> None:
        for i in range(CONTROLLER_COUNT):
            txt = f"控制器 {i + 1}（已啟動）" if self._is_running else f"控制器 {i + 1}"
            self._controller_page.update_slot_label(i, txt)

    def _sync_all_status_views(self, *, force_full: bool = False) -> None:
        win_visible = self.isVisible() and not self.isMinimized()
        hud_visible = self._hud.isVisible()
        if not force_full and not win_visible and not hud_visible:
            return

        route_hk_disp = (
            format_hotkey_display(self._phys_route_hotkey)
            if self._phys_route_hotkey
            else ""
        )
        stop_hk_disp = (
            format_hotkey_display(self._global_stop_hotkey)
            if self._global_stop_hotkey
            else ""
        )

        # 1. 左側導覽列（僅狀態變更或視窗可見時更新，避免每秒重跑 QSS）
        if force_full or win_visible:
            if self._last_rail_running is not self._is_running:
                self._last_rail_running = self._is_running
                if self._is_running:
                    self._rail_status_lbl.setText("● 運行中")
                    self._rail_status_lbl.setStyleSheet(
                        "color: #4ADE80; font-weight: 700; font-size: 12px;"
                    )
                    self._start_btn.setText("⏹  停止模擬")
                    set_button_variant(self._start_btn, "danger")
                else:
                    self._rail_status_lbl.setText("● 已停止")
                    self._rail_status_lbl.setStyleSheet(
                        "color: #F87171; font-weight: 700; font-size: 12px;"
                    )
                    self._start_btn.setText("▶  啟動模擬")
                    set_button_variant(self._start_btn, "gold")

            self._rail_switch_btn.setEnabled(self._is_running)
            hk_suffix = f" [{route_hk_disp}]" if route_hk_disp else ""
            active_lbl = "P2" if self._active_player == 1 else "P1"
            sw_txt = f"⇄ 主控：{active_lbl}{hk_suffix}"
            if self._rail_switch_btn.text() != sw_txt:
                self._rail_switch_btn.setText(sw_txt)
            set_button_variant(
                self._rail_switch_btn, "gold" if self._active_player == 1 else ""
            )

        fslot = self._follow_page.slot
        follow_active = fslot.is_follow_running
        if fslot.is_follow_running:
            follow_hud = f"跟隨 {fslot.status_summary_line().lstrip('● ')}"
        elif fslot.is_paused_for_macro:
            follow_hud = f"跟隨 {fslot.direction_short} 禮讓中"
        else:
            follow_hud = f"跟隨 {fslot.direction_short} 待命"

        macro_items = [s.summary_dict() for s in self._macro_slots]
        active_macros: list[str] = []
        for m in macro_items:
            if not m["running"]:
                continue
            cd = float(m.get("countdown", 0.0))
            if cd > 0.0:
                active_macros.append(f"#{m['index'] + 1}({cd:.0f}s)")
            else:
                active_macros.append(f"#{m['index'] + 1}")
        macro_hud = f"巨集: {' '.join(active_macros)}" if active_macros else "巨集: 待命"
        surv_hud, surv_alert = self._survival_page.summary_for_hud()

        # 2～6. 儀表板與備忘同步（僅當總覽頁可見或 force_full 時執行，並對子列表做變更比對）
        dash_visible = force_full or (win_visible and self._current_page_key == "dashboard")
        if dash_visible:
            def _owner_txt(ci: int) -> str:
                if not self._is_running:
                    return "未啟動"
                owner = self._controller_gate.owner(ci)
                if owner is not None:
                    kind, oid = owner
                    if kind == "macro":
                        return f"巨集執行 ({oid})"
                    if kind == "follow":
                        return f"跟隨中 ({fslot.direction_short})"
                if ci == self._active_player:
                    return "實體手把主控"
                if fslot.is_paused_for_macro:
                    return "跟隨禮讓中"
                return "副手待命"

            p1_kb = len(self._profiles.get_bindings(0))
            p1_ph = len(self._profiles.get_physical_bindings(0))
            p2_kb = len(self._profiles.get_bindings(1))
            p2_ph = len(self._profiles.get_physical_bindings(1))
            self._dashboard.update_controllers(
                p1_owner=_owner_txt(0),
                p2_owner=_owner_txt(1),
                p1_meta=f"鍵盤 {p1_kb} 綁定 · 實體 {p1_ph} 綁定",
                p2_meta=f"鍵盤 {p2_kb} 綁定 · 實體 {p2_ph} 綁定",
                active_player=self._active_player,
                route_hotkey_text=route_hk_disp,
                sim_running=self._is_running,
            )
            self._dashboard.update_follow_card(
                sim_running=self._is_running,
                running=fslot.is_follow_running,
                paused_for_macro=fslot.is_paused_for_macro,
                active_player=self._active_player,
                info_text=fslot.status_summary_line(),
                hotkey_text=fslot.hotkey_display,
            )

            remark_map = self._profiles.get_hotkey_remark_map()
            remarks_list = self._profiles.get_hardware_remarks()

            def _rem_for(spec: str | None) -> str:
                if not spec:
                    return ""
                return remark_map.get(spec.strip().lower(), "")

            self._macro_page.row_global_stop.set_remark(_rem_for(self._global_stop_hotkey))
            self._macro_page.row_phys_route.set_remark(_rem_for(self._phys_route_hotkey))
            self._macro_page.row_companion_interact.set_remark(
                _rem_for(self._companion_interact_hotkey)
            )
            fslot.set_hotkey_remark(_rem_for(fslot.hotkey_spec))
            for slot in self._macro_slots:
                slot.set_remark(_rem_for(slot.get_hotkey()))

            macros_sig = (self._is_running, tuple(tuple(sorted(m.items())) for m in macro_items))
            if force_full or macros_sig != self._last_dash_macros_sig:
                self._last_dash_macros_sig = macros_sig
                self._dashboard.update_macro_summary(macro_items, sim_running=self._is_running)

            interact_hk_disp = (
                format_hotkey_display(self._companion_interact_hotkey)
                if self._companion_interact_hotkey
                else ""
            )
            hk_rows = [
                ("切換主控 (P1↔P2)", route_hk_disp or "未設定", _rem_for(self._phys_route_hotkey)),
                ("自動跟隨開關", fslot.hotkey_display, _rem_for(fslot.hotkey_spec)),
                ("副手互動 (A)", interact_hk_disp or "未設定", _rem_for(self._companion_interact_hotkey)),
                ("祭祀快速選貨", self._ritual_page.hotkey_display, _rem_for(self._ritual_page.hotkey_spec)),
                ("半自動做裝", self._craft_page.hotkey_display, _rem_for(self._craft_page.hotkey_spec)),
                ("全局停止巨集", stop_hk_disp or "未設定", _rem_for(self._global_stop_hotkey)),
            ]
            hk_sig = tuple(hk_rows)
            if force_full or hk_sig != self._last_dash_hk_sig:
                self._last_dash_hk_sig = hk_sig
                self._dashboard.update_hotkey_cheat_sheet(hk_rows)

            rem_sig = tuple((r.get("physical", ""), r.get("key", ""), r.get("note", "")) for r in remarks_list)
            if force_full or rem_sig != self._last_dash_remarks_sig:
                self._last_dash_remarks_sig = rem_sig
                self._dashboard.update_hardware_remarks(remarks_list)

            self._dashboard.update_survival_status(
                sim_running=self._is_running,
                monitoring=self._survival_page.is_monitoring,
                summary_text=surv_hud,
                alert_active=surv_alert,
            )

        # 7. 迷你置頂 HUD（僅當 HUD 可見時更新）
        if hud_visible:
            hint_parts = [f"{fslot.hotkey_display}跟隨"]
            if route_hk_disp:
                hint_parts.append(f"{route_hk_disp}切主控")
            if stop_hk_disp:
                hint_parts.append(f"{stop_hk_disp}急停")
            self._hud.update_state(
                sim_running=self._is_running,
                active_player=self._active_player,
                follow_summary=follow_hud,
                follow_active=follow_active,
                macro_summary=macro_hud,
                macro_active=bool(active_macros),
                survival_summary=surv_hud,
                survival_alert=surv_alert,
                hotkey_hint=" · ".join(hint_parts),
            )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_all_status_views(force_full=True)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._ritual_page.stop_bot()
        self._ritual_page.shutdown_hotkeys()
        self._craft_page.stop_bot()
        self._craft_page.shutdown_hotkeys()
        self._waystone_page.stop_bot()
        self._waystone_page.shutdown_hotkeys()
        self._stash_sorter_page.stop_bot()
        self._stash_sorter_page.shutdown_hotkeys()
        self._follow_page.slot.flush_pending_save()
        self._survival_page.flush_pending_save()
        self._stop_simulation()
        if self._tray is not None:
            self._tray.hide()
        self._hud.close()
        super().closeEvent(event)
