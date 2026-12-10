"""
ui/follow_slot_panel.py
單個跟隨槽 UI 面板

封裝「自動跟隨」所有 UI 與邏輯，供 AppWindow._build_follow_tab()
建立多個獨立槽位（slot 0 / slot 1）時各自實例化一份。

每個 FollowSlotPanel 擁有：
  - 獨立的 FollowController 實例（模擬啟動後建立）
  - 獨立的設定（從 ProfileManager.get_follow_settings(slot=N) 讀取）
  - 獨立的偵錯視窗
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import messagebox
from typing import Callable, Optional

import customtkinter as ctk
import numpy as np

from automation.follow_controller import FollowController, FollowState, STATUS_TEXT, STATUS_COLOR
from core.gamepad_manager import GamepadManager
from core.feedback_sound import play_follow_off, play_follow_on
from core.hotkey_spec import (
    format_hotkey_display,
    normalize_hotkey_spec,
)
from core.hotkey_capture import KeyboardCaptureSession
from core.hotkey_manager import HotkeyManager
from core.controller_gate import ControllerGate
from core.profile_manager import ProfileManager, CONTROLLER_COUNT
from ui.follow_debug_window import FollowDebugWindowMixin
from ui.follow_hotkey_row import FollowHotkeyRowMixin
from ui.follow_preview import follow_preview_needs_decoded_bgr
from ui.follow_ui_constants import (
    FOLLOW_CANVAS_W,
    FOLLOW_CANVAS_H,
    FOLLOW_DEBUG_W,
    FOLLOW_DEBUG_H,
    PREVIEW_FRAME_STRIDE,
)
from ui.follow_vision_settings import FollowVisionSettingsMixin
from ui.theme import (
    FONT_BODY,
    FONT_H2,
    FONT_MONO,
    FONT_SM,
    FONT_TITLE,
    HINT_GRAY,
)
from vision.shared_minimap_analysis import SharedMinimapAnalysis
from vision.shared_minimap_grab import SharedMinimapGrabber

_BLINK_BUTTON_CHOICES: tuple[str, ...] = ("A", "B", "X", "Y")


class FollowSlotPanel(
    FollowHotkeyRowMixin,
    FollowVisionSettingsMixin,
    FollowDebugWindowMixin,
    ctk.CTkFrame,
):
    """
    單個跟隨槽 UI 面板。

    用法：
        panel = FollowSlotPanel(
            parent         = some_frame,
            slot_index     = 0,
            profile_manager= pm,
            get_manager    = lambda: app._manager,
            hotkey_manager = hkm,
        )
        panel.pack(fill="both", expand=True)
        # 模擬開始時
        panel.on_simulation_start()
        # 模擬停止時
        panel.on_simulation_stop()
    """

    _FOLLOW_CANVAS_W = FOLLOW_CANVAS_W


    _FOLLOW_CANVAS_H = FOLLOW_CANVAS_H


    _DBG_W = FOLLOW_DEBUG_W


    _DBG_H = FOLLOW_DEBUG_H


    _PREVIEW_FRAME_STRIDE = PREVIEW_FRAME_STRIDE


    _SAVE_DEBOUNCE_MS = 400


    def __init__(
        self,
        parent,
        slot_index: int,
        profile_manager: ProfileManager,
        get_manager: Callable[[], GamepadManager | None],
        hotkey_manager: HotkeyManager,
        *,
        shared_grabber: SharedMinimapGrabber | None = None,
        shared_analysis: SharedMinimapAnalysis | None = None,
        is_tab_visible: Callable[[], bool] | None = None,
        is_dual_sync_active: Callable[[], bool] | None = None,
        controller_gate: ControllerGate | None = None,
    ) -> None:
        super().__init__(parent, fg_color="transparent")

        self._slot_index   = slot_index
        self._profiles     = profile_manager
        self._get_manager  = get_manager
        self._hotkey_manager = hotkey_manager
        self._controller_gate = controller_gate
        self._shared_grabber: SharedMinimapGrabber | None = shared_grabber
        self._shared_analysis: SharedMinimapAnalysis | None = shared_analysis
        self._is_tab_visible = (
            is_tab_visible if is_tab_visible is not None else (lambda: True)
        )
        self._is_dual_sync_active = (
            is_dual_sync_active if is_dual_sync_active is not None else (lambda: False)
        )
        self._paused_by_dual_sync: bool = False
        self._save_debounce_after: Optional[str] = None
        self._preview_frame_counter = 0
        self._last_follow_status: str = "stopped"

        # 跟隨控制器（模擬開始後才建立）
        self._ctrl: FollowController | None = None

        # 畫布 GC 保護
        self._follow_photo: tk.PhotoImage | None = None
        self._follow_debug_win: ctk.CTkToplevel | None = None
        self._follow_debug_canvas: tk.Canvas | None = None
        self._follow_debug_photo: tk.PhotoImage | None = None
        self._follow_reporter: object | None = None
        self._pending_follow_state: FollowState | None = None
        self._follow_update_scheduled: bool = False

        # 熱鍵捕獲狀態
        self._hk_capture_session: KeyboardCaptureSession | None = None
        self._follow_pad_combo_suppress: bool = False

        self._build_ui()

    # ── 公開 API ─────────────────────────────────────────────────────────

    @property
    def slot_index(self) -> int:
        return self._slot_index

    @property
    def controller_index(self) -> int:
        if hasattr(self, "_ctrl_var"):
            return int(self._ctrl_var.get())
        return int(
            self._profiles.get_follow_settings(self._slot_index).get("controller", 0)
        )

    @property
    def is_follow_running(self) -> bool:
        return self._ctrl is not None and self._ctrl.is_running

    def pause_for_controller_gate(self) -> None:
        """被巨集搶佔同控制器時停止跟隨。"""
        if self._ctrl is not None and self._ctrl.is_running:
            self._ctrl.stop(join=True)
            self._refresh_start_btn()


    def set_shared_grabber(self, grabber: SharedMinimapGrabber | None) -> None:
        self._shared_grabber = grabber
        if self._ctrl is not None:
            self._ctrl.shared_minimap_grabber = grabber

    def set_shared_analysis(self, analysis: SharedMinimapAnalysis | None) -> None:
        self._shared_analysis = analysis
        if self._ctrl is not None:
            self._ctrl.shared_minimap_analysis = analysis
            if analysis is not None:
                self._ctrl.shared_minimap_grabber = None


    def flush_pending_save(self) -> None:
        self._cancel_save_debounce()
        if hasattr(self, "_ctrl_var"):
            self._persist_settings()


    def reregister_follow_hotkey_if_active(self) -> None:
        """模擬執行中、全局熱鍵曾 unregister_all 後，依設定檔重新登記本槽跟隨熱鍵。"""
        if self._ctrl is None:
            return
        _def = "f9" if self._slot_index == 0 else "f10"
        hk = self._profiles.get_follow_settings(self._slot_index).get("follow_hotkey", _def)
        hk = normalize_hotkey_spec(str(hk)) if hk else ""
        if not hk:
            hk = _def
        try:
            self._hotkey_manager.register(hk, lambda: self.after(0, self._toggle_follow))
        except Exception:
            pass


    def reload_ui_from_profile(self) -> None:
        """從 ProfileManager（已與磁碟同步）重新套用本槽 UI；不觸發 debounce 寫檔。"""
        if not hasattr(self, "_ctrl_var"):
            return
        self._cancel_save_debounce()
        fs = self._profiles.get_follow_settings(self._slot_index)

        ci = int(fs.get("controller", 0))
        self._ctrl_var.set(ci)
        self._ctrl_str_var.set(str(ci + 1))

        self._stopdist_var.set(float(fs.get("stop_distance", 25.0)))
        self._stopdist_lbl.configure(text=f"{int(self._stopdist_var.get())} px")

        self._mag_var.set(float(fs.get("stick_magnitude", 1.0)))
        self._mag_lbl.configure(text=f"{self._mag_var.get():.2f}")

        self._invert_var.set(bool(fs.get("invert_y", False)))
        self._pick_far_var.set(bool(fs.get("follow_pick_farthest_target", False)))
        self._pick_self_center_var.set(
            bool(fs.get("follow_pick_closest_self_center", True))
        )

        if hasattr(self, "_blink_enabled_var"):
            self._blink_enabled_var.set(bool(fs.get("follow_blink_enabled", False)))
            _bb = str(fs.get("follow_blink_button", "B"))
            if _bb not in _BLINK_BUTTON_CHOICES:
                _bb = "B"
            self._blink_button_var.set(_bb)
            _bd = max(40.0, min(150.0, float(fs.get("follow_blink_min_distance_px", 80.0))))
            self._blink_dist_var.set(_bd)
            if hasattr(self, "_blink_dist_lbl"):
                self._blink_dist_lbl.configure(text=f"{int(_bd)} px")
            _bc = max(1.0, min(10.0, float(fs.get("follow_blink_cooldown_sec", 3.0))))
            self._blink_cd_var.set(_bc)
            if hasattr(self, "_blink_cd_lbl"):
                self._blink_cd_lbl.configure(text=f"{_bc:.1f} 秒")

        self._margin_var.set(int(fs.get("wall_margin_px", 8)))
        if hasattr(self, "_margin_lbl"):
            self._margin_lbl.configure(text=f"{self._margin_var.get()} px")

        _fps = max(1, min(20, int(round(float(fs.get("follow_update_fps", 8.0))))))
        self._follow_fps_var.set(_fps)
        if hasattr(self, "_follow_fps_lbl"):
            self._follow_fps_lbl.configure(text=f"{_fps} Hz")

        _coast = max(0.0, min(2.0, float(fs.get("coast_stick_sec", 1.0))))
        self._coast_var.set(_coast)
        if hasattr(self, "_coast_lbl"):
            self._coast_lbl.configure(
                text="關閉" if _coast < 0.001 else f"{_coast:.2f} 秒",
            )

        _lt = max(0, min(120, int(round(float(fs.get("lost_timeout_sec", 30))))))
        self._lost_timeout_var.set(_lt)
        if hasattr(self, "_lost_timeout_lbl"):
            self._lost_timeout_lbl.configure(
                text="關閉" if _lt == 0 else f"{_lt} 秒",
            )

        self._debug_var.set(bool(fs.get("debug_mode", False)))

        if hasattr(self, "_report_enabled_var"):
            self._report_enabled_var.set(bool(fs.get("follow_report_enabled", False)))
            _riv = max(2.0, min(30.0, float(fs.get("follow_report_interval_sec", 5.0))))
            self._report_interval_var.set(_riv)
            if hasattr(self, "_report_interval_lbl"):
                self._report_interval_lbl.configure(text=f"{_riv:.0f} 秒")
            self._report_events_var.set(
                bool(fs.get("follow_report_events_enabled", True))
            )
            self._report_output_var.set(
                str(fs.get("follow_report_output_dir", "reports"))
            )
            self._report_save_raw_var.set(
                bool(fs.get("follow_report_save_raw", False))
            )
            self._report_save_mask_var.set(
                bool(fs.get("follow_report_save_wall_mask", False))
            )
            self._report_max_frames_var.set(
                max(50, min(2000, int(fs.get("follow_report_max_frames", 500))))
            )

        _def_hk = "f9" if self._slot_index == 0 else "f10"
        hk_saved = normalize_hotkey_spec(str(fs.get("follow_hotkey", _def_hk))) or _def_hk
        self._hotkey_var.set(hk_saved)
        fd = format_hotkey_display(hk_saved)
        if hasattr(self, "_hk_btn"):
            self._hk_btn.configure(
                text=f"[{fd}]",
                fg_color=("gray75", "gray25"),
                hover_color=("gray65", "gray32"),
            )
        self._sync_follow_pad_combo()

        cr = fs.get(
            "capture_region",
            {"top": 10, "left": 1562, "width": 344, "height": 251},
        )
        if hasattr(self, "_cap_vars"):
            self._cap_vars["left"].set(str(int(cr.get("left", 1562))))
            self._cap_vars["top"].set(str(int(cr.get("top", 10))))
            self._cap_vars["width"].set(str(int(cr.get("width", 344))))
            self._cap_vars["height"].set(str(int(cr.get("height", 251))))

        _hsv_map = [
            ("self", "self_hsv_lower", "self_hsv_upper"),
            ("target", "target_hsv_lower", "target_hsv_upper"),
            ("wall", "wall_hsv_lower", "wall_hsv_upper"),
        ]
        if hasattr(self, "_hsv_vars"):
            for grp_key, lk, uk in _hsv_map:
                lv = fs.get(lk, [0, 0, 0])
                uv = fs.get(uk, [179, 255, 255])
                g = self._hsv_vars.get(grp_key)
                if not g:
                    continue
                for i, ch in enumerate(["h", "s", "v"]):
                    g[f"{ch}_l"].set(str(int(lv[i])))
                    g[f"{ch}_u"].set(str(int(uv[i])))


    def on_simulation_start(self) -> None:
        """模擬啟動後呼叫：建立 FollowController 並啟用按鈕。"""
        manager = self._get_manager()
        if manager is None:
            return
        self._ctrl = FollowController(manager)
        if self._shared_analysis is not None:
            self._ctrl.shared_minimap_analysis = self._shared_analysis
        elif self._shared_grabber is not None:
            self._ctrl.shared_minimap_grabber = self._shared_grabber
        self._ctrl.on_update = self._schedule_follow_update
        self._ctrl.on_finished = lambda: self.after(0, self._on_follow_finished)
        self._ctrl.on_error    = lambda e: self.after(0, lambda err=e: self._on_follow_error(err))
        self._refresh_start_btn()

        # 向 HotkeyManager 登記此槽的跟隨熱鍵（鍵盤或 pad:CODE）
        _def = "f9" if self._slot_index == 0 else "f10"
        hk = self._profiles.get_follow_settings(self._slot_index).get("follow_hotkey", _def)
        hk = normalize_hotkey_spec(str(hk)) if hk else ""
        if not hk:
            hk = _def
        if hk:
            try:
                self._hotkey_manager.register(hk, lambda: self.after(0, self._toggle_follow))
            except Exception:
                pass


    def on_simulation_stop(self) -> None:
        """模擬停止前呼叫：停止並釋放 FollowController，解除熱鍵。"""
        self._paused_by_dual_sync = False
        self._follow_reporter = None
        self._pending_follow_state = None
        self._follow_update_scheduled = False
        if self._ctrl:
            self._ctrl.reporter = None
            self._ctrl.close()
            self._ctrl = None
        self._close_debug_win_only()
        self._refresh_start_btn()


    def pause_for_dual_sync(self) -> None:
        """雙槽同步開啟時暫停跟隨（若正在運行）。"""
        if self._ctrl is None or not self._ctrl.is_running:
            return
        self._paused_by_dual_sync = True
        self._ctrl.stop(join=True)
        self._close_debug_win()
        self._refresh_start_btn()


    def resume_after_dual_sync(self) -> None:
        """雙槽同步關閉後恢復先前因同步而暫停的跟隨。"""
        if not self._paused_by_dual_sync or self._ctrl is None:
            return
        self._paused_by_dual_sync = False
        self._start_follow()


    def _build_ui(self) -> None:
        try:
            from PIL import Image, ImageTk  # noqa: F401
        except ImportError:
            ctk.CTkLabel(
                self, text="需安裝 Pillow 才能使用此功能\npip install pillow",
                font=FONT_BODY,
            ).pack(expand=True)
            return

        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)

        # ── 讀取設定 ──────────────────────────────────────────────────
        _fs = self._profiles.get_follow_settings(self._slot_index)
        self._init_extended_setting_vars(_fs)
        _def_hk = "f9" if self._slot_index == 0 else "f10"
        _hk_raw = _fs.get("follow_hotkey", _def_hk)
        _hk_saved = normalize_hotkey_spec(str(_hk_raw)) or _def_hk
        self._hotkey_var = tk.StringVar(value=_hk_saved)

        # ── 小地圖預覽卡片（左欄）──────────────────────────────────────
        map_card = ctk.CTkFrame(self, corner_radius=10)
        map_card.grid(row=0, column=0, sticky="nw", padx=(8, 4), pady=(8, 4))
        map_card.grid_columnconfigure(0, weight=1)

        hdr = ctk.CTkFrame(map_card, fg_color="transparent")
        hdr.pack(fill="x", padx=10, pady=(8, 4))
        ctk.CTkLabel(
            hdr, text="小地圖預覽",
            font=FONT_H2, anchor="w",
        ).pack(side="left")
        ctk.CTkLabel(
            hdr, text=f"( {self._FOLLOW_CANVAS_W} × {self._FOLLOW_CANVAS_H} )",
            font=FONT_SM, text_color=HINT_GRAY,
        ).pack(side="right")

        canvas_wrap = ctk.CTkFrame(
            map_card, fg_color=("gray20", "gray10"),
            width=self._FOLLOW_CANVAS_W, height=self._FOLLOW_CANVAS_H,
            corner_radius=6,
        )
        canvas_wrap.pack(padx=10, pady=(6, 8))
        canvas_wrap.pack_propagate(False)

        self._canvas = tk.Canvas(
            canvas_wrap,
            width=self._FOLLOW_CANVAS_W,
            height=self._FOLLOW_CANVAS_H,
            bg="#111111",
            highlightthickness=0,
        )
        self._canvas.pack(fill="both", expand=True)
        self._canvas_hint = self._canvas.create_text(
            self._FOLLOW_CANVAS_W // 2, self._FOLLOW_CANVAS_H // 2,
            text="啟動模擬後可在此看到即時小地圖\n（開始跟隨後自動更新）",
            fill="#A0A0A0", font=("Microsoft JhengHei", 11), justify="center",
        )

        # ── 右欄：狀態 + 按鈕 ─────────────────────────────────────────
        right_col = ctk.CTkFrame(self, fg_color="transparent")
        right_col.grid(row=0, column=1, sticky="new", padx=(4, 8), pady=(8, 4))

        # ── 狀態卡片 ───────────────────────────────────────────────────
        st_card = ctk.CTkFrame(right_col, corner_radius=10)
        st_card.pack(fill="x", pady=(0, 6))

        st_top = ctk.CTkFrame(st_card, fg_color="transparent")
        st_top.pack(fill="x", padx=12, pady=(6, 4))
        ctk.CTkLabel(st_top, text="狀態", font=FONT_H2, anchor="w").pack(
            side="left", padx=(0, 8),
        )
        self._status_lbl = ctk.CTkLabel(
            st_top, text="  已停止  ",
            font=FONT_H2,
            text_color="#FF5555",
            fg_color=STATUS_COLOR["stopped"][0],
            corner_radius=6, width=90,
        )
        self._status_lbl.pack(side="left", padx=(0, 10))
        ctk.CTkLabel(
            st_top, text="·", font=FONT_SM, text_color=HINT_GRAY,
        ).pack(side="left", padx=(0, 6))
        self._fps_lbl = ctk.CTkLabel(st_top, text="FPS: —", font=FONT_MONO)
        self._fps_lbl.pack(side="left", padx=(0, 10))
        self._path_lbl = ctk.CTkLabel(st_top, text="路徑: —步", font=FONT_MONO)
        self._path_lbl.pack(side="left", padx=(0, 10))
        self._dist_lbl = ctk.CTkLabel(st_top, text="距離: — px", font=FONT_MONO)
        self._dist_lbl.pack(side="left", padx=(0, 0))

        pos_row = ctk.CTkFrame(st_card, fg_color="transparent")
        pos_row.pack(fill="x", padx=12, pady=(0, 8))

        self._self_lbl = ctk.CTkLabel(
            pos_row, text="自身：—", font=FONT_MONO, text_color=HINT_GRAY,
        )
        self._self_lbl.pack(side="left", padx=(0, 20))

        self._target_lbl = ctk.CTkLabel(
            pos_row, text="目標：—", font=FONT_MONO, text_color=HINT_GRAY,
        )
        self._target_lbl.pack(side="left")

        # ── 啟停按鈕（右欄狀態下方）────────────────────────────────────
        btn_card = ctk.CTkFrame(right_col, fg_color="transparent")
        btn_card.pack(fill="x")

        self._start_btn = ctk.CTkButton(
            btn_card,
            text="▶  開始跟隨",
            width=140, height=36,
            font=FONT_TITLE,
            command=self._toggle_follow,
            state="disabled",
        )
        self._start_btn.pack(side="left", padx=(8, 0))

        ctk.CTkLabel(
            btn_card,
            text="需先啟動模擬",
            font=FONT_SM,
            text_color=HINT_GRAY,
        ).pack(side="left", padx=(10, 0))

        # ── 設定卡片（全寬）──────────────────────────────────────────
        cfg_card = ctk.CTkFrame(self, corner_radius=10)
        cfg_card.grid(row=1, column=0, columnspan=2, sticky="ew", padx=8, pady=4)
        cfg_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            cfg_card, text="設定",
            font=FONT_H2, anchor="w",
        ).grid(row=0, column=0, columnspan=4, sticky="w", padx=14, pady=(10, 6))

        # 控制器選擇
        ctk.CTkLabel(cfg_card, text="控制器", font=FONT_BODY).grid(
            row=1, column=0, sticky="w", padx=(14, 6), pady=8,
        )
        self._ctrl_var = ctk.IntVar(value=_fs["controller"])
        self._ctrl_str_var = tk.StringVar(value=str(_fs["controller"] + 1))
        self._ctrl_combo = ctk.CTkComboBox(
            cfg_card,
            values=[str(i + 1) for i in range(CONTROLLER_COUNT)],
            variable=self._ctrl_str_var,
            width=70, height=26,
            command=lambda v: (
                self._ctrl_var.set(int(v) - 1),
                self._schedule_save_settings(),
            ),
        )
        self._ctrl_combo.grid(row=1, column=1, sticky="w", padx=(0, 20), pady=8)

        # 停止距離
        ctk.CTkLabel(cfg_card, text="停止距離", font=FONT_BODY).grid(
            row=1, column=2, sticky="w", padx=(0, 6), pady=8,
        )
        self._stopdist_var = ctk.DoubleVar(value=_fs["stop_distance"])
        stopdist_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        stopdist_row.grid(row=1, column=3, sticky="w", padx=(0, 14), pady=8)
        ctk.CTkSlider(
            stopdist_row, from_=5, to=100, width=130,
            variable=self._stopdist_var,
        ).pack(side="left")
        self._stopdist_lbl = ctk.CTkLabel(
            stopdist_row, text=f"{int(_fs['stop_distance'])} px", font=FONT_BODY, width=40,
        )
        self._stopdist_lbl.pack(side="left", padx=(4, 0))
        self._stopdist_var.trace_add(
            "write",
            lambda *_: (
                self._stopdist_lbl.configure(text=f"{int(self._stopdist_var.get())} px"),
                self._schedule_save_settings(),
            ),
        )

        # 搖桿強度
        ctk.CTkLabel(cfg_card, text="搖桿強度", font=FONT_BODY).grid(
            row=2, column=0, sticky="w", padx=(14, 6), pady=8,
        )
        self._mag_var = ctk.DoubleVar(value=_fs["stick_magnitude"])
        mag_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        mag_row.grid(row=2, column=1, sticky="w", padx=(0, 20), pady=8)
        ctk.CTkSlider(
            mag_row, from_=0.1, to=1.0, width=130,
            variable=self._mag_var,
        ).pack(side="left")
        self._mag_lbl = ctk.CTkLabel(
            mag_row, text=f"{_fs['stick_magnitude']:.2f}", font=FONT_BODY, width=32,
        )
        self._mag_lbl.pack(side="left", padx=(4, 0))
        self._mag_var.trace_add(
            "write",
            lambda *_: (
                self._mag_lbl.configure(text=f"{self._mag_var.get():.2f}"),
                self._schedule_save_settings(),
            ),
        )

        # 反轉 Y 軸
        ctk.CTkLabel(cfg_card, text="反轉 Y 軸", font=FONT_BODY).grid(
            row=2, column=2, sticky="w", padx=(0, 6), pady=8,
        )
        self._invert_var = ctk.BooleanVar(value=_fs["invert_y"])
        ctk.CTkCheckBox(
            cfg_card, text="", variable=self._invert_var,
            width=30, height=26,
            command=self._schedule_save_settings,
        ).grid(row=2, column=3, sticky="w", padx=(0, 14), pady=8)

        tools_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        tools_row.grid(row=3, column=0, columnspan=4, sticky="ew", padx=14, pady=(4, 10))

        ctk.CTkButton(
            tools_row, text="進階設定…", width=100, height=28,
            fg_color="transparent", border_width=1,
            command=self._open_advanced_settings,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            tools_row, text="截圖與顏色…", width=110, height=28,
            fg_color="transparent", border_width=1,
            command=self._open_vision_settings,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkCheckBox(
            tools_row, text="偵錯視窗",
            variable=self._debug_var,
            font=FONT_BODY,
            command=lambda: (
                self._on_debug_toggled(),
                self._schedule_save_settings(),
            ),
        ).pack(side="left")


    def _init_extended_setting_vars(self, fs: dict) -> None:
        """進階／視覺設定變數（主畫面僅保留基本項，其餘在彈窗）。"""
        self._pick_far_var = ctk.BooleanVar(
            value=bool(fs.get("follow_pick_farthest_target", False))
        )
        self._pick_self_center_var = ctk.BooleanVar(
            value=bool(fs.get("follow_pick_closest_self_center", True))
        )
        self._blink_enabled_var = ctk.BooleanVar(
            value=bool(fs.get("follow_blink_enabled", False))
        )
        _blink_btn = str(fs.get("follow_blink_button", "B"))
        if _blink_btn not in _BLINK_BUTTON_CHOICES:
            _blink_btn = "B"
        self._blink_button_var = tk.StringVar(value=_blink_btn)
        _blink_dist = max(40.0, min(150.0, float(fs.get("follow_blink_min_distance_px", 80.0))))
        self._blink_dist_var = ctk.DoubleVar(value=_blink_dist)
        _blink_cd = max(1.0, min(10.0, float(fs.get("follow_blink_cooldown_sec", 3.0))))
        self._blink_cd_var = ctk.DoubleVar(value=_blink_cd)
        self._margin_var = ctk.IntVar(value=int(fs.get("wall_margin_px", 8)))
        _fps_default = max(1, min(20, int(round(float(fs.get("follow_update_fps", 8.0))))))
        self._follow_fps_var = ctk.IntVar(value=_fps_default)
        _coast_default = max(0.0, min(2.0, float(fs.get("coast_stick_sec", 1.0))))
        self._coast_var = tk.DoubleVar(value=_coast_default)
        _lt_default = max(0, min(120, int(round(float(fs.get("lost_timeout_sec", 30))))))
        self._lost_timeout_var = ctk.IntVar(value=_lt_default)
        self._debug_var = ctk.BooleanVar(value=bool(fs.get("debug_mode", False)))

        self._report_enabled_var = ctk.BooleanVar(
            value=bool(fs.get("follow_report_enabled", False))
        )
        _report_iv = max(2.0, min(30.0, float(fs.get("follow_report_interval_sec", 5.0))))
        self._report_interval_var = ctk.DoubleVar(value=_report_iv)
        self._report_events_var = ctk.BooleanVar(
            value=bool(fs.get("follow_report_events_enabled", True))
        )
        self._report_output_var = tk.StringVar(
            value=str(fs.get("follow_report_output_dir", "reports"))
        )
        self._report_save_raw_var = ctk.BooleanVar(
            value=bool(fs.get("follow_report_save_raw", False))
        )
        self._report_save_mask_var = ctk.BooleanVar(
            value=bool(fs.get("follow_report_save_wall_mask", False))
        )
        _max_f = max(50, min(2000, int(fs.get("follow_report_max_frames", 500))))
        self._report_max_frames_var = ctk.IntVar(value=_max_f)

        _cr = fs.get("capture_region", {"top": 10, "left": 1562, "width": 344, "height": 251})
        self._cap_vars = {
            key: ctk.StringVar(value=str(_cr.get(key, default)))
            for key, default in (
                ("left", 1562), ("top", 10), ("width", 344), ("height", 251)
            )
        }

        self._hsv_vars = {}
        _hsv_groups = [
            ("self", "self_hsv_lower", "self_hsv_upper"),
            ("target", "target_hsv_lower", "target_hsv_upper"),
            ("wall", "wall_hsv_lower", "wall_hsv_upper"),
        ]
        for grp_key, lower_key, upper_key in _hsv_groups:
            lower_vals = fs.get(lower_key, [0, 0, 0])
            upper_vals = fs.get(upper_key, [179, 255, 255])
            self._hsv_vars[grp_key] = {}
            for i, ch in enumerate(["h", "s", "v"]):
                self._hsv_vars[grp_key][f"{ch}_l"] = ctk.StringVar(
                    value=str(int(lower_vals[i]))
                )
                self._hsv_vars[grp_key][f"{ch}_u"] = ctk.StringVar(
                    value=str(int(upper_vals[i]))
                )


    def _open_advanced_settings(self) -> None:
        from ui.settings_window import open_settings_window

        fs = self._profiles.get_follow_settings(self._slot_index)
        win, body = open_settings_window(
            self,
            title=f"跟隨 {self._slot_index + 1} · 進階設定",
            width=580,
            height=720,
            scrollable=False,
        )
        self._build_advanced_settings_ui(body, fs)
        win.protocol("WM_DELETE_WINDOW", lambda: (win.grab_release(), win.destroy()))


    def _build_advanced_settings_ui(self, parent: ctk.CTkFrame, fs: dict) -> None:
        parent.grid_columnconfigure(0, weight=1)

        ctk.CTkCheckBox(
            parent,
            text="雙目標時跟隨較遠者",
            variable=self._pick_far_var,
            font=FONT_BODY,
            command=self._schedule_save_settings,
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))

        ctk.CTkCheckBox(
            parent,
            text="雙自身標記時選接近畫面中心者",
            variable=self._pick_self_center_var,
            font=FONT_BODY,
            command=self._schedule_save_settings,
        ).grid(row=1, column=0, sticky="w", pady=(0, 8))

        ctk.CTkCheckBox(
            parent,
            text="啟用遠距閃現",
            variable=self._blink_enabled_var,
            font=FONT_BODY,
            command=self._schedule_save_settings,
        ).grid(row=2, column=0, sticky="w", pady=(0, 4))

        blink_row = ctk.CTkFrame(parent, fg_color="transparent")
        blink_row.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        ctk.CTkLabel(blink_row, text="閃現鍵", font=FONT_BODY).pack(side="left", padx=(0, 6))
        ctk.CTkComboBox(
            blink_row,
            values=list(_BLINK_BUTTON_CHOICES),
            variable=self._blink_button_var,
            width=70,
            height=26,
            command=lambda _v: self._schedule_save_settings(),
        ).pack(side="left", padx=(0, 16))
        ctk.CTkLabel(blink_row, text="距離", font=FONT_BODY).pack(side="left", padx=(0, 6))
        blink_dist_row = ctk.CTkFrame(blink_row, fg_color="transparent")
        blink_dist_row.pack(side="left", padx=(0, 16))
        ctk.CTkSlider(
            blink_dist_row, from_=40, to=150, number_of_steps=110, width=100,
            variable=self._blink_dist_var,
        ).pack(side="left")
        self._blink_dist_lbl = ctk.CTkLabel(
            blink_dist_row,
            text=f"{int(self._blink_dist_var.get())} px",
            font=FONT_BODY, width=44,
        )
        self._blink_dist_lbl.pack(side="left", padx=(4, 0))
        self._blink_dist_var.trace_add(
            "write",
            lambda *_: (
                self._blink_dist_lbl.configure(
                    text=f"{int(self._blink_dist_var.get())} px"
                ),
                self._schedule_save_settings(),
            ),
        )
        ctk.CTkLabel(blink_row, text="冷卻", font=FONT_BODY).pack(side="left", padx=(0, 6))
        blink_cd_row = ctk.CTkFrame(blink_row, fg_color="transparent")
        blink_cd_row.pack(side="left")
        ctk.CTkSlider(
            blink_cd_row, from_=1.0, to=10.0, number_of_steps=18, width=100,
            variable=self._blink_cd_var,
        ).pack(side="left")
        self._blink_cd_lbl = ctk.CTkLabel(
            blink_cd_row,
            text=f"{self._blink_cd_var.get():.1f} 秒",
            font=FONT_BODY, width=52,
        )
        self._blink_cd_lbl.pack(side="left", padx=(4, 0))
        self._blink_cd_var.trace_add(
            "write",
            lambda *_: (
                self._blink_cd_lbl.configure(
                    text=f"{self._blink_cd_var.get():.1f} 秒"
                ),
                self._schedule_save_settings(),
            ),
        )

        r = 4
        ctk.CTkLabel(parent, text="牆壁距離", font=FONT_BODY).grid(
            row=r, column=0, sticky="w", pady=(8, 0),
        )
        margin_row = ctk.CTkFrame(parent, fg_color="transparent")
        margin_row.grid(row=r + 1, column=0, sticky="w", pady=(0, 2))
        ctk.CTkSlider(
            margin_row, from_=0, to=20, number_of_steps=20, width=200,
            variable=self._margin_var,
        ).pack(side="left")
        self._margin_lbl = ctk.CTkLabel(
            margin_row, text=f"{self._margin_var.get()} px", font=FONT_BODY, width=56,
        )
        self._margin_lbl.pack(side="left", padx=(6, 0))
        self._margin_var.trace_add(
            "write",
            lambda *_: (
                self._margin_lbl.configure(text=f"{self._margin_var.get()} px"),
                self._schedule_save_settings(),
            ),
        )
        ctk.CTkLabel(
            parent, text="與牆最小距離；0＝貼牆", font=FONT_SM, text_color=HINT_GRAY,
        ).grid(row=r + 2, column=0, sticky="w", pady=(0, 8))

        r = 7
        ctk.CTkLabel(parent, text="跟隨刷新率", font=FONT_BODY).grid(
            row=r, column=0, sticky="w", pady=(4, 0),
        )
        fps_row = ctk.CTkFrame(parent, fg_color="transparent")
        fps_row.grid(row=r + 1, column=0, sticky="w", pady=(0, 2))
        ctk.CTkSlider(
            fps_row, from_=1, to=20, number_of_steps=19, width=200,
            variable=self._follow_fps_var,
        ).pack(side="left")
        self._follow_fps_lbl = ctk.CTkLabel(
            fps_row, text=f"{self._follow_fps_var.get()} Hz", font=FONT_BODY, width=56,
        )
        self._follow_fps_lbl.pack(side="left", padx=(6, 0))
        self._follow_fps_var.trace_add(
            "write",
            lambda *_: (
                self._follow_fps_lbl.configure(
                    text=f"{int(self._follow_fps_var.get())} Hz"
                ),
                self._schedule_save_settings(),
            ),
        )
        ctk.CTkLabel(
            parent, text="越高越順、CPU 越高；跟隨中需重啟才套用",
            font=FONT_SM, text_color=HINT_GRAY,
        ).grid(row=r + 2, column=0, sticky="w", pady=(0, 8))

        r = 10

        def _coast_lbl_text(v: float) -> str:
            return "關閉" if v < 0.001 else f"{v:.2f} 秒"

        ctk.CTkLabel(parent, text="失明維持", font=FONT_BODY).grid(
            row=r, column=0, sticky="w", pady=(4, 0),
        )
        coast_row = ctk.CTkFrame(parent, fg_color="transparent")
        coast_row.grid(row=r + 1, column=0, sticky="w", pady=(0, 2))
        ctk.CTkSlider(
            coast_row, from_=0.0, to=1.0, number_of_steps=40, width=200,
            variable=self._coast_var,
        ).pack(side="left")
        self._coast_lbl = ctk.CTkLabel(
            coast_row, text=_coast_lbl_text(self._coast_var.get()),
            font=FONT_BODY, width=56,
        )
        self._coast_lbl.pack(side="left", padx=(6, 0))
        self._coast_var.trace_add(
            "write",
            lambda *_: (
                self._coast_lbl.configure(text=_coast_lbl_text(self._coast_var.get())),
                self._schedule_save_settings(),
            ),
        )

        r = 13
        ctk.CTkLabel(parent, text="偵測逾時", font=FONT_BODY).grid(
            row=r, column=0, sticky="w", pady=(8, 0),
        )
        lost_row = ctk.CTkFrame(parent, fg_color="transparent")
        lost_row.grid(row=r + 1, column=0, sticky="w", pady=(0, 2))
        ctk.CTkSlider(
            lost_row, from_=0, to=120, number_of_steps=120, width=200,
            variable=self._lost_timeout_var,
        ).pack(side="left")
        self._lost_timeout_lbl = ctk.CTkLabel(
            lost_row,
            text=(
                "關閉"
                if self._lost_timeout_var.get() == 0
                else f"{self._lost_timeout_var.get()} 秒"
            ),
            font=FONT_BODY, width=56,
        )
        self._lost_timeout_lbl.pack(side="left", padx=(6, 0))

        def _sync_lost_lbl(*_a: object) -> None:
            v = int(self._lost_timeout_var.get())
            self._lost_timeout_lbl.configure(
                text="關閉" if v == 0 else f"{v} 秒",
            )

        self._lost_timeout_var.trace_add(
            "write",
            lambda *_: (_sync_lost_lbl(), self._schedule_save_settings()),
        )
        ctk.CTkLabel(
            parent, text="連續無法偵測時自動停止；0＝關閉",
            font=FONT_SM, text_color=HINT_GRAY,
        ).grid(row=r + 2, column=0, sticky="w", pady=(0, 4))

        r = 16
        ctk.CTkFrame(parent, height=1, fg_color=("gray75", "gray30")).grid(
            row=r, column=0, sticky="ew", pady=(8, 6),
        )
        r = 17
        ctk.CTkLabel(parent, text="回報模式", font=FONT_H2, anchor="w").grid(
            row=r, column=0, sticky="w", pady=(0, 4),
        )
        r = 18
        ctk.CTkCheckBox(
            parent,
            text="啟用（定時儲存小地圖 + 路徑 overlay 至 reports/）",
            variable=self._report_enabled_var,
            font=FONT_BODY,
            command=self._schedule_save_settings,
        ).grid(row=r, column=0, sticky="w", pady=(0, 4))

        r = 19
        interval_row = ctk.CTkFrame(parent, fg_color="transparent")
        interval_row.grid(row=r, column=0, sticky="w", pady=(0, 4))
        ctk.CTkLabel(interval_row, text="定時間隔", font=FONT_BODY).pack(
            side="left", padx=(0, 8),
        )
        ctk.CTkSlider(
            interval_row, from_=2, to=30, number_of_steps=28, width=160,
            variable=self._report_interval_var,
        ).pack(side="left")
        self._report_interval_lbl = ctk.CTkLabel(
            interval_row,
            text=f"{self._report_interval_var.get():.0f} 秒",
            font=FONT_BODY, width=48,
        )
        self._report_interval_lbl.pack(side="left", padx=(6, 0))
        self._report_interval_var.trace_add(
            "write",
            lambda *_: (
                self._report_interval_lbl.configure(
                    text=f"{self._report_interval_var.get():.0f} 秒"
                ),
                self._schedule_save_settings(),
            ),
        )

        r = 20
        ctk.CTkCheckBox(
            parent,
            text="異常事件觸發（NO PATH、status 變化等）",
            variable=self._report_events_var,
            font=FONT_BODY,
            command=self._schedule_save_settings,
        ).grid(row=r, column=0, sticky="w", pady=(0, 4))

        r = 21
        out_row = ctk.CTkFrame(parent, fg_color="transparent")
        out_row.grid(row=r, column=0, sticky="ew", pady=(0, 4))
        ctk.CTkLabel(out_row, text="輸出目錄", font=FONT_BODY).pack(side="left", padx=(0, 8))
        ctk.CTkEntry(
            out_row, textvariable=self._report_output_var, width=220, height=28,
            font=FONT_MONO,
        ).pack(side="left")
        ctk.CTkLabel(
            parent, text="相對專案根目錄；已加入 .gitignore",
            font=FONT_SM, text_color=HINT_GRAY,
        ).grid(row=r + 1, column=0, sticky="w", pady=(0, 4))

        r = 23
        ctk.CTkCheckBox(
            parent, text="另存原始小地圖", variable=self._report_save_raw_var,
            font=FONT_BODY, command=self._schedule_save_settings,
        ).grid(row=r, column=0, sticky="w", pady=(0, 2))
        ctk.CTkCheckBox(
            parent, text="另存 wall mask", variable=self._report_save_mask_var,
            font=FONT_BODY, command=self._schedule_save_settings,
        ).grid(row=r + 1, column=0, sticky="w", pady=(0, 4))


    def _resolve_report_output_dir(self) -> Path:
        raw = self._report_output_var.get().strip() or "reports"
        p = Path(raw)
        if not p.is_absolute():
            p = Path(__file__).resolve().parent.parent / p
        return p


    def _setup_follow_reporter(self, fs: dict) -> None:
        from automation.follow_reporter import FollowReporter

        self._follow_reporter = None
        self._ctrl.reporter = None
        if not bool(fs.get("follow_report_enabled", False)):
            return

        reporter = FollowReporter(
            self._slot_index,
            self._resolve_report_output_dir(),
            interval_sec=float(fs.get("follow_report_interval_sec", 5.0)),
            events_enabled=bool(fs.get("follow_report_events_enabled", True)),
            max_frames=int(fs.get("follow_report_max_frames", 500)),
            save_raw=bool(fs.get("follow_report_save_raw", False)),
            save_wall_mask=bool(fs.get("follow_report_save_wall_mask", False)),
        )
        snapshot = dict(fs)
        session = reporter.start_session(snapshot)
        self._follow_reporter = reporter
        self._ctrl.reporter = reporter
        print(f"[FollowReporter] slot {self._slot_index + 1} → {session}")


    def _cancel_save_debounce(self) -> None:
        if self._save_debounce_after is not None:
            try:
                self.after_cancel(self._save_debounce_after)
            except (tk.TclError, ValueError):
                pass
            self._save_debounce_after = None


    def _schedule_save_settings(self) -> None:
        # 先更新記憶體中的 profile data，不立即落盤。
        self._apply_settings_to_profile(persist=False)
        self._cancel_save_debounce()
        self._save_debounce_after = self.after(
            self._SAVE_DEBOUNCE_MS, self._debounced_persist
        )


    def _debounced_persist(self) -> None:
        self._save_debounce_after = None
        # debounce 結束後才實際寫一次檔案，降低頻繁 JSON 重寫。
        self._profiles.save()


    def _collect_settings_dict(self) -> dict:
        settings: dict = {
            "controller":      self._ctrl_var.get(),
            "stop_distance":   round(self._stopdist_var.get(), 1),
            "stick_magnitude": round(self._mag_var.get(), 3),
            "invert_y":        bool(self._invert_var.get()),
            "wall_margin_px":  int(self._margin_var.get()),
            "debug_mode":      bool(self._debug_var.get()),
            "lost_timeout_sec": max(
                0, min(120, int(self._lost_timeout_var.get()))
            ),
            "coast_stick_sec": round(
                max(0.0, min(1.0, float(self._coast_var.get()))), 3
            ),
            "follow_update_fps": max(
                1, min(20, int(self._follow_fps_var.get()))
            ),
            "follow_pick_farthest_target": bool(self._pick_far_var.get()),
            "follow_pick_closest_self_center": bool(
                self._pick_self_center_var.get()
            ),
            "follow_blink_enabled": bool(self._blink_enabled_var.get()),
            "follow_blink_button": (
                self._blink_button_var.get()
                if self._blink_button_var.get() in _BLINK_BUTTON_CHOICES
                else "B"
            ),
            "follow_blink_min_distance_px": round(
                max(40.0, min(150.0, float(self._blink_dist_var.get()))), 1
            ),
            "follow_blink_cooldown_sec": round(
                max(1.0, min(10.0, float(self._blink_cd_var.get()))), 1
            ),
            "follow_report_enabled": bool(self._report_enabled_var.get()),
            "follow_report_interval_sec": round(
                max(2.0, min(30.0, float(self._report_interval_var.get()))), 1
            ),
            "follow_report_events_enabled": bool(self._report_events_var.get()),
            "follow_report_output_dir": (
                self._report_output_var.get().strip() or "reports"
            ),
            "follow_report_save_raw": bool(self._report_save_raw_var.get()),
            "follow_report_save_wall_mask": bool(self._report_save_mask_var.get()),
            "follow_report_max_frames": max(
                50, min(2000, int(self._report_max_frames_var.get()))
            ),
            "lookahead_px": int(
                self._profiles.get_follow_settings(self._slot_index).get(
                    "lookahead_px", 20
                )
            ),
            "follow_hotkey":   normalize_hotkey_spec(
                self._hotkey_var.get() or (
                    "f9" if self._slot_index == 0 else "f10"
                )
            ) or ("f9" if self._slot_index == 0 else "f10"),
        }
        if hasattr(self, "_cap_vars"):
            try:
                settings["capture_region"] = {
                    "top":    int(self._cap_vars["top"].get()),
                    "left":   int(self._cap_vars["left"].get()),
                    "width":  int(self._cap_vars["width"].get()),
                    "height": int(self._cap_vars["height"].get()),
                }
            except (ValueError, KeyError):
                pass
        if hasattr(self, "_hsv_vars"):
            try:
                for grp_key, lower_key, upper_key in [
                    ("self",   "self_hsv_lower",   "self_hsv_upper"),
                    ("target", "target_hsv_lower", "target_hsv_upper"),
                    ("wall",   "wall_hsv_lower",   "wall_hsv_upper"),
                ]:
                    v = self._hsv_vars[grp_key]
                    settings[lower_key] = [
                        int(v["h_l"].get()), int(v["s_l"].get()), int(v["v_l"].get())
                    ]
                    settings[upper_key] = [
                        int(v["h_u"].get()), int(v["s_u"].get()), int(v["v_u"].get())
                    ]
            except (ValueError, KeyError):
                pass
        return settings


    def _apply_settings_to_profile(self, persist: bool) -> None:
        if not hasattr(self, "_ctrl_var"):
            return
        settings = self._collect_settings_dict()
        self._profiles.set_follow_settings(
            settings, slot=self._slot_index, persist=persist
        )


    def _persist_settings(self) -> None:
        self._apply_settings_to_profile(persist=True)


    def _save_settings(self) -> None:
        self._cancel_save_debounce()
        self._persist_settings()


    def _refresh_start_btn(self) -> None:
        if not hasattr(self, "_start_btn"):
            return
        if self._ctrl is None:
            self._start_btn.configure(state="disabled", text="▶  開始跟隨")
        elif self._paused_by_dual_sync:
            self._start_btn.configure(state="disabled", text="⏸  同步中暫停")
        elif self._ctrl.is_running:
            self._start_btn.configure(state="normal", text="⏹  停止跟隨")
        else:
            self._start_btn.configure(state="normal", text="▶  開始跟隨")


    def _start_follow(self, *, play_sound: bool = False) -> None:
        """套用 UI 設定並啟動跟隨（不含 toggle 停止分支）。"""
        if self._ctrl is None:
            return
        ctrl_idx = int(self._ctrl_var.get())
        if self._controller_gate is not None:
            self._controller_gate.claim(
                ctrl_idx,
                "follow",
                f"follow_{self._slot_index}",
                on_evict=lambda: self.after(0, self.pause_for_controller_gate),
            )
        self._ctrl.controller = ctrl_idx
        self._ctrl.stop_distance = self._stopdist_var.get()
        self._ctrl.stick_magnitude = self._mag_var.get()
        self._ctrl.invert_y = bool(self._invert_var.get())
        self._ctrl.target_pick_farthest_when_pair = bool(self._pick_far_var.get())
        self._ctrl.self_pick_closest_to_center_when_pair = bool(
            self._pick_self_center_var.get()
        )
        self._ctrl.wall_margin_px = int(self._margin_var.get())

        fs = self._profiles.get_follow_settings(self._slot_index)
        self._ctrl.lookahead_px = int(fs.get("lookahead_px", 20))
        self._ctrl.blink_enabled = bool(fs.get("follow_blink_enabled", False))
        _bb = str(fs.get("follow_blink_button", "B"))
        self._ctrl.blink_button = _bb if _bb in _BLINK_BUTTON_CHOICES else "B"
        self._ctrl.blink_min_distance_px = float(
            fs.get("follow_blink_min_distance_px", 80.0)
        )
        self._ctrl.blink_cooldown_sec = float(
            fs.get("follow_blink_cooldown_sec", 3.0)
        )
        self._ctrl.resume_hysteresis_px = float(
            fs.get("follow_resume_hysteresis_px", 8.0)
        )
        self._ctrl.blink_distance_hysteresis_px = float(
            fs.get("follow_blink_distance_hysteresis_px", 10.0)
        )
        self._ctrl.stick_smoothing_alpha = float(
            fs.get("follow_stick_smoothing_alpha", 0.25)
        )
        self._ctrl.self_max_jump_px = float(
            fs.get("follow_self_max_jump_px", 70.0)
        )
        self._ctrl.self_jump_dist_delta_px = float(
            fs.get("follow_self_jump_dist_delta_px", 35.0)
        )
        self._ctrl.self_tracker_max_jump_px = float(
            fs.get("follow_self_tracker_max_jump_px", 50.0)
        )
        self._ctrl.self_tracker_jump_confirm = int(
            fs.get("follow_self_tracker_jump_confirm", 6)
        )
        self._ctrl.capture_region = fs.get("capture_region")

        def _arr(k: str):
            v = fs.get(k)
            return np.array(v, dtype=np.uint8) if v is not None else None

        self._ctrl.self_hsv_lower = _arr("self_hsv_lower")
        self._ctrl.self_hsv_upper = _arr("self_hsv_upper")
        self._ctrl.target_hsv_lower = _arr("target_hsv_lower")
        self._ctrl.target_hsv_upper = _arr("target_hsv_upper")
        self._ctrl.wall_hsv_lower = _arr("wall_hsv_lower")
        self._ctrl.wall_hsv_upper = _arr("wall_hsv_upper")

        try:
            lt = float(self._lost_timeout_var.get())
            self._ctrl.lost_timeout_sec = lt if lt > 0 else 0.0
        except (ValueError, TypeError, tk.TclError):
            self._ctrl.lost_timeout_sec = 30.0

        try:
            cs = float(self._coast_var.get())
            self._ctrl.coast_stick_sec = max(0.0, min(2.0, cs))
        except (ValueError, TypeError, tk.TclError):
            self._ctrl.coast_stick_sec = float(fs.get("coast_stick_sec", 1.0))

        try:
            uf = float(self._follow_fps_var.get())
            self._ctrl.update_fps = max(1.0, min(20.0, uf))
        except (ValueError, TypeError, tk.TclError):
            self._ctrl.update_fps = max(
                1.0,
                min(20.0, float(fs.get("follow_update_fps", 8.0))),
            )

        self._ctrl.include_preview_frame = bool(
            self._debug_var.get() or self._is_tab_visible()
        )
        self._apply_settings_to_profile(persist=False)
        fs = self._profiles.get_follow_settings(self._slot_index)
        self._setup_follow_reporter(fs)
        self._ctrl.start()
        self._refresh_start_btn()
        if self._debug_var.get():
            self._open_debug_win()
        if play_sound:
            play_follow_on()


    def _release_controller_gate(self) -> None:
        if self._controller_gate is None:
            return
        try:
            ctrl = int(self._ctrl_var.get()) if hasattr(self, "_ctrl_var") else 0
        except Exception:
            ctrl = 0
        self._controller_gate.release(ctrl, "follow", f"follow_{self._slot_index}")


    def _toggle_follow(self) -> None:
        if self._ctrl is None:
            return
        if self._ctrl.is_running:
            self._paused_by_dual_sync = False
            self._ctrl.stop()
            self._release_controller_gate()
            self._close_debug_win_only()
            self._refresh_start_btn()
        else:
            if self._is_dual_sync_active():
                messagebox.showinfo(
                    "無法開始跟隨",
                    "實體手把雙槽同步進行中，請先關閉同步後再開始跟隨。",
                    parent=self.winfo_toplevel(),
                )
                return
            self._start_follow(play_sound=True)


    def _on_debug_toggled(self) -> None:
        if self._debug_var.get():
            if self._ctrl and self._ctrl.is_running:
                self._open_debug_win()
        else:
            self._close_debug_win_only()


    def _schedule_follow_update(self, state: FollowState) -> None:
        """背景執行緒呼叫：只保留最新狀態，避免 after(0) 堆積。"""
        self._pending_follow_state = state
        if self._follow_update_scheduled:
            return
        self._follow_update_scheduled = True
        self.after(0, self._drain_follow_update)


    def _drain_follow_update(self) -> None:
        self._follow_update_scheduled = False
        state = self._pending_follow_state
        self._pending_follow_state = None
        if state is not None:
            self._on_follow_update(state)


    def _on_follow_update(self, state: FollowState) -> None:
        if self._ctrl is not None:
            self._ctrl.include_preview_frame = bool(
                self._debug_var.get() or self._is_tab_visible()
            )

        self._last_follow_status = state.status
        status_txt = STATUS_TEXT.get(state.status, state.status)
        color_pair = STATUS_COLOR.get(state.status, ("#505050", "#909090"))
        color = color_pair[1] if ctk.get_appearance_mode() == "Dark" else color_pair[0]

        if state.status in ("following", "at_target", "coasting"):
            st_tc = "#55FF55"
        elif state.status == "stopped":
            st_tc = "#FF5555"
        elif state.status == "lost_timeout":
            st_tc = "#FFCC66"
        else:
            st_tc = "#E8E8E8"
        self._status_lbl.configure(
            text=f"  {status_txt}  ", fg_color=color, text_color=st_tc,
        )
        self._fps_lbl.configure(text=f"FPS: {state.fps}")

        path_n = max(0, len(state.path) - 1)
        _margin_warn = ""
        if path_n == 1:
            _margin_warn = " ⚠直線"
        elif hasattr(state, "path_margin") and state.path_margin == 0 and path_n > 1:
            _margin_warn = " (無margin)"
        self._path_lbl.configure(text=f"路徑: {path_n} 步{_margin_warn}")
        self._dist_lbl.configure(text=f"距離: {state.distance:.0f} px")

        sp = state.self_pos
        tp = state.target_pos
        self._self_lbl.configure(
            text=f"自身：({sp[0]}, {sp[1]})" if sp else "自身：—"
        )
        self._target_lbl.configure(
            text=f"目標：({tp[0]}, {tp[1]})" if tp else "目標：—"
        )

        dbg_open = self._follow_debug_win is not None
        if dbg_open and self._follow_debug_canvas is not None:
            try:
                self._dbg_status_lbl.configure(
                    text=f"  {status_txt}  ", fg_color=color, text_color=st_tc,
                )
                self._dbg_fps_lbl.configure(text=f"FPS: {state.fps}")
                self._dbg_dist_lbl.configure(text=f"距離: {state.distance:.0f} px")
                self._dbg_path_lbl.configure(text=f"路徑: {path_n} 步{_margin_warn}")
                self._dbg_self_lbl.configure(
                    text=f"自身：({sp[0]}, {sp[1]})" if sp else "自身：—"
                )
                self._dbg_target_lbl.configure(
                    text=f"目標：({tp[0]}, {tp[1]})" if tp else "目標：—"
                )
            except tk.TclError:
                self._follow_debug_win = None
                self._follow_debug_canvas = None

        if state.frame_bgr is None:
            return

        self._preview_frame_counter += 1
        tab_ok = self._is_tab_visible()
        if not follow_preview_needs_decoded_bgr(
            dbg_open and self._follow_debug_canvas is not None,
            tab_ok,
            self._preview_frame_counter,
            self._PREVIEW_FRAME_STRIDE,
        ):
            return

        try:
            from PIL import Image, ImageTk
            import cv2 as _cv2

            rgb = _cv2.cvtColor(state.frame_bgr, _cv2.COLOR_BGR2RGB)
            orig_img = Image.fromarray(rgb)

            if tab_ok:
                scale = min(
                    self._FOLLOW_CANVAS_W / orig_img.width,
                    self._FOLLOW_CANVAS_H / orig_img.height,
                )
                new_w = int(orig_img.width * scale)
                new_h = int(orig_img.height * scale)
                thumb = orig_img.resize((new_w, new_h), Image.BILINEAR)
                photo = ImageTk.PhotoImage(image=thumb)
                self._canvas.itemconfigure(self._canvas_hint, state="hidden")
                x_off = (self._FOLLOW_CANVAS_W - new_w) // 2
                y_off = (self._FOLLOW_CANVAS_H - new_h) // 2
                self._canvas.delete("frame")
                self._canvas.create_image(
                    x_off, y_off, anchor="nw", image=photo, tags="frame",
                )
                self._follow_photo = photo

            if self._follow_debug_win is not None and self._follow_debug_canvas is not None:
                try:
                    dbg_photo = ImageTk.PhotoImage(image=orig_img)
                    self._follow_debug_canvas.delete("all")
                    self._follow_debug_canvas.create_image(
                        0, 0, anchor="nw", image=dbg_photo,
                    )
                    self._follow_debug_photo = dbg_photo
                except tk.TclError:
                    self._follow_debug_win = None
                    self._follow_debug_canvas = None
        except Exception:
            pass


    def _on_follow_finished(self) -> None:
        self._release_controller_gate()
        self._refresh_start_btn()
        if self._paused_by_dual_sync:
            return
        play_follow_off()
        if self._last_follow_status == "lost_timeout":
            self._status_lbl.configure(
                text="  偵測逾時已停止  ",
                fg_color=STATUS_COLOR["lost_timeout"][1]
                if ctk.get_appearance_mode() == "Dark"
                else STATUS_COLOR["lost_timeout"][0],
                text_color="#FFCC66",
            )
        else:
            self._status_lbl.configure(
                text="  已停止  ",
                fg_color=STATUS_COLOR["stopped"][1],
                text_color="#FF5555",
            )
        self._close_debug_win()


    def _on_follow_error(self, message: str) -> None:
        self._status_lbl.configure(
            text="  錯誤  ",
            fg_color=STATUS_COLOR["error"][1],
            text_color="#FFAAAA",
        )
        self._fps_lbl.configure(text=f"Err: {message[:30]}")
        if self._follow_debug_win is not None:
            try:
                self._dbg_status_lbl.configure(
                    text="  錯誤  ",
                    fg_color=STATUS_COLOR["error"][1],
                    text_color="#FFAAAA",
                )
                self._dbg_fps_lbl.configure(text=f"Err: {message[:30]}")
            except tk.TclError:
                pass


