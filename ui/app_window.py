"""
主視窗 (AppWindow) - Phase 5：自動化與巨集擴展

架構：
  AppWindow (CTk)
  ├── 側邊欄 (CTkFrame)
  │     ├── 啟動/停止模擬按鈕
  │     └── 實體手把狀態顯示
  └── 內容區 (CTkTabview)
        ├── 控制器 1 / 控制器 2 (ControllerTab)
        │     ├── "鍵盤映射" 子分頁
        │     └── "實體手把映射" 子分頁
        └── 自動化 (AutomationTab)
              ├── 載入 JSON 腳本
              ├── 動作清單顯示
              └── 播放 / 暫停 / 停止控制

執行緒安全：
  - keyboard.hook() 和 PhysicalGamepadListener._run() 皆在各自的背景執行緒。
  - MacroEngine 在獨立執行緒執行，透過 on_progress/on_finished/on_error 回呼 GUI。
  - 所有跨執行緒 UI 更新透過 widget.after(0, fn) 排程至主執行緒。
"""

from __future__ import annotations

from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from core.constants import (
    BUTTON_NAME_TO_CONST,
    PHYSICAL_BUTTON_DISPLAY,
    STICK_NAME_TO_AXIS,
)
from core.gamepad_manager import GamepadManager
from core.hotkey_spec import (
    PAD_COMBO_NONE_LABEL,
    normalize_hotkey_spec,
)
from core.hotkey_manager import HotkeyManager
from core.mapper import ButtonBinding, InputMapper, StickBinding
from core.physical_gamepad import (
    XINPUT_AVAILABLE,
    PhysicalEvent,
    PhysicalGamepadListener,
)
from core.physical_gamepad_factory import (
    create_physical_gamepad_listener,
    create_physical_gamepad_listener_for_current_devices,
    probe_physical_devices,
)
from core.controller_gate import ControllerGate
from core.profile_manager import (
    ProfileManager,
    FOLLOW_SLOT_COUNT,
    CONTROLLER_COUNT,
    macro_script_to_relative,
)
from core.platform import is_admin
from core.hotkey_validator import find_hotkey_conflicts
from ui.follow_slot_panel import FollowSlotPanel
from ui.home_tab import build_home_tab
from ui.macro_editor import MacroEditorPanel
from ui.controller_tab import ControllerTab
from ui.macro_hotkey_panel import MacroHotkeyBindingPanel
from ui.macro_slot_widget import MacroSlotWidget
from ui.simulation_lifecycle import (
    create_shared_minimap_analysis,
    create_shared_minimap_grabber,
)
from vision.shared_minimap_analysis import SharedMinimapAnalysis
from vision.shared_minimap_grab import SharedMinimapGrabber
from ui.theme import (
    FONT_BODY,
    FONT_H1,
    FONT_H2,
    FONT_MONO,
    FONT_SM,
    FONT_TITLE,
    HINT_GRAY,
)

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

WINDOW_WIDTH = 1180
WINDOW_HEIGHT = 820
SIDEBAR_WIDTH = 230


class AppWindow(ctk.CTk):
    """
    應用程式主視窗。

    整合：
      - GamepadManager          (虛擬 Xbox 360 手把，延遲初始化)
      - InputMapper             (鍵盤 + 實體手把映射)
      - PhysicalGamepadListener (實體手把事件監聽)
      - ProfileManager          (設定讀寫 config/profiles.json)
    """

    def __init__(self) -> None:
        super().__init__()
        self.title("Auto_POE2 1.0 — Virtual Gamepad Simulator")
        self.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        self.minsize(880, 600)

        self._manager: GamepadManager | None = None
        self._mapper: InputMapper | None = None
        self._physical_listener: PhysicalGamepadListener | None = None
        self._macro_slots: list[MacroSlotWidget] = []
        self._is_running: bool = False

        # 自動跟隨面板（_build_follow_tab 建立後填入）
        self._follow_panels: list[FollowSlotPanel] = []
        self._follow_inner_tabview: ctk.CTkTabview | None = None
        self._follow_shared_grabber: SharedMinimapGrabber | None = None
        self._follow_shared_analysis: SharedMinimapAnalysis | None = None

        self._profiles = ProfileManager()
        self._profiles.load()

        self._hotkey_manager = HotkeyManager()
        self._controller_gate = ControllerGate()

        # 全局巨集熱鍵（由 MacroHotkeyBindingPanel 設定）
        self._global_stop_key: str | None = None
        self._physical_route_hotkey: str | None = None
        self._physical_dual_sync_hotkey: str | None = None
        self._macro_hk_panels: list[MacroHotkeyBindingPanel] = []

        # 在 ViGEm 初始化前先掃描實體手把槽位（ViGEm 會佔用低編號槽位）
        self._physical_slots_pre_vgem: list[int] = (
            PhysicalGamepadListener.scan_connected_controllers()
            if XINPUT_AVAILABLE else []
        )

        # ── 全局字體規範（供 _build_* 與子元件一致使用）──
        self.font_h1 = FONT_H1
        self.font_h2 = FONT_H2
        self.font_body = FONT_BODY
        self.font_sm = FONT_SM
        self.font_mono = FONT_MONO
        self.font_title = self.font_h2  # 向後相容

        self._build_layout()
        self._rescan_physical()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── 佈局建構 ──────────────────────────────────────────────────────

    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._build_sidebar().grid(
            row=0, column=0, sticky="nsew", padx=(12, 6), pady=12
        )
        self._build_content().grid(
            row=0, column=1, sticky="nsew", padx=(6, 12), pady=12
        )

    def _build_sidebar(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, width=SIDEBAR_WIDTH, corner_radius=12)
        frame.grid_propagate(False)
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(15, weight=1)

        # 標題
        ctk.CTkLabel(
            frame, text="Auto_POE2 1.0",
            font=FONT_H1, anchor="w",
        ).grid(row=0, column=0, padx=16, pady=(22, 2), sticky="w")
        ctk.CTkLabel(
            frame, text="Virtual Gamepad Simulator",
            font=FONT_SM, text_color=HINT_GRAY, anchor="w",
        ).grid(row=1, column=0, padx=16, pady=(0, 10), sticky="w")

        ctk.CTkFrame(frame, height=1, fg_color="gray30").grid(
            row=2, column=0, sticky="ew", padx=14, pady=4
        )

        # 模擬狀態
        status_row = ctk.CTkFrame(frame, fg_color="transparent")
        status_row.grid(row=3, column=0, padx=14, pady=(12, 4), sticky="w")
        ctk.CTkLabel(status_row, text="狀態 ", font=FONT_BODY).pack(side="left")
        self._status_dot = ctk.CTkLabel(
            status_row, text="●", font=FONT_BODY,
            text_color="#FF5555",
        )
        self._status_dot.pack(side="left")
        self._status_label = ctk.CTkLabel(
            status_row, text=" 已停止",
            font=FONT_H2,
            text_color="#FF5555",
        )
        self._status_label.pack(side="left")

        # 啟動/停止按鈕
        self._start_btn = ctk.CTkButton(
            frame, text="▶  啟動模擬",
            font=FONT_H2,
            height=52, corner_radius=10,
            command=self._toggle_simulation,
        )
        self._start_btn.grid(row=4, column=0, padx=14, pady=(6, 2), sticky="ew")
        self._btn_default_fg = self._start_btn.cget("fg_color")
        self._btn_default_hover = self._start_btn.cget("hover_color")

        ctk.CTkLabel(
            frame, text="管理 2 個虛擬 Xbox 360 手把",
            font=FONT_SM, text_color=HINT_GRAY,
        ).grid(row=5, column=0, padx=14, pady=(2, 10), sticky="w")

        # ── 實體手把偵測區塊 ──────────────────────────────────────────
        ctk.CTkFrame(frame, height=1, fg_color="gray30").grid(
            row=6, column=0, sticky="ew", padx=14, pady=2
        )
        phys_row = ctk.CTkFrame(frame, fg_color="transparent")
        phys_row.grid(row=7, column=0, padx=14, pady=(8, 2), sticky="ew")
        phys_row.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            phys_row, text="實體手把",
            font=FONT_TITLE, anchor="w",
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            phys_row, text="重新連接", width=72, height=24,
            font=FONT_BODY,
            command=self._do_rescan,
        ).grid(row=0, column=1, sticky="e")

        self._phys_status_label = ctk.CTkLabel(
            frame, text="正在偵測…",
            font=FONT_SM, text_color=HINT_GRAY, anchor="w",
        )
        self._phys_status_label.grid(row=8, column=0, padx=14, pady=(0, 2), sticky="w")

        ctk.CTkLabel(
            frame,
            text="手把斷線重插後，模擬執行中請點「重新連接」恢復映射",
            font=FONT_SM,
            text_color=HINT_GRAY,
            anchor="w",
            wraplength=SIDEBAR_WIDTH - 28,
            justify="left",
        ).grid(row=9, column=0, padx=14, pady=(0, 6), sticky="w")

        ctk.CTkFrame(frame, height=1, fg_color="gray30").grid(
            row=10, column=0, sticky="ew", padx=14, pady=(8, 4)
        )
        ctk.CTkLabel(
            frame,
            text="設定檔 profiles.json",
            font=FONT_TITLE,
            anchor="w",
        ).grid(row=11, column=0, padx=14, pady=(4, 2), sticky="w")
        ctk.CTkLabel(
            frame,
            text="實體手把「自訂預設」另存於 config/gamepad_presets/",
            font=FONT_SM,
            text_color=HINT_GRAY,
            anchor="w",
            wraplength=SIDEBAR_WIDTH - 28,
            justify="left",
        ).grid(row=12, column=0, padx=14, pady=(0, 6), sticky="w")

        ctk.CTkButton(
            frame,
            text="儲存所有設定",
            font=FONT_BODY,
            height=30,
            command=self._save_all_profile_settings,
        ).grid(row=13, column=0, padx=14, pady=(0, 4), sticky="ew")
        ctk.CTkButton(
            frame,
            text="重新載入設定檔",
            font=FONT_BODY,
            height=30,
            fg_color="transparent",
            border_width=1,
            border_color=("gray60", "gray45"),
            text_color=("gray30", "gray75"),
            hover_color=("gray85", "gray25"),
            command=self._reload_profile_from_disk,
        ).grid(row=14, column=0, padx=14, pady=(0, 4), sticky="ew")

        ex_row = ctk.CTkFrame(frame, fg_color="transparent")
        ex_row.grid(row=15, column=0, padx=14, pady=(0, 8), sticky="ew")
        ex_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            ex_row,
            text="匯出…",
            font=FONT_SM,
            height=26,
            width=88,
            fg_color="transparent",
            border_width=1,
            border_color=("gray60", "gray45"),
            command=self._export_profile_json,
        ).grid(row=0, column=0, padx=(0, 4), sticky="ew")
        ctk.CTkButton(
            ex_row,
            text="匯入…",
            font=FONT_SM,
            height=26,
            width=88,
            fg_color="transparent",
            border_width=1,
            border_color=("gray60", "gray45"),
            command=self._import_profile_json,
        ).grid(row=0, column=1, padx=(4, 0), sticky="ew")

        return frame

    def _build_content(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, corner_radius=12)
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)

        tab_view = ctk.CTkTabview(frame, corner_radius=8)
        tab_view.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)

        # ── 主頁（預設第一個分頁）────────────────────────────────────
        tab_view.add("主頁")
        home_parent = tab_view.tab("主頁")
        build_home_tab(home_parent)

        self._controller_tabs: list[ControllerTab] = []
        for i in range(CONTROLLER_COUNT):
            label = f"控制器 {i + 1}"
            tab_view.add(label)
            tab = ControllerTab(
                parent=tab_view.tab(label),
                controller_index=i,
                profile_manager=self._profiles,
                on_bindings_changed=self._on_bindings_changed,
                on_capture_start=self._on_capture_start,
                on_capture_end=self._on_capture_end,
            )
            tab.pack(fill="both", expand=True)
            self._controller_tabs.append(tab)

        # ── 巨集分頁 ────────────────────────────────────────────────
        tab_view.add("巨集")
        self._build_macro_tab(tab_view.tab("巨集"))

        # ── 巨集編輯分頁 ─────────────────────────────────────────────
        tab_view.add("巨集編輯")
        editor_parent = tab_view.tab("巨集編輯")
        editor_parent.grid_columnconfigure(0, weight=1)
        editor_parent.grid_rowconfigure(0, weight=1)
        self._macro_editor = MacroEditorPanel(
            parent=editor_parent,
            controller_count=CONTROLLER_COUNT,
        )
        self._macro_editor.grid(row=0, column=0, sticky="nsew")

        # ── 自動跟隨分頁 ─────────────────────────────────────────────
        tab_view.add("自動跟隨")
        self._build_follow_tab(tab_view.tab("自動跟隨"))

        return frame

    # ── 實體手把掃描 ──────────────────────────────────────────────────

    def _do_rescan(self) -> None:
        """手動觸發：重新掃描實體手把；模擬執行中會重建 listener。"""
        if not self._is_running:
            self._physical_slots_pre_vgem = (
                PhysicalGamepadListener.scan_connected_controllers()
                if XINPUT_AVAILABLE else []
            )
            self._rescan_physical()
            return

        self._rescan_physical()
        if self._mapper is None:
            return

        self._mapper.flush_physical_held_state()

        phys_slot = (
            self._physical_slots_pre_vgem[0]
            if self._physical_slots_pre_vgem
            else 0
        )
        new_listener = create_physical_gamepad_listener_for_current_devices(
            on_button_event=self._on_physical_button_chain,
            on_analog_event=self._mapper.on_physical_analog,
            xinput_slot=phys_slot,
            physical_slots_pre_vgem=self._physical_slots_pre_vgem or None,
        )
        self._physical_listener = new_listener
        self._mapper.set_physical_listener(new_listener)

        listener = self._physical_listener
        ok = listener is not None and getattr(listener, "_running", False)
        if ok:
            self._phys_status_label.configure(
                text="實體手把已重新連接",
                text_color=("#1E8C38", "#33CC55"),
            )
        else:
            messagebox.showwarning(
                "重新連接失敗",
                "未偵測到可用的實體手把。\n"
                "請確認手把已插入或配對完成後再試。",
                parent=self,
            )
            self._rescan_physical()

    def _rescan_physical(self) -> None:
        """掃描 HID / XInput 手把，更新側邊欄狀態標籤。"""
        probe = probe_physical_devices()
        hid_physical = probe["hid_physical"]
        xinput_slots = probe["xinput_slots"]

        if hid_physical:
            names = "、".join(d["name"] for d in hid_physical)
            self._phys_status_label.configure(
                text=f"已偵測 HID：{names}（啟動後以 SDL 讀取）",
                text_color=("#1E8C38", "#33CC55"),
            )
            return

        if not XINPUT_AVAILABLE:
            self._phys_status_label.configure(
                text="XInput DLL 不可用", text_color=("#888888", "#AAAAAA")
            )
            return

        connected = (
            self._physical_slots_pre_vgem
            if self._physical_slots_pre_vgem
            else xinput_slots
        )
        if connected:
            slots_str = "、".join(f"槽位 {i}" for i in connected)
            only_virtual = probe["hid_gamepads"] and not hid_physical
            hint = "（可能僅 ViGEm 虛擬手把）" if only_virtual else ""
            self._phys_status_label.configure(
                text=f"已偵測 XInput：{slots_str}{hint}",
                text_color=("#1E8C38", "#33CC55"),
            )
        else:
            self._phys_status_label.configure(
                text="未偵測到實體手把（IINE 等 HID 需安裝 pygame）",
                text_color=("#CC6600", "#FF9933"),
            )

    # ── 模擬控制 ──────────────────────────────────────────────────────

    def _toggle_simulation(self) -> None:
        if self._is_running:
            self._stop_simulation()
        else:
            self._start_simulation()

    def _start_simulation(self) -> None:
        if self._manager is None:
            try:
                self._manager = GamepadManager(count=CONTROLLER_COUNT)
            except RuntimeError as e:
                messagebox.showerror("初始化失敗", str(e), parent=self)
                return

        if self._mapper is None:
            self._mapper = InputMapper(self._manager, bindings={})

        # 建立實體手把監聽器：使用 ViGEm 初始化前掃描到的槽位，
        # 避免 ViGEm 虛擬手把佔用低編號槽位後造成誤選
        phys_slot = (
            self._physical_slots_pre_vgem[0]
            if self._physical_slots_pre_vgem
            else 0
        )
        self._physical_listener = create_physical_gamepad_listener(
            on_button_event=self._on_physical_button_chain,
            on_analog_event=self._mapper.on_physical_analog,
            xinput_slot=phys_slot,
        )
        self._mapper.set_physical_listener(self._physical_listener)

        self._reload_all_bindings()
        try:
            self._mapper.start()
        except RuntimeError as e:
            messagebox.showwarning(
                "鍵盤監聽失敗",
                str(e),
                parent=self,
            )
            if not is_admin():
                messagebox.showinfo(
                    "建議",
                    "請以「系統管理員身分執行」本程式，以確保鍵盤映射穩定。",
                    parent=self,
                )
            return
        if not is_admin():
            messagebox.showinfo(
                "權限提示",
                "目前未以系統管理員身分執行。\n"
                "若鍵盤映射或熱鍵不穩定，請以管理員身分重新啟動程式。",
                parent=self,
            )
        self._is_running = True
        self._update_virtual_slot_labels()
        self._update_status_ui()
        # 啟動所有巨集槽（建立各自的 MacroEngine）
        for slot in self._macro_slots:
            slot.activate(self._manager)
        # 註冊所有巨集熱鍵
        self._register_all_hotkeys()
        conflicts = find_hotkey_conflicts(self._profiles)
        if conflicts:
            lines = "\n".join(
                f"• {a} 與 {b} 皆使用 {spec}"
                for a, b, spec in conflicts[:5]
            )
            messagebox.showwarning(
                "熱鍵衝突",
                f"以下熱鍵設定重複，可能導致行為異常：\n\n{lines}",
                parent=self,
            )
        # 兩槽同區域：視覺設定相同→共用分析；否則僅共用 mss
        self._follow_shared_analysis = create_shared_minimap_analysis(self._profiles)
        self._follow_shared_grabber = (
            None
            if self._follow_shared_analysis is not None
            else create_shared_minimap_grabber(self._profiles)
        )
        for panel in self._follow_panels:
            panel.set_shared_analysis(self._follow_shared_analysis)
            panel.set_shared_grabber(self._follow_shared_grabber)
        # 通知各跟隨面板：模擬已啟動（建立 FollowController 並啟用按鈕）
        for panel in self._follow_panels:
            panel.on_simulation_start()

    def _stop_simulation(self) -> None:
        for tab in self._controller_tabs:
            if tab._capture_in_progress:
                tab.force_cancel_capture()

        # 先停止所有跟隨面板
        for panel in self._follow_panels:
            panel.on_simulation_stop()
            panel.set_shared_analysis(None)
            panel.set_shared_grabber(None)
        self._follow_shared_analysis = None
        self._follow_shared_grabber = None

        # 先停止所有巨集槽，再停止映射器
        for slot in self._macro_slots:
            slot.deactivate()
        # 取消所有熱鍵
        self._hotkey_manager.unregister_all()

        if self._mapper:
            self._mapper.set_physical_output_override(None)
            self._mapper.stop()
        if self._manager:
            for i in range(CONTROLLER_COUNT):
                try:
                    self._manager.reset_all(i)
                except Exception:
                    pass
            self._manager.shutdown()

        self._is_running = False
        self._update_virtual_slot_labels()
        self._update_status_ui()

    def _save_all_profile_settings(self) -> None:
        """將記憶體中設定（含跟隨 debounce）寫入 config/profiles.json。"""
        for panel in self._follow_panels:
            panel.flush_pending_save()
        self._profiles.save()
        messagebox.showinfo(
            "已儲存",
            f"已將所有設定寫入：\n{self._profiles.path}",
            parent=self,
        )

    def _reload_profile_from_disk(self) -> None:
        """從磁碟重新讀取 profiles.json 並套用至介面。"""
        try:
            self._profiles.reload_from_disk()
        except Exception as e:
            messagebox.showerror("載入失敗", str(e), parent=self)
            return
        self._apply_profile_to_open_windows()
        messagebox.showinfo(
            "已重新載入",
            "已從 profiles.json 更新介面。\n"
            "跟隨截圖區／參數若與執行中不符，請停止後再啟動模擬與跟隨。",
            parent=self,
        )

    def _export_profile_json(self) -> None:
        for panel in self._follow_panels:
            panel.flush_pending_save()
        path = filedialog.asksaveasfilename(
            title="匯出設定檔",
            defaultextension=".json",
            filetypes=[("JSON", "*.json"), ("所有檔案", "*.*")],
            initialfile="Auto_POE2_profiles_backup.json",
            parent=self,
        )
        if not path:
            return
        try:
            self._profiles.export_to_path(Path(path))
        except Exception as e:
            messagebox.showerror("匯出失敗", str(e), parent=self)
            return
        messagebox.showinfo("已匯出", path, parent=self)

    def _import_profile_json(self) -> None:
        if not messagebox.askyesno(
            "確認匯入",
            "將以選取的 JSON 覆寫主設定檔（profiles.json）。\n"
            "建議先使用「匯出」備份。是否繼續？",
            parent=self,
        ):
            return
        path = filedialog.askopenfilename(
            title="匯入設定檔",
            filetypes=[("JSON", "*.json"), ("所有檔案", "*.*")],
            parent=self,
        )
        if not path:
            return
        try:
            self._profiles.import_from_path(Path(path))
        except Exception as e:
            messagebox.showerror("匯入失敗", str(e), parent=self)
            return
        self._apply_profile_to_open_windows()
        messagebox.showinfo(
            "已匯入",
            "已覆寫 profiles.json 並更新介面。",
            parent=self,
        )

    @staticmethod
    def _restore_macro_slot_script(slot: MacroSlotWidget, path: str | None) -> None:
        if path and Path(path).exists():
            slot.load_path(path)
            return
        if slot._engine:
            try:
                slot._engine.stop()
            except Exception:
                pass
        slot._script_path = None
        slot._script = None
        slot._refresh_ui()

    def _apply_profile_to_open_windows(self) -> None:
        """設定檔已載入記憶體後，同步控制器／巨集／跟隨 UI 與執行中映射。"""
        for tab in self._controller_tabs:
            tab.refresh_all()

        saved_hk = self._profiles.get_macro_hotkeys()
        gs_key = saved_hk.get("global_stop")
        self._global_stop_key = (
            normalize_hotkey_spec(str(gs_key)) if gs_key else None
        )
        pr_key = saved_hk.get("physical_route_toggle")
        self._physical_route_hotkey = (
            normalize_hotkey_spec(str(pr_key)) if pr_key else None
        )
        pds_key = saved_hk.get("physical_dual_sync_toggle")
        self._physical_dual_sync_hotkey = (
            normalize_hotkey_spec(str(pds_key)) if pds_key else None
        )
        for panel in self._macro_hk_panels:
            panel.refresh_ui()

        scripts = self._profiles.get_macro_scripts()
        for idx, slot in enumerate(self._macro_slots):
            sk = saved_hk.get(f"slot_{idx}")
            slot.set_hotkey_display(sk if sk else None)
            self._restore_macro_slot_script(slot, scripts.get(f"slot_{idx}"))

        for panel in self._follow_panels:
            panel.reload_ui_from_profile()

        if self._is_running and self._mapper:
            self._reload_all_bindings()
            self._hotkey_manager.unregister_all()
            self._register_all_hotkeys()
            for panel in self._follow_panels:
                panel.reregister_follow_hotkey_if_active()

    def _reload_all_bindings(self) -> None:
        """從 ProfileManager 整合所有鍵盤和實體手把映射，同步至 InputMapper。"""
        if self._mapper is None:
            return

        # 鍵盤映射（按鈕 + 搖桿方向分開處理）
        kb_bindings:    dict[str, ButtonBinding] = {}
        stick_bindings: dict[str, StickBinding]  = {}
        for ci in range(CONTROLLER_COUNT):
            for b in self._profiles.get_bindings(ci):
                key = b["key"]
                btn = b["button"]
                if btn in BUTTON_NAME_TO_CONST:
                    kb_bindings[key] = ButtonBinding(
                        controller_index=ci,
                        button=BUTTON_NAME_TO_CONST[btn],
                    )
                elif btn in STICK_NAME_TO_AXIS:
                    axis, direction = STICK_NAME_TO_AXIS[btn]
                    stick_bindings[key] = StickBinding(
                        controller_index=ci,
                        axis=axis,
                        direction=direction,
                    )
        self._mapper.reload_bindings(kb_bindings)
        self._mapper.reload_stick_bindings(stick_bindings)

        # 實體手把映射
        phys_bindings: dict[str, ButtonBinding] = {}
        for ci in range(CONTROLLER_COUNT):
            for b in self._profiles.get_physical_bindings(ci):
                code = b["physical_button"]
                btn = b["button"]
                if btn in BUTTON_NAME_TO_CONST:
                    phys_bindings[code] = ButtonBinding(
                        controller_index=ci,
                        button=BUTTON_NAME_TO_CONST[btn],
                    )
        self._mapper.reload_physical_bindings(phys_bindings)

    # ── 狀態 UI ───────────────────────────────────────────────────────

    def _update_virtual_slot_labels(self) -> None:
        """
        啟動/停止模擬後，偵測虛擬手把所佔用的 XInput Slot，
        將 Tab 標題更新為「虛擬手把 N  [Slot X]」，方便在 Windows 內區分。
        停止後恢復為「控制器 N」。
        """
        if not XINPUT_AVAILABLE:
            return

        if self._is_running:
            # 目前所有已連接槽位（虛擬 + 實體）
            all_slots = set(PhysicalGamepadListener.scan_connected_controllers())
            phys_set  = set(self._physical_slots_pre_vgem)
            # 新出現的槽位 = ViGEm 虛擬手把佔用的槽位
            virtual_slots = sorted(all_slots - phys_set)
        else:
            virtual_slots = []

        for i, tab in enumerate(self._controller_tabs):
            if virtual_slots and i < len(virtual_slots):
                slot = virtual_slots[i]
                new_label = f"虛擬手把 {i + 1}  [Slot {slot}]"
            else:
                new_label = f"控制器 {i + 1}"
            # CustomTkinter TabView 不直接支援重命名分頁；
            # 改用在 ControllerTab 頂部顯示標題 Label
            tab.update_slot_label(new_label)

    def _update_status_ui(self) -> None:
        if self._is_running:
            green = "#55FF55"
            self._status_dot.configure(text_color=green)
            self._status_label.configure(text=" 執行中", text_color=green)
            self._start_btn.configure(
                text="⏹  停止模擬",
                fg_color=("#992222", "#771A1A"),
                hover_color=("#BB2A2A", "#992020"),
            )
        else:
            red = "#FF5555"
            self._status_dot.configure(text_color=red)
            self._status_label.configure(text=" 已停止", text_color=red)
            self._start_btn.configure(
                text="▶  啟動模擬",
                fg_color=self._btn_default_fg,
                hover_color=self._btn_default_hover,
            )

    # ── Callbacks ─────────────────────────────────────────────────────

    def _on_bindings_changed(self) -> None:
        if self._is_running and self._mapper:
            self._reload_all_bindings()

    def _on_capture_start(self) -> None:
        if self._mapper:
            self._mapper.paused = True

    def _on_capture_end(self) -> None:
        if self._mapper:
            self._mapper.paused = False

    def _on_close(self) -> None:
        for panel in self._follow_panels:
            panel.flush_pending_save()
        self._stop_simulation()
        self.destroy()

    def _on_physical_button_chain(self, event: PhysicalEvent) -> None:
        """先分派手把熱鍵，再交給 InputMapper（未映射按鍵仍可觸發熱鍵）。"""
        if self._mapper is None:
            return
        self._hotkey_manager.dispatch_physical_button(
            event.code,
            event.value,
            lambda cb: self.after(0, cb),
        )
        self._mapper.on_physical_event(event)

    # ──────────────────────────────────────────────────────────────────────────
    # 熱鍵管理
    # ──────────────────────────────────────────────────────────────────────────

    def _register_all_hotkeys(self) -> None:
        """模擬啟動後，將所有設定好的熱鍵全部註冊至 HotkeyManager。"""
        # 全局停止
        if self._global_stop_key:
            self._hotkey_manager.register(
                self._global_stop_key,
                lambda: self.after(0, self._stop_all_macros),
            )
        if self._physical_route_hotkey:
            self._hotkey_manager.register(
                self._physical_route_hotkey,
                lambda: self.after(0, self._toggle_physical_virtual_route),
            )
        if self._physical_dual_sync_hotkey:
            self._hotkey_manager.register(
                self._physical_dual_sync_hotkey,
                lambda: self.after(0, self._toggle_physical_dual_sync),
            )
        # 各槽位熱鍵
        for idx, slot in enumerate(self._macro_slots):
            key = slot.get_hotkey()
            if key:
                self._hotkey_manager.register(
                    key,
                    lambda i=idx: self.after(0, lambda ii=i: self._trigger_slot_hotkey(ii)),
                )
        # 跟隨熱鍵由各 FollowSlotPanel.on_simulation_start() 自行登記

    def _trigger_slot_hotkey(self, slot_idx: int) -> None:
        """槽位熱鍵觸發（在主執行緒中執行）：切換播放/停止。"""
        if 0 <= slot_idx < len(self._macro_slots):
            self._macro_slots[slot_idx].toggle()

    def _pause_follow_for_controller(self, controller_index: int) -> None:
        """巨集佔用某控制器時，暫停同控制器的跟隨。"""
        for panel in self._follow_panels:
            if panel.controller_index == controller_index and panel.is_follow_running:
                panel.pause_for_controller_gate()

    def _stop_all_macros(self) -> None:
        """全局停止：停止所有執行中的巨集槽。"""
        from core.feedback_sound import play_macro_off

        any_running = any(
            slot._engine is not None and slot._engine.is_running
            for slot in self._macro_slots
        )
        for slot in self._macro_slots:
            slot._on_stop(play_sound=False)
        if any_running:
            play_macro_off()

    def _set_physical_dual_sync(self, enabled: bool) -> None:
        """開關實體手把雙槽同步；開啟時暫停跟隨，關閉時恢復。"""
        if self._mapper is None:
            return
        if enabled == self._mapper.physical_dual_sync:
            return
        self._mapper.flush_physical_held_state()
        if enabled:
            for panel in self._follow_panels:
                panel.pause_for_dual_sync()
            self._mapper.set_physical_output_override(None)
            self._mapper.set_physical_dual_sync(True)
        else:
            self._mapper.set_physical_dual_sync(False)
            for panel in self._follow_panels:
                panel.resume_after_dual_sync()

    def _toggle_physical_virtual_route(self) -> None:
        """熱鍵：實體手把輸出在虛擬控制器 1 / 2 之間切換。"""
        if not self._is_running or self._mapper is None:
            return
        if self._mapper.physical_dual_sync:
            self._set_physical_dual_sync(False)
        else:
            self._mapper.flush_physical_held_state()
        if self._mapper.physical_output_override == 1:
            self._mapper.set_physical_output_override(None)
        else:
            self._mapper.set_physical_output_override(1)

    def _toggle_physical_dual_sync(self) -> None:
        """熱鍵：實體手把輸出同時映射至兩支虛擬手把（再按關閉）。"""
        if not self._is_running or self._mapper is None:
            return
        self._set_physical_dual_sync(not self._mapper.physical_dual_sync)

    def _on_slot_hotkey_changed(self, slot: MacroSlotWidget, key_str: str | None) -> None:
        """槽位熱鍵變更回呼：更新 HotkeyManager 並存檔。"""
        if slot not in self._macro_slots:
            return
        slot_idx = self._macro_slots.index(slot)

        # 找出並取消此槽位的舊熱鍵
        hotkeys = self._profiles.get_macro_hotkeys()
        old_key = hotkeys.get(f"slot_{slot_idx}")
        if old_key:
            self._hotkey_manager.unregister(old_key)

        # 儲存新熱鍵
        if key_str:
            hotkeys[f"slot_{slot_idx}"] = key_str
        else:
            hotkeys.pop(f"slot_{slot_idx}", None)
        self._profiles.set_macro_hotkeys(hotkeys)

        # 若模擬執行中，立即重新註冊
        if self._is_running and key_str:
            self._hotkey_manager.register(
                key_str,
                lambda i=slot_idx: self.after(0, lambda ii=i: self._trigger_slot_hotkey(ii)),
            )

    def _on_slot_script_changed(self, slot: MacroSlotWidget, path: str | None) -> None:
        """槽位腳本路徑變更回呼：將路徑存入設定檔，下次啟動自動還原。"""
        if slot not in self._macro_slots:
            return
        slot_idx = self._macro_slots.index(slot)
        scripts = self._profiles.get_macro_scripts()
        if path:
            scripts[f"slot_{slot_idx}"] = macro_script_to_relative(path)
        else:
            scripts.pop(f"slot_{slot_idx}", None)
        self._profiles.set_macro_scripts(scripts)

    # ── 自動跟隨：UI 建立 ────────────────────────────────────────────────────

    def _build_follow_tab(self, parent: ctk.CTkFrame) -> None:
        """建立「自動跟隨」分頁：頂部熱鍵設定 + 內嵌 CTkTabview 各槽 FollowSlotPanel。"""
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(1, weight=1)

        inner_tab = ctk.CTkTabview(parent, corner_radius=8)
        inner_tab.grid(row=1, column=0, sticky="nsew")
        self._follow_inner_tabview = inner_tab

        def _tab_visible_for(si: int):
            def _fn() -> bool:
                try:
                    return inner_tab.get() == f"跟隨 {si + 1}"
                except Exception:
                    return True
            return _fn

        self._follow_panels = []
        for slot in range(FOLLOW_SLOT_COUNT):
            label = f"跟隨 {slot + 1}"
            inner_tab.add(label)
            panel = FollowSlotPanel(
                parent          = inner_tab.tab(label),
                slot_index      = slot,
                profile_manager = self._profiles,
                get_manager     = lambda: self._manager,
                hotkey_manager  = self._hotkey_manager,
                is_tab_visible  = _tab_visible_for(slot),
                is_dual_sync_active=lambda: (
                    self._mapper.physical_dual_sync
                    if self._mapper is not None
                    else False
                ),
                controller_gate=self._controller_gate,
            )
            panel.pack(fill="both", expand=True)
            self._follow_panels.append(panel)

        hk_card = ctk.CTkFrame(parent, corner_radius=10)
        hk_card.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        hk_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            hk_card,
            text="跟隨熱鍵",
            font=FONT_TITLE,
            anchor="w",
        ).pack(fill="x", padx=14, pady=(10, 2))

        ctk.CTkLabel(
            hk_card,
            text="啟動模擬後切換各槽跟隨；兩槽請勿相同熱鍵",
            font=FONT_SM,
            text_color=HINT_GRAY,
            anchor="w",
        ).pack(fill="x", padx=14, pady=(0, 4))

        for panel in self._follow_panels:
            panel.build_hotkey_row(hk_card)

    # ── 全局巨集熱鍵（MacroHotkeyBindingPanel）────────────────────────────

    def _get_macro_hotkey_value(self, profile_key: str) -> str | None:
        if profile_key == "global_stop":
            return self._global_stop_key
        if profile_key == "physical_route_toggle":
            return self._physical_route_hotkey
        if profile_key == "physical_dual_sync_toggle":
            return self._physical_dual_sync_hotkey
        return None

    def _register_callback_for_macro_hotkey(self, profile_key: str):
        if profile_key == "global_stop":
            return lambda: self.after(0, self._stop_all_macros)
        if profile_key == "physical_route_toggle":
            return lambda: self.after(0, self._toggle_physical_virtual_route)
        if profile_key == "physical_dual_sync_toggle":
            return lambda: self.after(0, self._toggle_physical_dual_sync)
        return lambda: None

    def _set_macro_hotkey_value(self, profile_key: str, value: str | None) -> None:
        attr = {
            "global_stop": "_global_stop_key",
            "physical_route_toggle": "_physical_route_hotkey",
            "physical_dual_sync_toggle": "_physical_dual_sync_hotkey",
        }[profile_key]
        old = getattr(self, attr)
        if old:
            self._hotkey_manager.unregister(old)
        if value:
            value = normalize_hotkey_spec(str(value)) or str(value)
        setattr(self, attr, value)
        hotkeys = self._profiles.get_macro_hotkeys()
        if value:
            hotkeys[profile_key] = value
        else:
            hotkeys.pop(profile_key, None)
        self._profiles.set_macro_hotkeys(hotkeys)
        if self._is_running and value:
            self._hotkey_manager.register(
                value, self._register_callback_for_macro_hotkey(profile_key)
            )

    def _build_macro_tab(self, parent: ctk.CTkFrame) -> None:
        """建立「巨集」分頁：熱鍵設定 + 多槽位可捲動清單 + 新增按鈕。"""
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(1, weight=1)

        # ── 全局熱鍵設定卡片 ─────────────────────────────────────────
        hk_card = ctk.CTkFrame(parent, corner_radius=10)
        hk_card.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        hk_card.grid_columnconfigure(0, weight=1)

        _hk_pad_vals = [PAD_COMBO_NONE_LABEL] + list(PHYSICAL_BUTTON_DISPLAY.values())

        title_row = ctk.CTkFrame(hk_card, fg_color="transparent")
        title_row.pack(fill="x", padx=14, pady=(10, 6))
        title_row.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            title_row,
            text="全局熱鍵",
            font=FONT_TITLE,
            anchor="w",
        ).pack(side="left")

        ctk.CTkButton(
            title_row,
            text="設定…",
            width=72,
            height=26,
            fg_color="transparent",
            border_width=1,
            command=self._open_macro_global_hotkeys,
        ).pack(side="right")

        ctk.CTkLabel(
            hk_card,
            text="停止巨集、實體切槽、雙槽同步 · 啟動模擬後生效",
            font=FONT_SM,
            text_color=HINT_GRAY,
            anchor="w",
        ).pack(fill="x", padx=14, pady=(0, 8))

        self._macro_hk_win = ctk.CTkToplevel(self)
        self._macro_hk_win.withdraw()
        self._macro_hk_win.title("全局熱鍵")
        self._macro_hk_win.geometry("520x420")
        self._macro_hk_win.protocol(
            "WM_DELETE_WINDOW", self._hide_macro_global_hotkeys,
        )
        hk_body = ctk.CTkScrollableFrame(self._macro_hk_win, fg_color="transparent")
        hk_body.pack(fill="both", expand=True, padx=10, pady=10)
        self._build_macro_global_hotkeys_content(hk_body, _hk_pad_vals)

        # ── 可捲動的槽位容器 ─────────────────────────────────────────
        self._macro_scroll = ctk.CTkScrollableFrame(parent, label_text="")
        self._macro_scroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=(2, 4))
        self._macro_scroll.grid_columnconfigure(0, weight=1)

        # ── 底部工具列 ───────────────────────────────────────────────
        footer = ctk.CTkFrame(parent, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", padx=8, pady=(2, 8))

        self._add_slot_btn = ctk.CTkButton(
            footer, text="＋  新增巨集槽", width=130,
            fg_color="transparent", border_width=1,
            command=self._add_macro_slot,
        )
        self._add_slot_btn.pack(side="left", padx=(0, 10))

        self._slot_count_label = ctk.CTkLabel(
            footer, text="",
            font=FONT_SM, text_color=HINT_GRAY,
        )
        self._slot_count_label.pack(side="left")

        # 從設定檔載入全局熱鍵並刷新面板
        saved_hk = self._profiles.get_macro_hotkeys()
        for key, attr in (
            ("global_stop", "_global_stop_key"),
            ("physical_route_toggle", "_physical_route_hotkey"),
            ("physical_dual_sync_toggle", "_physical_dual_sync_hotkey"),
        ):
            raw = saved_hk.get(key)
            if raw:
                setattr(self, attr, normalize_hotkey_spec(str(raw)) or str(raw))
        for panel in self._macro_hk_panels:
            panel.refresh_ui()

        # 依設定檔還原槽位數（至少 2 個）
        initial_slots = self._macro_slot_count_from_profile()
        for _ in range(initial_slots):
            self._add_macro_slot()

    def _hide_macro_global_hotkeys(self) -> None:
        for panel in self._macro_hk_panels:
            panel.cancel_capture()
        if hasattr(self, "_macro_hk_win") and self._macro_hk_win.winfo_exists():
            self._macro_hk_win.withdraw()

    def _open_macro_global_hotkeys(self) -> None:
        if not hasattr(self, "_macro_hk_win") or not self._macro_hk_win.winfo_exists():
            return
        self._macro_hk_win.deiconify()
        self._macro_hk_win.lift()
        self._macro_hk_win.focus_force()

    def _build_macro_global_hotkeys_content(
        self, parent: ctk.CTkFrame, hk_pad_vals: list[str],
    ) -> None:
        self._macro_hk_panels.clear()
        specs = (
            (
                "全局停止：",
                "停止所有執行中的巨集槽",
                "global_stop",
            ),
            (
                "切換熱鍵：",
                "實體輸出暫切虛擬手把 2（再開關回虛擬 1）",
                "physical_route_toggle",
            ),
            (
                "同步熱鍵：",
                "實體雙槽同步（同時映射至虛擬 1 與 2；開啟時暫停跟隨）",
                "physical_dual_sync_toggle",
            ),
        )
        for label, desc, profile_key in specs:
            panel = MacroHotkeyBindingPanel(
                parent,
                label=label,
                description=desc,
                profile_key=profile_key,
                get_hotkey=lambda k=profile_key: self._get_macro_hotkey_value(k),
                set_hotkey=lambda v, k=profile_key: self._set_macro_hotkey_value(k, v),
                on_capture_start=self._on_capture_start,
                on_capture_end=self._on_capture_end,
                schedule=lambda fn: self.after(0, fn),
                pad_combo_values=hk_pad_vals,
            )
            panel.pack(fill="x", pady=(0, 12))
            self._macro_hk_panels.append(panel)

    _MAX_MACRO_SLOTS = 5

    def _macro_slot_count_from_profile(self) -> int:
        """從 macro_hotkeys / macro_scripts 的 slot_N 鍵推斷 UI 槽位數。"""
        indices: set[int] = set()
        for mapping in (
            self._profiles.get_macro_hotkeys(),
            self._profiles.get_macro_scripts(),
        ):
            for key in mapping:
                if key.startswith("slot_"):
                    try:
                        indices.add(int(key.split("_", 1)[1]))
                    except ValueError:
                        pass
        if not indices:
            return 2
        return min(self._MAX_MACRO_SLOTS, max(2, max(indices) + 1))

    def _add_macro_slot(self) -> None:
        """新增一個巨集槽位（最多 _MAX_MACRO_SLOTS 個）。"""
        if len(self._macro_slots) >= self._MAX_MACRO_SLOTS:
            messagebox.showinfo(
                "已達上限",
                f"最多同時管理 {self._MAX_MACRO_SLOTS} 個巨集槽位。",
                parent=self,
            )
            return

        idx = len(self._macro_slots)
        slot = MacroSlotWidget(
            parent=self._macro_scroll,
            slot_index=idx,
            controller_count=CONTROLLER_COUNT,
            on_remove=self._remove_macro_slot,
            on_hotkey_capture_start=self._on_capture_start,
            on_hotkey_capture_end=self._on_capture_end,
            controller_gate=self._controller_gate,
            pause_follow_for_controller=self._pause_follow_for_controller,
        )
        slot.on_hotkey_changed = lambda key, s=slot: self._on_slot_hotkey_changed(s, key)
        slot.on_script_path_changed = lambda p, s=slot: self._on_slot_script_changed(s, p)
        slot.pack(fill="x", padx=4, pady=4)
        self._macro_slots.append(slot)

        # 從設定檔載入此槽位的已儲存熱鍵
        saved_hk = self._profiles.get_macro_hotkeys()
        saved_key = saved_hk.get(f"slot_{idx}")
        if saved_key:
            slot.set_hotkey_display(saved_key)

        # 從設定檔還原腳本路徑（在 activate 之前設定，讓引擎啟動時自動載入）
        saved_scripts = self._profiles.get_macro_scripts()
        saved_path = saved_scripts.get(f"slot_{idx}")
        if saved_path:
            slot.load_path(saved_path)

        # 若模擬已在執行，立即啟用此槽位並註冊熱鍵
        if self._is_running and self._manager:
            slot.activate(self._manager)
            if saved_key:
                self._hotkey_manager.register(
                    saved_key,
                    lambda i=idx: self.after(0, lambda ii=i: self._trigger_slot_hotkey(ii)),
                )

        self._update_slot_count_label()

    def _remove_macro_slot(self, slot: MacroSlotWidget) -> None:
        """移除指定槽位，清除熱鍵，並重新編號剩餘槽位與設定檔鍵。"""
        if slot not in self._macro_slots:
            return
        old_key = slot.get_hotkey()
        if old_key:
            self._hotkey_manager.unregister(old_key)
        slot.deactivate()
        slot.pack_forget()
        slot.destroy()
        self._macro_slots.remove(slot)

        new_hotkeys: dict = {}
        new_scripts: dict = {}
        for k, v in self._profiles.get_macro_hotkeys().items():
            if not k.startswith("slot_"):
                new_hotkeys[k] = v
        for k, v in self._profiles.get_macro_scripts().items():
            if not k.startswith("slot_"):
                new_scripts[k] = v

        for i, s in enumerate(self._macro_slots):
            s.update_slot_number(i)
            hk = s.get_hotkey()
            if hk:
                new_hotkeys[f"slot_{i}"] = hk
            sp = getattr(s, "_script_path", None)
            if sp:
                new_scripts[f"slot_{i}"] = macro_script_to_relative(sp)

        self._profiles.set_macro_hotkeys(new_hotkeys)
        self._profiles.set_macro_scripts(new_scripts)
        self._update_slot_count_label()

    def _update_slot_count_label(self) -> None:
        n = len(self._macro_slots)
        limit = self._MAX_MACRO_SLOTS
        if hasattr(self, "_slot_count_label"):
            self._slot_count_label.configure(
                text=f"{n} / {limit} 個槽位"
                     + ("（已滿）" if n >= limit else ""),
                text_color="#707070" if n >= limit else HINT_GRAY,
            )
        if hasattr(self, "_add_slot_btn"):
            self._add_slot_btn.configure(
                state="disabled" if n >= limit else "normal"
            )

