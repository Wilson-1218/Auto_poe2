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
from pathlib import Path
from typing import Optional

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from automation.macro_engine import MacroAction, target_from_controller_index
from automation.macro_recorder import MacroRecorder
from core.constants import BUTTON_NAME_TO_CONST, STICK_NAME_TO_AXIS
from core.controller_gate import ControllerGate
from core.feedback_sound import (
    play_macro_off,
    play_switch_to_p1,
    play_switch_to_p2,
)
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
from core.platform import is_admin
from core.profile_manager import (
    CONTROLLER_COUNT,
    ProfileManager,
    macro_script_to_relative,
)
from ui.controller_page import ControllerPage
from ui.dashboard_page import DashboardPage
from ui.follow_page import FollowPage
from ui.macro_page import MacroCenterPage, MacroSlotCard
from ui.mini_hud import MiniHudOverlay
from ui.qt_utils import (
    MainThreadDispatcher,
    make_card,
    make_divider,
    make_label,
    repolish,
    set_button_variant,
)
from ui.settings_page import SettingsPage
from ui.simulation_lifecycle import create_shared_follow_vision
from vision.shared_follow_vision import SharedFollowVision

logger = logging.getLogger(__name__)

_MAX_MACRO_SLOTS = 5


class AppWindow(QMainWindow):
    """Auto_POE2 2.0 Qt6 主視窗。"""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Auto_POE2 2.0 — Virtual Gamepad & Co-op Companion")
        self.resize(1200, 760)
        self.setMinimumSize(1020, 660)

        self._dispatcher = MainThreadDispatcher(self)
        self._profiles = ProfileManager()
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

        self._hud = MiniHudOverlay()
        self._hud_enabled: bool = True

        self._build_ui()
        self._init_macro_slots_from_profile()
        self._rescan_physical()
        self._sync_all_status_views()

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
            on_open_remarks=self._open_hardware_remarks,
        )
        self._follow_page = FollowPage(
            profile_manager=self._profiles,
            get_manager=lambda: self._manager,
            hotkey_manager=self._hotkey_manager,
            dispatcher=self._dispatcher,
            controller_gate=self._controller_gate,
            on_status_changed=self._sync_all_status_views,
        )
        self._macro_page = MacroCenterPage(
            dispatcher=self._dispatcher,
            on_global_hotkey_changed=self._on_global_hotkey_changed,
            on_add_slot=self._add_macro_slot,
            on_start_record=self._on_start_macro_record,
            on_stop_record=self._on_stop_macro_record,
            on_script_saved=self._on_macro_script_saved,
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
        self._settings_page = SettingsPage(
            on_save_all=self._save_all_profile_settings,
            on_reload_profile=self._reload_profile_from_disk,
            on_export_profile=self._export_profile_json,
            on_import_profile=self._import_profile_json,
            on_toggle_hud_visible=self._on_hud_visibility_toggled,
            on_toggle_hud_click_through=self._hud.set_click_through,
            on_reset_hud_pos=self._hud.reset_position,
        )

        for key, widget in [
            ("dashboard", self._dashboard),
            ("follow", self._follow_page),
            ("macros", self._macro_page),
            ("controllers", self._controller_page),
            ("settings", self._settings_page),
        ]:
            self._page_indices[key] = self._pages.addWidget(widget)

        root.addWidget(self._pages, 1)

        # 初始化全局熱鍵列顯示
        self._macro_page.row_global_stop.set_value(self._global_stop_hotkey)
        self._macro_page.row_phys_route.set_value(self._phys_route_hotkey)

        self._switch_page("dashboard")

    def _build_nav_rail(self) -> QFrame:
        rail = QFrame()
        rail.setObjectName("NavRail")
        rail.setFixedWidth(242)
        lay = QVBoxLayout(rail)
        lay.setContentsMargins(14, 16, 14, 14)
        lay.setSpacing(12)

        # 品牌區
        brand = QVBoxLayout()
        brand.setSpacing(2)
        brand.addWidget(make_label("Auto_POE2 2.0", "h1"))
        adm_txt = "PySide6 Qt6 · 管理員權限" if is_admin() else "PySide6 Qt6 · 建議系統管理員執行"
        brand.addWidget(make_label(adm_txt, "muted"))
        lay.addLayout(brand)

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
        self._start_btn.clicked.connect(self._toggle_simulation)
        sl.addWidget(self._start_btn)

        sl.addWidget(make_divider())

        phys_row = QHBoxLayout()
        self._phys_lbl = make_label("🎮 正在偵測手把…", "muted")
        phys_row.addWidget(self._phys_lbl, 1)
        rescan_btn = QPushButton("重連")
        set_button_variant(rescan_btn, "ghost")
        rescan_btn.setFixedWidth(54)
        rescan_btn.clicked.connect(self._do_rescan)
        phys_row.addWidget(rescan_btn)
        sl.addLayout(phys_row)
        lay.addWidget(sim_card)

        # 垂直導覽選單
        self._nav_btns: dict[str, QPushButton] = {}
        nav_items = [
            ("dashboard", "⚡  總覽儀表板"),
            ("follow", "🧭  自動跟隨 v2"),
            ("macros", "🎬  巨集中心 v2"),
            ("controllers", "🎮  控制器映射"),
            ("settings", "⚙  設定與教學"),
        ]
        nav_col = QVBoxLayout()
        nav_col.setSpacing(4)
        for key, text in nav_items:
            btn = QPushButton(text)
            btn.setProperty("nav", "true")
            btn.clicked.connect(lambda _c=False, k=key: self._switch_page(k))
            nav_col.addWidget(btn)
            self._nav_btns[key] = btn
        lay.addLayout(nav_col)
        lay.addStretch()

        lay.addWidget(make_divider())

        # 底部快捷：切換主控 (P1↔P2) + 迷你 HUD 開關
        self._rail_switch_btn = QPushButton("⇄ 主控：P1 [F9]")
        self._rail_switch_btn.setEnabled(False)
        self._rail_switch_btn.clicked.connect(self._toggle_active_player)
        lay.addWidget(self._rail_switch_btn)

        self._rail_hud_btn = QPushButton("🖥 顯示迷你 HUD")
        set_button_variant(self._rail_hud_btn, "ghost")
        self._rail_hud_btn.clicked.connect(self._toggle_hud_quick)
        lay.addWidget(self._rail_hud_btn)

        return rail

    def _switch_page(self, key: str) -> None:
        if key not in self._page_indices:
            return
        self._pages.setCurrentIndex(self._page_indices[key])
        for k, btn in self._nav_btns.items():
            btn.setProperty("active", "true" if k == key else "false")
            repolish(btn)

    def _open_hardware_remarks(self) -> None:
        self._switch_page("controllers")
        self._controller_page.open_remarks_tab()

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
        self._register_all_hotkeys()

        for slot in self._macro_slots:
            slot.activate(self._manager)

        self._follow_shared_vision = create_shared_follow_vision(self._profiles)
        self._follow_page.on_active_player_changed(self._active_player)
        self._follow_page.slot.set_shared_vision(self._follow_shared_vision)
        self._follow_page.slot.on_simulation_start()

        self._update_virtual_slot_labels()
        if self._hud_enabled:
            self._hud.show()
        self._sync_hud_controls()
        self._sync_all_status_views()

    def _stop_simulation(self) -> None:
        self._controller_page.force_cancel_capture()
        if self._macro_recorder.is_recording:
            self._on_stop_macro_record()
            self._macro_page.editor.force_stop_recording_ui()
        self._muted_for_record = False

        self._follow_page.slot.on_simulation_stop()
        self._follow_page.slot.set_shared_vision(None)
        self._follow_shared_vision = None

        for slot in self._macro_slots:
            slot.deactivate()

        self._hotkey_manager.unregister_all()

        if self._mapper is not None:
            self._mapper.set_physical_output_override(None)
            self._mapper.stop()
            self._mapper = None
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
        self._sync_all_status_views()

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

    def _on_macro_script_saved(self, saved_path: str) -> None:
        """雙軌編輯器存檔後，自動熱重載指向同一檔案且未執行的巨集槽位。"""
        target = Path(saved_path).resolve()
        reloaded = False
        for idx, slot in enumerate(self._macro_slots):
            if not slot.script_path or slot.is_running:
                continue
            try:
                if Path(slot.script_path).resolve() == target:
                    slot.load_path(str(target))
                    if self._is_running and slot.get_hotkey():
                        self._register_slot_hotkey(idx)
                    reloaded = True
            except Exception:
                continue
        if reloaded:
            self._sync_all_status_views()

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
        if self._mapper is None:
            return
        # 3. 先分派手把熱鍵，再進 InputMapper
        self._hotkey_manager.dispatch_physical_button(
            event.code, event.value, self._dispatcher.post
        )
        self._mapper.on_physical_event(event)

    def _on_physical_analog_chain(self, state: AnalogState) -> None:
        if self._macro_recorder.is_recording:
            self._macro_recorder.on_physical_triggers(
                state.left_trigger, state.right_trigger
            )
        if self._mapper is not None:
            self._mapper.on_physical_analog(state)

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

        if self._is_running and spec:
            if profile_key == "global_stop":
                self._hotkey_manager.register(
                    spec, lambda: self._dispatcher.post(self._stop_all_macros)
                )
            elif profile_key == "physical_route_toggle":
                self._hotkey_manager.register(
                    spec, lambda: self._dispatcher.post(self._toggle_active_player)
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

    def _on_macro_cycle_start(self, owner_id: str, controllers: set[int]) -> None:
        companion_ctrl = 1 - self._active_player
        if companion_ctrl in controllers:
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
        any_running = any(s.is_running for s in self._macro_slots)
        for slot in self._macro_slots:
            slot.stop(play_sound=False)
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
            on_status_changed=self._sync_all_status_views,
        )
        card.on_hotkey_changed = lambda k, s=card: self._on_slot_hotkey_changed(s, k)
        card.on_script_path_changed = lambda p, s=card: self._on_slot_script_changed(s, p)
        card.on_target_changed = lambda tgt, s=card: self._on_slot_target_changed(s, tgt)

        lay = self._macro_page.slots_layout
        lay.insertWidget(lay.count() - 1, card)
        self._macro_slots.append(card)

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
        self._sync_all_status_views()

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
        self._sync_all_status_views()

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
        saved_hk = self._profiles.get_macro_hotkeys()
        self._global_stop_hotkey = (
            normalize_hotkey_spec(str(saved_hk.get("global_stop", ""))) or None
        )
        self._phys_route_hotkey = (
            normalize_hotkey_spec(str(saved_hk.get("physical_route_toggle", ""))) or None
        )
        self._macro_page.row_global_stop.set_value(self._global_stop_hotkey)
        self._macro_page.row_phys_route.set_value(self._phys_route_hotkey)
        if self._is_running:
            self._reload_all_bindings()
            self._hotkey_manager.unregister_all()
            self._register_all_hotkeys()
            self._follow_page.slot.reregister_follow_hotkey_if_active()
        self._sync_all_status_views()

    def _sync_hud_controls(self) -> None:
        vis = self._hud.isVisible()
        self._rail_hud_btn.setText("🖥 隱藏迷你 HUD" if vis else "🖥 顯示迷你 HUD")

    def _on_hud_visibility_toggled(self, visible: bool) -> None:
        self._hud_enabled = bool(visible)
        if self._hud_enabled:
            self._hud.show()
        else:
            self._hud.hide()
        self._sync_hud_controls()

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

    def _sync_all_status_views(self) -> None:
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

        # 1. 左側導覽列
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
        self._rail_switch_btn.setText(f"⇄ 主控：{active_lbl}{hk_suffix}")
        set_button_variant(
            self._rail_switch_btn, "gold" if self._active_player == 1 else ""
        )

        # 2. 儀表板控制器所有權
        def _owner_txt(ci: int) -> str:
            if not self._is_running:
                return "未啟動"
            owner = self._controller_gate.owner(ci)
            if owner is not None:
                kind, oid = owner
                if kind == "macro":
                    return f"巨集執行 ({oid})"
                if kind == "follow":
                    return f"跟隨中 ({self._follow_page.slot.direction_short})"
            if ci == self._active_player:
                return "實體手把主控"
            if self._follow_page.slot.is_paused_for_macro:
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

        # 3. 儀表板統一跟隨卡 & HUD 跟隨摘要
        fslot = self._follow_page.slot
        self._dashboard.update_follow_card(
            sim_running=self._is_running,
            running=fslot.is_follow_running,
            paused_for_macro=fslot.is_paused_for_macro,
            active_player=self._active_player,
            info_text=fslot.status_summary_line(),
            hotkey_text=fslot.hotkey_display,
        )
        follow_active = fslot.is_follow_running
        if fslot.is_follow_running:
            follow_hud = f"跟隨 {fslot.status_summary_line().lstrip('● ')}"
        elif fslot.is_paused_for_macro:
            follow_hud = f"跟隨 {fslot.direction_short} 禮讓中"
        else:
            follow_hud = f"跟隨 {fslot.direction_short} 待命"

        # 4. 同步實體手把外鍵備忘至各熱鍵列、巨集槽與自動跟隨
        remark_map = self._profiles.get_hotkey_remark_map()
        remarks_list = self._profiles.get_hardware_remarks()

        def _rem_for(spec: str | None) -> str:
            if not spec:
                return ""
            return remark_map.get(spec.strip().lower(), "")

        self._macro_page.row_global_stop.set_remark(_rem_for(self._global_stop_hotkey))
        self._macro_page.row_phys_route.set_remark(_rem_for(self._phys_route_hotkey))
        fslot.set_hotkey_remark(_rem_for(fslot.hotkey_spec))
        for slot in self._macro_slots:
            slot.set_remark(_rem_for(slot.get_hotkey()))

        # 5. 儀表板巨集卡 & HUD 巨集摘要
        macro_items = [s.summary_dict() for s in self._macro_slots]
        self._dashboard.update_macro_summary(macro_items, sim_running=self._is_running)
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

        # 6. 熱鍵速查 & 實體手把外鍵備忘
        self._dashboard.update_hotkey_cheat_sheet(
            [
                ("切換主控 (P1↔P2)", route_hk_disp or "未設定", _rem_for(self._phys_route_hotkey)),
                ("自動跟隨開關", fslot.hotkey_display, _rem_for(fslot.hotkey_spec)),
                ("全局停止巨集", stop_hk_disp or "未設定", _rem_for(self._global_stop_hotkey)),
            ]
        )
        self._dashboard.update_hardware_remarks(remarks_list)

        # 7. 迷你置頂 HUD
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
            hotkey_hint=" · ".join(hint_parts),
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        self._follow_page.slot.flush_pending_save()
        self._stop_simulation()
        self._hud.close()
        super().closeEvent(event)
