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
from datetime import datetime
from tkinter import filedialog, messagebox
from typing import Callable, Optional

import cv2
import customtkinter as ctk
import keyboard
import numpy as np

from automation.follow_controller import FollowController, FollowState, STATUS_TEXT, STATUS_COLOR
from core.constants import PHYSICAL_BUTTON_DISPLAY, PHYSICAL_DISPLAY_TO_CODE
from core.gamepad_manager import GamepadManager
from core.hotkey_spec import (
    PAD_COMBO_NONE_LABEL,
    format_hotkey_display,
    hotkeys_equivalent,
    is_pad_hotkey,
    normalize_hotkey_spec,
    parse_pad_code,
)
from core.hotkey_manager import HotkeyManager
from core.physical_gamepad import XINPUT_AVAILABLE
from core.profile_manager import ProfileManager, CONTROLLER_COUNT, FOLLOW_SLOT_COUNT
from ui.capture_region_picker import grab_virtual_desktop_bgr, open_capture_region_picker
from ui.follow_preview import follow_preview_needs_decoded_bgr
from ui.follow_ui_constants import (
    FOLLOW_CANVAS_W,
    FOLLOW_CANVAS_H,
    FOLLOW_DEBUG_W,
    FOLLOW_DEBUG_H,
    PREVIEW_FRAME_STRIDE,
)
from vision.hsv_from_roi import grab_region_bgr, hsv_bounds_from_bgr_roi
from vision.shared_minimap_grab import SharedMinimapGrabber

# 最小化後等待使用者切回遊戲再擷取全桌面（毫秒）
_SCREEN_PICK_DELAY_MS = 600

# 框選 HSV 套用目標：顯示字串 → _hsv_vars 鍵
_HSV_ROI_GROUP_CHOICES: dict[str, str] = {
    "自身（綠）": "self",
    "目標（洋紅）": "target",
    "牆壁（黃）": "wall",
}

# 字體常數（與 app_window.py 保持一致）
FONT_H1 = ("Microsoft JhengHei", 24, "bold")
FONT_H2 = ("Microsoft JhengHei", 18, "bold")
FONT_BODY = ("Microsoft JhengHei", 14)
FONT_SM = ("Microsoft JhengHei", 12)
FONT_MONO = ("Consolas", 13)
FONT_TITLE = FONT_H2
HINT_GRAY = "#A0A0A0"


class FollowSlotPanel(ctk.CTkFrame):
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
        is_tab_visible: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent, fg_color="transparent")

        self._slot_index   = slot_index
        self._profiles     = profile_manager
        self._get_manager  = get_manager
        self._hotkey_manager = hotkey_manager
        self._shared_grabber: SharedMinimapGrabber | None = shared_grabber
        self._is_tab_visible = (
            is_tab_visible if is_tab_visible is not None else (lambda: True)
        )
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

        # 熱鍵捕獲狀態
        self._follow_hk_hook: Callable | None = None
        self._follow_hk_hook_fired: list[bool] = [False]
        self._follow_pad_combo_suppress: bool = False

        self._build_ui()

    # ── 公開 API ─────────────────────────────────────────────────────────

    @property
    def slot_index(self) -> int:
        return self._slot_index

    def set_shared_grabber(self, grabber: SharedMinimapGrabber | None) -> None:
        self._shared_grabber = grabber
        if self._ctrl is not None:
            self._ctrl.shared_minimap_grabber = grabber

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
        self._pick_far_var.set(bool(fs.get("follow_pick_farthest_target", True)))
        self._pick_self_center_var.set(
            bool(fs.get("follow_pick_closest_self_center", True))
        )

        self._margin_var.set(int(fs.get("wall_margin_px", 5)))
        self._margin_lbl.configure(text=f"{self._margin_var.get()} px")

        _fps = max(1, min(20, int(round(float(fs.get("follow_update_fps", 5.0))))))
        self._follow_fps_var.set(_fps)
        self._follow_fps_lbl.configure(text=f"{_fps} Hz")

        _coast = max(0.0, min(1.0, float(fs.get("coast_stick_sec", 0.35))))
        self._coast_var.set(_coast)
        self._coast_lbl.configure(
            text="關閉" if _coast < 0.001 else f"{_coast:.2f} 秒",
        )

        _lt = max(0, min(120, int(round(float(fs.get("lost_timeout_sec", 30))))))
        self._lost_timeout_var.set(_lt)
        self._lost_timeout_lbl.configure(
            text="關閉" if _lt == 0 else f"{_lt} 秒",
        )

        self._debug_var.set(bool(fs.get("debug_mode", False)))

        _def_hk = "f9" if self._slot_index == 0 else "f10"
        hk_saved = normalize_hotkey_spec(str(fs.get("follow_hotkey", _def_hk))) or _def_hk
        self._hotkey_var.set(hk_saved)
        fd = format_hotkey_display(hk_saved)
        self._hk_btn.configure(
            text=f"[{fd}]",
            fg_color=("gray75", "gray25"),
            hover_color=("gray65", "gray32"),
        )
        self._hk_badge.configure(text=f"[{fd}]")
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
        if self._shared_grabber is not None:
            self._ctrl.shared_minimap_grabber = self._shared_grabber
        self._ctrl.on_update   = lambda s: self.after(0, lambda st=s: self._on_follow_update(st))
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
        if self._ctrl:
            self._ctrl.close()
            self._ctrl = None
        self._close_debug_win_only()
        self._refresh_start_btn()

        # 解除此槽的跟隨熱鍵（由 HotkeyManager.unregister_all() 統一清除，此處可略）

    # ── UI 建構 ───────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        try:
            from PIL import Image, ImageTk  # noqa: F401
        except ImportError:
            ctk.CTkLabel(
                self, text="需安裝 Pillow 才能使用此功能\npip install pillow",
                font=FONT_BODY,
            ).pack(expand=True)
            return

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        scroll.grid(row=0, column=0, sticky="nsew")
        scroll.grid_columnconfigure(0, weight=1)
        scroll.grid_rowconfigure(0, weight=1)

        main_tabs = ctk.CTkTabview(scroll, corner_radius=8)
        main_tabs.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        main_tabs.add("跟隨")
        main_tabs.add("截圖與顏色")
        tab_follow = main_tabs.tab("跟隨")
        tab_vision = main_tabs.tab("截圖與顏色")
        tab_follow.grid_columnconfigure(0, weight=0)
        tab_follow.grid_columnconfigure(1, weight=1)
        tab_vision.grid_columnconfigure(0, weight=1)

        # ── 讀取設定 ──────────────────────────────────────────────────
        _fs = self._profiles.get_follow_settings(self._slot_index)

        # ── 小地圖預覽卡片（左欄）──────────────────────────────────────
        map_card = ctk.CTkFrame(tab_follow, corner_radius=10)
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
        right_col = ctk.CTkFrame(tab_follow, fg_color="transparent")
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
            text="需先啟動模擬  ·  小地圖可見且兩標記可偵測",
            font=FONT_SM,
            text_color=HINT_GRAY,
        ).pack(side="left", padx=(10, 0))

        _def_hk = "f9" if self._slot_index == 0 else "f10"
        _hk_raw = _fs.get("follow_hotkey", _def_hk)
        _hk_saved = normalize_hotkey_spec(str(_hk_raw)) or _def_hk

        self._hk_badge = ctk.CTkLabel(
            btn_card,
            text=f"[{format_hotkey_display(_hk_saved)}]",
            font=FONT_MONO,
            fg_color=("gray75", "gray25"),
            corner_radius=4,
        )
        self._hk_badge.pack(side="right", padx=(0, 12))
        ctk.CTkLabel(
            btn_card,
            text="熱鍵",
            font=FONT_SM,
            text_color=HINT_GRAY,
        ).pack(side="right", padx=(0, 4))

        # ── 設定卡片（全寬）──────────────────────────────────────────
        cfg_card = ctk.CTkFrame(tab_follow, corner_radius=10)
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

        self._pick_far_var = ctk.BooleanVar(
            value=bool(_fs.get("follow_pick_farthest_target", True))
        )
        ctk.CTkCheckBox(
            cfg_card,
            text="雙明顯目標時跟隨較遠者（小地圖上離自身較遠；依目標色 HSV 多塊）",
            variable=self._pick_far_var,
            font=FONT_BODY,
            command=self._schedule_save_settings,
        ).grid(row=3, column=0, columnspan=4, sticky="w", padx=(14, 14), pady=(2, 4))

        self._pick_self_center_var = ctk.BooleanVar(
            value=bool(_fs.get("follow_pick_closest_self_center", True))
        )
        ctk.CTkCheckBox(
            cfg_card,
            text="雙明顯自身標記時選接近畫面中心者（依自身色 HSV 多塊；小地圖中心）",
            variable=self._pick_self_center_var,
            font=FONT_BODY,
            command=self._schedule_save_settings,
        ).grid(row=4, column=0, columnspan=4, sticky="w", padx=(14, 14), pady=(2, 4))

        # 牆壁距離
        ctk.CTkLabel(cfg_card, text="牆壁距離", font=FONT_BODY).grid(
            row=5, column=0, sticky="w", padx=(14, 6), pady=8,
        )
        self._margin_var = ctk.IntVar(value=_fs["wall_margin_px"])
        margin_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        margin_row.grid(row=5, column=1, sticky="w", padx=(0, 20), pady=8)
        ctk.CTkSlider(
            margin_row, from_=0, to=20, number_of_steps=20, width=130,
            variable=self._margin_var,
        ).pack(side="left")
        self._margin_lbl = ctk.CTkLabel(
            margin_row, text=f"{_fs['wall_margin_px']} px", font=FONT_BODY, width=36,
        )
        self._margin_lbl.pack(side="left", padx=(4, 0))
        self._margin_var.trace_add(
            "write",
            lambda *_: (
                self._margin_lbl.configure(text=f"{self._margin_var.get()} px"),
                self._schedule_save_settings(),
            ),
        )
        ctk.CTkLabel(
            cfg_card,
            text="與牆最小距離（px），0＝貼牆",
            font=FONT_SM, text_color=HINT_GRAY,
            wraplength=280,
        ).grid(row=5, column=2, columnspan=2, sticky="w", padx=(0, 14), pady=(8, 8))

        # 跟隨主迴圈刷新率（對應 FollowController.update_fps）
        _fps_default = int(round(float(_fs.get("follow_update_fps", 5.0))))
        _fps_default = max(1, min(20, _fps_default))
        ctk.CTkLabel(cfg_card, text="跟隨刷新率", font=FONT_BODY).grid(
            row=6, column=0, sticky="w", padx=(14, 6), pady=8,
        )
        self._follow_fps_var = ctk.IntVar(value=_fps_default)
        fps_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        fps_row.grid(row=6, column=1, sticky="w", padx=(0, 20), pady=8)
        ctk.CTkSlider(
            fps_row, from_=1, to=20, number_of_steps=19, width=130,
            variable=self._follow_fps_var,
        ).pack(side="left")
        self._follow_fps_lbl = ctk.CTkLabel(
            fps_row,
            text=f"{_fps_default} Hz",
            font=FONT_BODY,
            width=44,
        )
        self._follow_fps_lbl.pack(side="left", padx=(4, 0))

        def _sync_follow_fps_lbl(*_a: object) -> None:
            self._follow_fps_lbl.configure(
                text=f"{int(self._follow_fps_var.get())} Hz",
            )

        self._follow_fps_var.trace_add(
            "write",
            lambda *_: (_sync_follow_fps_lbl(), self._schedule_save_settings()),
        )

        ctk.CTkLabel(
            cfg_card,
            text=(
                "主迴圈每秒更新次數；越高越順、CPU 越高。"
                "已跟隨時請停止後再開始才套用。"
            ),
            font=FONT_SM, text_color=HINT_GRAY,
            wraplength=280,
        ).grid(row=6, column=2, columnspan=2, sticky="w", padx=(0, 14), pady=8)

        # 短暫失明時維持搖桿方向
        _coast_default = float(_fs.get("coast_stick_sec", 0.35))
        _coast_default = max(0.0, min(1.0, _coast_default))
        ctk.CTkLabel(cfg_card, text="失明維持", font=FONT_BODY).grid(
            row=7, column=0, sticky="w", padx=(14, 6), pady=8,
        )
        self._coast_var = tk.DoubleVar(value=_coast_default)
        coast_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        coast_row.grid(row=7, column=1, sticky="w", padx=(0, 20), pady=8)
        ctk.CTkSlider(
            coast_row, from_=0.0, to=1.0, number_of_steps=40, width=130,
            variable=self._coast_var,
        ).pack(side="left")

        def _coast_lbl_text(v: float) -> str:
            return "關閉" if v < 0.001 else f"{v:.2f} 秒"

        self._coast_lbl = ctk.CTkLabel(
            coast_row,
            text=_coast_lbl_text(_coast_default),
            font=FONT_BODY,
            width=52,
        )
        self._coast_lbl.pack(side="left", padx=(4, 0))

        def _sync_coast_lbl(*_a: object) -> None:
            self._coast_lbl.configure(text=_coast_lbl_text(self._coast_var.get()))

        self._coast_var.trace_add(
            "write",
            lambda *_: (_sync_coast_lbl(), self._schedule_save_settings()),
        )

        ctk.CTkLabel(
            cfg_card,
            text=(
                "偵測閃斷時維持上一左搖桿方向；維持期內不計偵測逾時。"
                "已跟隨時請停止後再開始才套用。"
            ),
            font=FONT_SM, text_color=HINT_GRAY,
            wraplength=280,
        ).grid(row=7, column=2, columnspan=2, sticky="w", padx=(0, 14), pady=8)

        # 偵測逾時（連續找不到自身或目標則自動停止跟隨）
        _lt_default = int(round(float(_fs.get("lost_timeout_sec", 30))))
        _lt_default = max(0, min(120, _lt_default))
        ctk.CTkLabel(cfg_card, text="偵測逾時", font=FONT_BODY).grid(
            row=8, column=0, sticky="w", padx=(14, 6), pady=8,
        )
        self._lost_timeout_var = ctk.IntVar(value=_lt_default)
        lost_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        lost_row.grid(row=8, column=1, sticky="w", padx=(0, 20), pady=8)
        ctk.CTkSlider(
            lost_row, from_=0, to=120, number_of_steps=120, width=130,
            variable=self._lost_timeout_var,
        ).pack(side="left")
        self._lost_timeout_lbl = ctk.CTkLabel(
            lost_row,
            text=("關閉" if _lt_default == 0 else f"{_lt_default} 秒"),
            font=FONT_BODY,
            width=52,
        )
        self._lost_timeout_lbl.pack(side="left", padx=(4, 0))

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
            cfg_card,
            text="連續無法偵測自身或目標達此時間後自動停止；0＝關閉",
            font=FONT_SM, text_color=HINT_GRAY,
            wraplength=280,
        ).grid(row=8, column=2, columnspan=2, sticky="w", padx=(0, 14), pady=8)

        # 偵錯模式
        ctk.CTkFrame(cfg_card, height=1, fg_color=("gray75", "gray30")).grid(
            row=9, column=0, columnspan=4, sticky="ew", padx=14, pady=(2, 2),
        )
        ctk.CTkLabel(cfg_card, text="偵錯模式", font=FONT_BODY).grid(
            row=10, column=0, sticky="w", padx=(14, 6), pady=(8, 10),
        )
        self._debug_var = ctk.BooleanVar(value=_fs["debug_mode"])
        ctk.CTkCheckBox(
            cfg_card, text="開啟偵錯視窗（顯示即時路徑預覽）",
            variable=self._debug_var,
            font=FONT_BODY,
            command=lambda: (
                self._on_debug_toggled(),
                self._schedule_save_settings(),
            ),
        ).grid(row=10, column=1, columnspan=3, sticky="w", padx=(0, 14), pady=(8, 10))

        # 跟隨熱鍵
        ctk.CTkFrame(cfg_card, height=1, fg_color=("gray75", "gray30")).grid(
            row=11, column=0, columnspan=4, sticky="ew", padx=14, pady=(2, 2),
        )
        ctk.CTkLabel(cfg_card, text="跟隨熱鍵（可自訂）", font=FONT_BODY).grid(
            row=12, column=0, sticky="nw", padx=(14, 6), pady=(8, 8),
        )
        _def_hk = "f9" if self._slot_index == 0 else "f10"
        _hk_raw = _fs.get("follow_hotkey", _def_hk)
        _hk_saved = normalize_hotkey_spec(str(_hk_raw)) or _def_hk
        self._hotkey_var = ctk.StringVar(value=_hk_saved)

        hk_btn_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        hk_btn_row.grid(row=12, column=1, columnspan=3, sticky="w", pady=(8, 8))
        self._hk_btn = ctk.CTkButton(
            hk_btn_row,
            text=f"[{format_hotkey_display(_hk_saved)}]",
            width=90, height=28,
            font=FONT_MONO,
            fg_color=("gray75", "gray25"),
            text_color=("gray20", "gray85"),
            hover_color=("gray65", "gray32"),
            command=self._start_hotkey_capture,
        )
        self._hk_btn.pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            hk_btn_row,
            text="還原預設",
            width=88,
            height=28,
            font=FONT_BODY,
            fg_color="transparent",
            border_width=1,
            border_color=("gray60", "gray45"),
            text_color=("gray30", "gray75"),
            hover_color=("gray85", "gray25"),
            command=lambda k=_def_hk: self._finalize_hotkey(k),
        ).pack(side="left", padx=(0, 0))

        pad_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        pad_row.grid(row=13, column=0, columnspan=4, sticky="w", padx=(14, 14), pady=(2, 8))
        ctk.CTkLabel(
            pad_row,
            text="手把（XInput，與鍵盤擇一）：",
            font=FONT_SM,
            text_color=HINT_GRAY,
        ).pack(side="left", padx=(0, 8))
        _fpad_vals = [PAD_COMBO_NONE_LABEL] + list(PHYSICAL_BUTTON_DISPLAY.values())
        self._follow_pad_combo = ctk.CTkComboBox(
            pad_row,
            values=_fpad_vals,
            width=300,
            height=28,
            font=FONT_BODY,
            state="readonly" if XINPUT_AVAILABLE else "disabled",
            command=self._on_follow_pad_combo_change,
        )
        self._follow_pad_combo.pack(side="left", padx=(0, 0))
        self._sync_follow_pad_combo()

        ctk.CTkLabel(
            cfg_card,
            text=(
                "點「目前按鍵」後按鍵盤，或選手把按鍵；模擬啟動時立即生效。"
                "手把熱鍵與映射分開，同鍵可能雙觸發。"
            ),
            font=FONT_SM,
            text_color=HINT_GRAY,
            wraplength=720,
            justify="left",
            anchor="w",
        ).grid(row=14, column=0, columnspan=4, sticky="w", padx=(14, 14), pady=(0, 8))

        _vi_row = 0

        # ── 截圖區域卡片 ───────────────────────────────────────────────
        cap_card = ctk.CTkFrame(tab_vision, corner_radius=10)
        cap_card.grid(row=_vi_row, column=0, sticky="ew", padx=8, pady=4)
        _vi_row += 1
        cap_card.grid_columnconfigure((1, 3, 5, 7), weight=0)

        ctk.CTkLabel(cap_card, text="小地圖截圖區域", font=FONT_H2, anchor="w").grid(
            row=0, column=0, columnspan=8, sticky="w", padx=14, pady=(8, 4),
        )
        ctk.CTkLabel(
            cap_card,
            text="調整後需重新啟動跟隨才會生效",
            font=FONT_SM, text_color=HINT_GRAY,
        ).grid(row=1, column=0, columnspan=8, sticky="w", padx=14, pady=(0, 4))

        _cr = _fs.get("capture_region", {"top": 10, "left": 1562, "width": 344, "height": 251})
        _cap_fields = [
            ("Left",   "left",   _cr.get("left",   1562)),
            ("Top",    "top",    _cr.get("top",    10)),
            ("Width",  "width",  _cr.get("width",  344)),
            ("Height", "height", _cr.get("height", 251)),
        ]
        self._cap_vars: dict[str, ctk.StringVar] = {}
        for col_idx, (label, key, default) in enumerate(_cap_fields):
            ctk.CTkLabel(cap_card, text=label, font=FONT_BODY).grid(
                row=2, column=col_idx * 2,
                padx=(14 if col_idx == 0 else 8, 4), pady=(4, 8), sticky="w"
            )
            var = ctk.StringVar(value=str(default))
            self._cap_vars[key] = var
            ctk.CTkEntry(cap_card, textvariable=var, width=70, height=28, font=FONT_MONO).grid(
                row=2, column=col_idx * 2 + 1, padx=(0, 4), pady=(4, 8), sticky="w"
            )

        cap_btn_row = ctk.CTkFrame(cap_card, fg_color="transparent")
        cap_btn_row.grid(row=3, column=0, columnspan=8, sticky="w", padx=10, pady=(0, 8))
        ctk.CTkButton(
            cap_btn_row, text="儲存", width=70, height=28,
            command=self._save_capture_region,
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            cap_btn_row, text="從螢幕框選…", width=120, height=28,
            fg_color="transparent", border_width=1,
            border_color=("gray60", "gray45"),
            text_color=("gray30", "gray75"),
            hover_color=("gray85", "gray25"),
            command=self._open_capture_region_from_screen,
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            cap_btn_row, text="預覽截圖", width=90, height=28,
            fg_color="transparent", border_width=1,
            border_color=("gray60", "gray45"),
            text_color=("gray30", "gray75"),
            hover_color=("gray85", "gray25"),
            command=self._preview_capture_region,
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            cap_btn_row, text="匯出 PNG…", width=100, height=28,
            fg_color="transparent", border_width=1,
            border_color=("gray60", "gray45"),
            text_color=("gray30", "gray75"),
            hover_color=("gray85", "gray25"),
            command=self._export_minimap_png,
        ).pack(side="left", padx=4)

        # ── HSV 顏色設定卡片 ───────────────────────────────────────────
        hsv_card = ctk.CTkFrame(tab_vision, corner_radius=10)
        hsv_card.grid(row=_vi_row, column=0, sticky="ew", padx=8, pady=4)
        _vi_row += 1
        hsv_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(hsv_card, text="HSV 顏色閾值", font=FONT_H2, anchor="w").grid(
            row=0, column=0, sticky="w", padx=14, pady=(8, 2),
        )
        ctk.CTkLabel(
            hsv_card,
            text="H ∈ [0,179]　S/V ∈ [0,255]　調整後需重新啟動跟隨才會生效",
            font=FONT_SM, text_color=HINT_GRAY,
        ).grid(row=1, column=0, sticky="w", padx=14, pady=(0, 2))
        ctk.CTkLabel(
            hsv_card,
            text=(
                "可「匯出 PNG」交給 AI 建議範圍，或使用下方「從截圖框選顏色」自動填入；"
                "完成後請按「儲存 HSV」寫入設定檔。"
            ),
            font=FONT_SM,
            text_color=HINT_GRAY,
            wraplength=720,
            justify="left",
            anchor="w",
        ).grid(row=2, column=0, sticky="w", padx=14, pady=(0, 6))

        hsv_tool = ctk.CTkFrame(hsv_card, fg_color="transparent")
        hsv_tool.grid(row=3, column=0, sticky="w", padx=14, pady=(0, 8))
        ctk.CTkLabel(hsv_tool, text="框選套用至：", font=FONT_BODY).pack(side="left", padx=(0, 8))
        self._hsv_apply_combo = ctk.CTkComboBox(
            hsv_tool,
            values=list(_HSV_ROI_GROUP_CHOICES.keys()),
            width=140,
            height=28,
            font=FONT_BODY,
            state="readonly",
        )
        self._hsv_apply_combo.set("自身（綠）")
        self._hsv_apply_combo.pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            hsv_tool,
            text="從截圖框選顏色…",
            width=150,
            height=28,
            font=FONT_BODY,
            command=self._open_hsv_roi_picker,
        ).pack(side="left", padx=(0, 0))

        self._hsv_vars: dict[str, dict[str, ctk.StringVar]] = {}
        _hsv_groups = [
            ("自身", "自身（綠）", "self", "self_hsv_lower", "self_hsv_upper"),
            ("目標", "目標（洋紅）", "target", "target_hsv_lower", "target_hsv_upper"),
            ("牆壁", "牆壁（黃）", "wall", "wall_hsv_lower", "wall_hsv_upper"),
        ]
        _field_labels = ["H", "S", "V"]

        hsv_subtabs = ctk.CTkTabview(hsv_card, corner_radius=8)
        hsv_subtabs.grid(row=4, column=0, sticky="ew", padx=8, pady=(0, 4))
        hsv_subtabs.grid_columnconfigure(0, weight=1)

        for tab_name, grp_label, grp_key, lower_key, upper_key in _hsv_groups:
            hsv_subtabs.add(tab_name)
            sub_tab = hsv_subtabs.tab(tab_name)
            sub_tab.grid_columnconfigure(0, weight=1)

            lower_vals = _fs.get(lower_key, [0, 0, 0])
            upper_vals = _fs.get(upper_key, [179, 255, 255])

            grp_frame = ctk.CTkFrame(
                sub_tab, corner_radius=8, fg_color=("gray92", "gray15"),
            )
            grp_frame.grid(row=0, column=0, sticky="ew", padx=2, pady=4)

            ctk.CTkLabel(grp_frame, text=grp_label, font=FONT_BODY).grid(
                row=0, column=0, sticky="w", padx=(12, 20), pady=(6, 2),
            )
            ctk.CTkLabel(grp_frame, text="Min:", font=FONT_BODY, text_color=HINT_GRAY).grid(
                row=0, column=1, sticky="w", padx=(0, 4), pady=(6, 2),
            )
            ctk.CTkLabel(grp_frame, text="Max:", font=FONT_BODY, text_color=HINT_GRAY).grid(
                row=1, column=1, sticky="w", padx=(0, 4), pady=(2, 6),
            )

            self._hsv_vars[grp_key] = {}
            for ch_idx, ch in enumerate(_field_labels):
                ctk.CTkLabel(grp_frame, text=ch, font=FONT_BODY, width=16).grid(
                    row=0, column=ch_idx * 2 + 2, padx=(4, 2), pady=(6, 2),
                )
                var_l = ctk.StringVar(value=str(lower_vals[ch_idx]))
                self._hsv_vars[grp_key][f"{ch.lower()}_l"] = var_l
                ctk.CTkEntry(grp_frame, textvariable=var_l, width=52, height=26, font=FONT_MONO).grid(
                    row=0, column=ch_idx * 2 + 3, padx=(0, 4), pady=(6, 2),
                )
                ctk.CTkLabel(grp_frame, text=ch, font=FONT_BODY, width=16).grid(
                    row=1, column=ch_idx * 2 + 2, padx=(4, 2), pady=(2, 6),
                )
                var_u = ctk.StringVar(value=str(upper_vals[ch_idx]))
                self._hsv_vars[grp_key][f"{ch.lower()}_u"] = var_u
                ctk.CTkEntry(grp_frame, textvariable=var_u, width=52, height=26, font=FONT_MONO).grid(
                    row=1, column=ch_idx * 2 + 3, padx=(0, 4), pady=(2, 6),
                )

        ctk.CTkButton(
            hsv_card, text="儲存 HSV", width=90, height=28,
            command=self._save_hsv_settings,
        ).grid(row=5, column=0, sticky="w", padx=14, pady=(4, 10))

    # ── 設定存取 ──────────────────────────────────────────────────────────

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

    def _parse_capture_region_dict(self) -> dict | None:
        """由 UI 欄位解析截圖區域；失敗時顯示錯誤並回傳 None。"""
        try:
            left   = int(self._cap_vars["left"].get())
            top    = int(self._cap_vars["top"].get())
            width  = int(self._cap_vars["width"].get())
            height = int(self._cap_vars["height"].get())
        except (ValueError, AttributeError, KeyError):
            messagebox.showerror(
                "格式錯誤", "截圖區域數值必須是整數。",
                parent=self.winfo_toplevel(),
            )
            return None
        if width <= 0 or height <= 0:
            messagebox.showerror(
                "數值錯誤", "Width 與 Height 必須大於 0。",
                parent=self.winfo_toplevel(),
            )
            return None
        return {"top": top, "left": left, "width": width, "height": height}

    def _save_capture_region(self) -> None:
        """儲存截圖區域設定並提示使用者。"""
        region = self._parse_capture_region_dict()
        if region is None:
            return
        left, top = region["left"], region["top"]
        width, height = region["width"], region["height"]
        self._cancel_save_debounce()
        self._save_settings()
        messagebox.showinfo(
            "已儲存",
            f"截圖區域已儲存：\nLeft={left}  Top={top}  Width={width}  Height={height}"
            "\n\n重新啟動跟隨後生效。",
            parent=self.winfo_toplevel(),
        )

    def _open_capture_region_from_screen(self) -> None:
        """最小化主視窗、延遲後擷取虛擬桌面，開啟矩形框選並填入截圖區域欄位。"""
        topw = self.winfo_toplevel()
        if not messagebox.askokcancel(
            "從螢幕框選",
            "程式將先最小化；請在接下來約半秒內 Alt+Tab 切到遊戲，讓小地圖出現在畫面上，"
            "以便擷取正確的桌面畫面。\n\n"
            "擷取完成後會開啟框選視窗（顯示剛才的靜態截圖），請拖曳矩形圈選小地圖。\n\n"
            "按「確定」繼續，「取消」放棄。",
            parent=topw,
        ):
            return

        def restore_main() -> None:
            try:
                topw.deiconify()
                topw.lift()
                topw.focus_force()
                topw.attributes("-topmost", True)
                topw.after(250, lambda: topw.attributes("-topmost", False))
            except tk.TclError:
                pass

        try:
            topw.iconify()
        except tk.TclError:
            pass

        def after_delay_grab() -> None:
            try:
                bgr, mon_left, mon_top, _ow, _oh = grab_virtual_desktop_bgr()
            except Exception as e:
                restore_main()
                messagebox.showerror(
                    "擷取失敗",
                    f"無法擷取螢幕：{e}",
                    parent=topw,
                )
                return

            restore_main()

            def on_done(region: dict[str, int] | None) -> None:
                if region is None:
                    return
                if not hasattr(self, "_cap_vars"):
                    return
                self._cap_vars["left"].set(str(region["left"]))
                self._cap_vars["top"].set(str(region["top"]))
                self._cap_vars["width"].set(str(region["width"]))
                self._cap_vars["height"].set(str(region["height"]))
                messagebox.showinfo(
                    "已填入",
                    "截圖區域已填入欄位。\n請按「儲存」寫入設定檔，並重新啟動跟隨後生效。",
                    parent=topw,
                )

            open_capture_region_picker(
                topw,
                bgr,
                mon_left,
                mon_top,
                title=f"框選小地圖區域（跟隨 {self._slot_index + 1}）",
                font_body=FONT_BODY,
                on_done=on_done,
            )

        self.after(_SCREEN_PICK_DELAY_MS, after_delay_grab)

    def _export_minimap_png(self) -> None:
        """將目前截圖區域存成 PNG（方便交給 AI 建議 HSV）。"""
        region = self._parse_capture_region_dict()
        if region is None:
            return
        try:
            from PIL import Image
        except ImportError:
            messagebox.showerror(
                "缺少套件", "需要 Pillow 才能匯出 PNG。",
                parent=self.winfo_toplevel(),
            )
            return
        try:
            bgr = grab_region_bgr(region)
        except Exception as e:
            messagebox.showerror(
                "截圖失敗", f"無法擷取螢幕：{e}",
                parent=self.winfo_toplevel(),
            )
            return
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        default = f"minimap_slot{self._slot_index + 1}_{ts}.png"
        path = filedialog.asksaveasfilename(
            parent=self.winfo_toplevel(),
            defaultextension=".png",
            filetypes=[("PNG", "*.png"), ("所有檔案", "*.*")],
            initialfile=default,
            title="匯出小地圖截圖",
        )
        if not path:
            return
        try:
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            Image.fromarray(rgb).save(path, format="PNG")
        except Exception as e:
            messagebox.showerror("匯出失敗", str(e), parent=self.winfo_toplevel())
            return
        messagebox.showinfo("已匯出", f"已儲存：\n{path}", parent=self.winfo_toplevel())

    def _open_hsv_roi_picker(self) -> None:
        """開啟框選視窗：依目前截圖區域擷取一幀，拖曳矩形後套用 HSV。"""
        region = self._parse_capture_region_dict()
        if region is None:
            return
        try:
            from PIL import Image, ImageTk
        except ImportError:
            messagebox.showerror(
                "缺少套件", "需要 Pillow 與 opencv-python 才能框選取色。",
                parent=self.winfo_toplevel(),
            )
            return
        try:
            bgr_full = grab_region_bgr(region)
        except Exception as e:
            messagebox.showerror(
                "截圖失敗", f"無法擷取螢幕：{e}",
                parent=self.winfo_toplevel(),
            )
            return

        h0, w0 = bgr_full.shape[:2]

        topw = self.winfo_toplevel()
        win = ctk.CTkToplevel(topw)
        win.title(f"框選顏色（跟隨 {self._slot_index + 1}）— 拖曳滑鼠畫矩形")
        win.transient(topw)
        win.wm_attributes("-topmost", True)
        win.resizable(True, True)
        win.minsize(560, 420)
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        init_gw = min(1680, max(720, int(sw * 0.9)))
        init_gh = min(1050, max(520, int(sh * 0.82)))
        win.geometry(f"{init_gw}x{init_gh}")

        hint = ctk.CTkLabel(
            win,
            text=(
                "拖曳畫出要取樣的圖示區域，再按「套用至 HSV」。"
                " 可拖曳視窗邊緣放大，方便框選小圖示。"
            ),
            font=FONT_BODY,
            wraplength=init_gw - 24,
        )
        hint.pack(padx=8, pady=(8, 4))

        frm = tk.Frame(win)
        frm.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        canvas = tk.Canvas(frm, bg="#222", highlightthickness=0)
        # 置中於可用區域，縮放後尺寸由 layout 更新
        canvas.place(relx=0.5, rely=0.5, anchor=tk.CENTER)

        disp_dims: dict[str, int] = {"dw": 0, "dh": 0}

        state: dict = {
            "x0": 0,
            "y0": 0,
            "x1": 0,
            "y1": 0,
            "drag": False,
            "rect": None,
        }

        def canvas_to_orig(
            ax: int,
            ay: int,
            bx: int,
            by: int,
            dw_i: int | None = None,
            dh_i: int | None = None,
        ) -> tuple[int, int, int, int]:
            dw = disp_dims["dw"] if dw_i is None else dw_i
            dh = disp_dims["dh"] if dh_i is None else dh_i
            dw = max(1, dw)
            dh = max(1, dh)
            ax = max(0, min(int(ax), dw - 1))
            bx = max(0, min(int(bx), dw - 1))
            ay = max(0, min(int(ay), dh - 1))
            by = max(0, min(int(by), dh - 1))
            x0c, x1c = min(ax, bx), max(ax, bx)
            y0c, y1c = min(ay, by), max(ay, by)
            ox0 = int(x0c * w0 / dw)
            ox1 = int((x1c + 1) * w0 / dw)
            oy0 = int(y0c * h0 / dh)
            oy1 = int((y1c + 1) * h0 / dh)
            ox0 = max(0, min(ox0, w0 - 1))
            oy0 = max(0, min(oy0, h0 - 1))
            ox1 = max(ox0 + 1, min(ox1, w0))
            oy1 = max(oy0 + 1, min(oy1, h0))
            return ox0, oy0, ox1, oy1

        _layout_job: dict[str, int | None] = {"id": None}

        def layout_image() -> None:
            win.update_idletasks()
            frm.update_idletasks()
            fw = max(200, frm.winfo_width() - 8)
            fh = max(150, frm.winfo_height() - 8)
            # 首次對應前 frm 可能仍為 1×1，改用視窗幾何估算內容區
            if frm.winfo_width() <= 16 or frm.winfo_height() <= 16:
                fw = max(fw, min(1400, int(sw * 0.85) - 48))
                fh = max(fh, min(900, int(sh * 0.72) - 120))
            # 允許放大（小地圖裁切時可拉滿視窗），上限避免單次縮放過大
            max_up = 8.0
            scale = min(fw / max(w0, 1), fh / max(h0, 1), max_up)
            scale = max(scale, 0.05)
            ndw = max(1, int(round(w0 * scale)))
            ndh = max(1, int(round(h0 * scale)))

            old_dw, old_dh = disp_dims["dw"], disp_dims["dh"]
            preserved: tuple[int, int, int, int] | None = None
            if (
                old_dw > 0
                and old_dh > 0
                and state.get("rect") is not None
                and not state.get("drag")
            ):
                preserved = canvas_to_orig(
                    state["x0"], state["y0"], state["x1"], state["y1"], old_dw, old_dh
                )

            disp_dims["dw"], disp_dims["dh"] = ndw, ndh
            interp = cv2.INTER_LINEAR if scale > 1.0 else cv2.INTER_AREA
            bgr_disp = cv2.resize(bgr_full, (ndw, ndh), interpolation=interp)
            rgb_disp = cv2.cvtColor(bgr_disp, cv2.COLOR_BGR2RGB)
            pil_disp = Image.fromarray(rgb_disp)
            photo = ImageTk.PhotoImage(pil_disp)

            canvas.delete("all")
            canvas.config(width=ndw, height=ndh)
            canvas.create_image(0, 0, anchor=tk.NW, image=photo)
            win._hsv_roi_photo = photo  # noqa: SLF001 — 防止回收

            state["rect"] = None
            if preserved is not None:
                ox0, oy0, ox1, oy1 = preserved
                xa = max(0, min(int(ox0 * ndw / w0), ndw - 1))
                ya = max(0, min(int(oy0 * ndh / h0), ndh - 1))
                xb = max(0, min((ox1 * ndw + w0 - 1) // w0 - 1, ndw - 1))
                yb = max(0, min((oy1 * ndh + h0 - 1) // h0 - 1, ndh - 1))
                if xb < xa:
                    xa, xb = xb, xa
                if yb < ya:
                    ya, yb = yb, ya
                state["x0"], state["y0"], state["x1"], state["y1"] = xa, ya, xb, yb
                state["rect"] = canvas.create_rectangle(
                    xa, ya, xb, yb, outline="#00FF88", width=2,
                )

        def schedule_layout(_event: tk.Event | None = None) -> None:
            if _layout_job["id"] is not None:
                win.after_cancel(_layout_job["id"])
            _layout_job["id"] = win.after(80, _run_layout)

        def _run_layout() -> None:
            _layout_job["id"] = None
            layout_image()

        frm.bind("<Configure>", schedule_layout)

        def on_press(e: tk.Event) -> None:
            state["drag"] = True
            state["x0"] = state["x1"] = e.x
            state["y0"] = state["y1"] = e.y
            if state["rect"] is not None:
                canvas.delete(state["rect"])
                state["rect"] = None

        def on_motion(e: tk.Event) -> None:
            if not state["drag"]:
                return
            state["x1"], state["y1"] = e.x, e.y
            if state["rect"] is not None:
                canvas.delete(state["rect"])
            state["rect"] = canvas.create_rectangle(
                state["x0"], state["y0"], e.x, e.y,
                outline="#00FF88", width=2,
            )

        def on_release(e: tk.Event) -> None:
            state["drag"] = False
            state["x1"], state["y1"] = e.x, e.y
            if state["rect"] is not None:
                canvas.delete(state["rect"])
            state["rect"] = canvas.create_rectangle(
                state["x0"], state["y0"], state["x1"], state["y1"],
                outline="#00FF88", width=2,
            )

        canvas.bind("<ButtonPress-1>", on_press)
        canvas.bind("<B1-Motion>", on_motion)
        canvas.bind("<ButtonRelease-1>", on_release)

        def apply_roi() -> None:
            ox0, oy0, ox1, oy1 = canvas_to_orig(
                state["x0"], state["y0"], state["x1"], state["y1"],
            )
            if (ox1 - ox0) < 3 or (oy1 - oy0) < 3:
                messagebox.showwarning(
                    "範圍太小",
                    "請拖曳稍大的矩形（至少約 3×3 像素）再套用。",
                    parent=win,
                )
                return
            roi = bgr_full[oy0:oy1, ox0:ox1]
            try:
                lo, hi = hsv_bounds_from_bgr_roi(roi)
            except Exception as ex:
                messagebox.showerror("計算失敗", str(ex), parent=win)
                return
            label = self._hsv_apply_combo.get()
            grp = _HSV_ROI_GROUP_CHOICES.get(label, "self")
            hv = self._hsv_vars.get(grp)
            if not hv:
                return
            hv["h_l"].set(str(int(lo[0])))
            hv["s_l"].set(str(int(lo[1])))
            hv["v_l"].set(str(int(lo[2])))
            hv["h_u"].set(str(int(hi[0])))
            hv["s_u"].set(str(int(hi[1])))
            hv["v_u"].set(str(int(hi[2])))
            messagebox.showinfo(
                "已填入",
                f"已將 HSV 填入「{label}」。\n請按主畫面的「儲存 HSV」寫入設定檔。",
                parent=win,
            )
            win.destroy()

        btn_row = ctk.CTkFrame(win, fg_color="transparent")
        btn_row.pack(pady=(4, 10))
        ctk.CTkButton(btn_row, text="套用至 HSV", width=120, command=apply_roi).pack(
            side="left", padx=4
        )
        ctk.CTkButton(btn_row, text="關閉", width=80, command=win.destroy).pack(
            side="left", padx=4
        )

        win.after(100, layout_image)

    def _preview_capture_region(self) -> None:
        """截圖預覽。"""
        try:
            import mss
            from PIL import Image, ImageTk
        except ImportError:
            messagebox.showerror("缺少套件", "需要 mss 和 Pillow 才能預覽截圖。",
                                 parent=self.winfo_toplevel())
            return
        region = self._parse_capture_region_dict()
        if region is None:
            return
        left, top, width, height = (
            region["left"], region["top"], region["width"], region["height"],
        )
        try:
            with mss.mss() as sct:
                raw = sct.grab(region)
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception as e:
            messagebox.showerror("截圖失敗", f"無法截圖：{e}",
                                 parent=self.winfo_toplevel())
            return

        win = ctk.CTkToplevel(self.winfo_toplevel())
        win.title(f"截圖預覽（跟隨 {self._slot_index + 1}）  [{left},{top}  {width}×{height}]")
        win.wm_attributes("-topmost", True)
        win.resizable(False, False)
        photo = ImageTk.PhotoImage(img)
        lbl = tk.Label(win, image=photo, bd=0)
        lbl.image = photo
        lbl.pack(padx=4, pady=4)

    def _save_hsv_settings(self) -> None:
        """驗證並儲存 HSV 設定。"""
        errors = []
        for grp_key, grp_label in [("self", "自身"), ("target", "目標"), ("wall", "牆壁")]:
            v = self._hsv_vars.get(grp_key, {})
            for ch, max_val in [("h", 179), ("s", 255), ("v", 255)]:
                for bound, bnd_label in [("l", "Min"), ("u", "Max")]:
                    key = f"{ch}_{bound}"
                    try:
                        val = int(v[key].get())
                        if not (0 <= val <= max_val):
                            errors.append(
                                f"{grp_label} {ch.upper()} {bnd_label}: {val} 超出範圍 [0,{max_val}]"
                            )
                    except (ValueError, KeyError):
                        errors.append(f"{grp_label} {ch.upper()} {bnd_label}: 不是有效整數")
        if errors:
            messagebox.showerror("HSV 數值錯誤", "\n".join(errors),
                                 parent=self.winfo_toplevel())
            return
        self._cancel_save_debounce()
        self._save_settings()
        messagebox.showinfo("已儲存", "HSV 顏色閾值已儲存。\n\n重新啟動跟隨後生效。",
                            parent=self.winfo_toplevel())

    # ── 熱鍵捕獲 ──────────────────────────────────────────────────────────

    def _sync_follow_pad_combo(self) -> None:
        if not hasattr(self, "_follow_pad_combo"):
            return
        self._follow_pad_combo_suppress = True
        try:
            k = self._hotkey_var.get()
            if k and is_pad_hotkey(k):
                code = parse_pad_code(k)
                disp = PHYSICAL_BUTTON_DISPLAY.get(code or "", PAD_COMBO_NONE_LABEL)
                self._follow_pad_combo.set(disp)
            else:
                self._follow_pad_combo.set(PAD_COMBO_NONE_LABEL)
        finally:
            self._follow_pad_combo_suppress = False

    def _on_follow_pad_combo_change(self, choice: str) -> None:
        if self._follow_pad_combo_suppress:
            return
        if choice == PAD_COMBO_NONE_LABEL:
            cur = self._hotkey_var.get()
            if cur and is_pad_hotkey(cur):
                _def = "f9" if self._slot_index == 0 else "f10"
                self._finalize_hotkey(_def)
            return
        code = PHYSICAL_DISPLAY_TO_CODE.get(choice)
        if not code:
            return
        spec = normalize_hotkey_spec(f"pad:{code}")
        self._finalize_hotkey(spec)

    def _start_hotkey_capture(self) -> None:
        self._follow_hk_hook_fired[0] = False
        self._hk_btn.configure(
            text="請按任意鍵…",
            fg_color=("#C87020", "#7A4400"),
            hover_color=("#A85E10", "#5A3200"),
        )
        if self._follow_hk_hook is not None:
            try:
                keyboard.unhook(self._follow_hk_hook)
            except Exception:
                pass

        def _one_shot(event: keyboard.KeyboardEvent) -> None:
            if event.event_type == keyboard.KEY_DOWN and not self._follow_hk_hook_fired[0]:
                self._follow_hk_hook_fired[0] = True
                captured = event.name
                self.after(0, lambda k=captured: self._finalize_hotkey(k))

        self._follow_hk_hook = keyboard.hook(_one_shot, suppress=False)

    def _other_slot_follow_hotkey(self) -> str | None:
        for s in range(FOLLOW_SLOT_COUNT):
            if s == self._slot_index:
                continue
            hk = self._profiles.get_follow_settings(s).get("follow_hotkey")
            if hk:
                n = normalize_hotkey_spec(str(hk))
                if n:
                    return n
        return None

    def _finalize_hotkey(self, key: str) -> None:
        if self._follow_hk_hook is not None:
            try:
                keyboard.unhook(self._follow_hk_hook)
            except Exception:
                pass
            self._follow_hk_hook = None

        key = normalize_hotkey_spec(key.strip())
        if not key:
            return
        old_key = self._hotkey_var.get()
        other = self._other_slot_follow_hotkey()
        if other and hotkeys_equivalent(key, other):
            messagebox.showerror(
                "熱鍵衝突",
                "此熱鍵已用於另一個「跟隨」分頁，請選其他按鍵。",
                parent=self.winfo_toplevel(),
            )
            _def_hk = "f9" if self._slot_index == 0 else "f10"
            disp = format_hotkey_display(old_key or _def_hk)
            self._hk_btn.configure(
                text=f"[{disp}]",
                fg_color=("gray75", "gray25"),
                hover_color=("gray65", "gray32"),
            )
            return

        if old_key:
            try:
                self._hotkey_manager.unregister(old_key)
            except Exception:
                pass
        self._hotkey_var.set(key)
        self._cancel_save_debounce()
        self._save_settings()

        if self._ctrl is not None:
            try:
                self._hotkey_manager.register(key, lambda: self.after(0, self._toggle_follow))
            except Exception:
                pass

        fd = format_hotkey_display(key)
        self._hk_btn.configure(
            text=f"[{fd}]",
            fg_color=("gray75", "gray25"),
            hover_color=("gray65", "gray32"),
        )
        self._hk_badge.configure(text=f"[{fd}]")
        self._sync_follow_pad_combo()

    # ── 跟隨控制 ──────────────────────────────────────────────────────────

    def _refresh_start_btn(self) -> None:
        if not hasattr(self, "_start_btn"):
            return
        if self._ctrl is None:
            self._start_btn.configure(state="disabled", text="▶  開始跟隨")
        elif self._ctrl.is_running:
            self._start_btn.configure(state="normal", text="⏹  停止跟隨")
        else:
            self._start_btn.configure(state="normal", text="▶  開始跟隨")

    def _toggle_follow(self) -> None:
        if self._ctrl is None:
            return
        if self._ctrl.is_running:
            self._ctrl.stop()
            self._close_debug_win()
            self._refresh_start_btn()
        else:
            # 套用 UI 設定
            self._ctrl.controller      = self._ctrl_var.get()
            self._ctrl.stop_distance   = self._stopdist_var.get()
            self._ctrl.stick_magnitude = self._mag_var.get()
            self._ctrl.invert_y        = bool(self._invert_var.get())
            self._ctrl.target_pick_farthest_when_pair = bool(self._pick_far_var.get())
            self._ctrl.self_pick_closest_to_center_when_pair = bool(
                self._pick_self_center_var.get()
            )
            self._ctrl.wall_margin_px  = int(self._margin_var.get())

            # 通用化設定
            fs = self._profiles.get_follow_settings(self._slot_index)
            self._ctrl.capture_region = fs.get("capture_region")

            def _arr(k: str):
                v = fs.get(k)
                return np.array(v, dtype=np.uint8) if v is not None else None

            self._ctrl.self_hsv_lower   = _arr("self_hsv_lower")
            self._ctrl.self_hsv_upper   = _arr("self_hsv_upper")
            self._ctrl.target_hsv_lower = _arr("target_hsv_lower")
            self._ctrl.target_hsv_upper = _arr("target_hsv_upper")
            self._ctrl.wall_hsv_lower   = _arr("wall_hsv_lower")
            self._ctrl.wall_hsv_upper   = _arr("wall_hsv_upper")

            try:
                lt = float(self._lost_timeout_var.get())
                self._ctrl.lost_timeout_sec = lt if lt > 0 else 0.0
            except (ValueError, TypeError, tk.TclError):
                self._ctrl.lost_timeout_sec = 30.0

            try:
                cs = float(self._coast_var.get())
                self._ctrl.coast_stick_sec = max(0.0, min(1.0, cs))
            except (ValueError, TypeError, tk.TclError):
                self._ctrl.coast_stick_sec = float(
                    fs.get("coast_stick_sec", 0.35)
                )

            try:
                uf = float(self._follow_fps_var.get())
                self._ctrl.update_fps = max(1.0, min(20.0, uf))
            except (ValueError, TypeError, tk.TclError):
                self._ctrl.update_fps = max(
                    1.0,
                    min(20.0, float(fs.get("follow_update_fps", 5.0))),
                )

            self._ctrl.include_preview_frame = bool(
                self._debug_var.get() or self._is_tab_visible()
            )
            self._ctrl.start()
            self._refresh_start_btn()
            if self._debug_var.get():
                self._open_debug_win()

    def _on_debug_toggled(self) -> None:
        if self._debug_var.get():
            if self._ctrl and self._ctrl.is_running:
                self._open_debug_win()
        else:
            self._close_debug_win_only()

    # ── 狀態更新回呼 ──────────────────────────────────────────────────────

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
        self._refresh_start_btn()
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

    # ── 偵錯視窗 ──────────────────────────────────────────────────────────

    def _open_debug_win(self) -> None:
        if self._follow_debug_win is not None:
            try:
                self._follow_debug_win.lift()
                self._follow_debug_win.focus_force()
                return
            except tk.TclError:
                self._follow_debug_win = None

        hk_display = self._hotkey_var.get().upper() if hasattr(self, "_hotkey_var") else "?"
        slot_label = f"跟隨 {self._slot_index + 1}"

        win = ctk.CTkToplevel(self.winfo_toplevel())
        win.title(f"自動跟隨（{slot_label}）— 路徑預覽")
        win.resizable(False, False)
        win.wm_attributes("-topmost", True)
        win.protocol("WM_DELETE_WINDOW", self._close_debug_win)

        top_bar = ctk.CTkFrame(win, height=36, corner_radius=0, fg_color=("gray80", "gray18"))
        top_bar.pack(fill="x")
        top_bar.pack_propagate(False)

        self._dbg_status_lbl = ctk.CTkLabel(
            top_bar, text="  跟隨中  ",
            font=FONT_TITLE,
            fg_color=STATUS_COLOR["following"][1],
            corner_radius=4, width=80,
        )
        self._dbg_status_lbl.pack(side="left", padx=(8, 8), pady=6)

        for attr, init_text in [
            ("_dbg_fps_lbl",  "FPS: —"),
            ("_dbg_dist_lbl", "距離: — px"),
            ("_dbg_path_lbl", "路徑: — 步"),
        ]:
            lbl = ctk.CTkLabel(top_bar, text=init_text, font=FONT_MONO)
            lbl.pack(side="left", padx=(0, 12))
            setattr(self, attr, lbl)

        ctk.CTkLabel(
            top_bar, text=f"[{hk_display} 開關]",
            font=FONT_MONO,
            fg_color=("gray70", "gray28"),
            corner_radius=4, width=72,
        ).pack(side="right", padx=(0, 8))

        canvas_wrap = tk.Frame(win, bg="#0a0a0a",
                               width=self._DBG_W, height=self._DBG_H)
        canvas_wrap.pack()
        canvas_wrap.pack_propagate(False)

        self._follow_debug_canvas = tk.Canvas(
            canvas_wrap,
            width=self._DBG_W, height=self._DBG_H,
            bg="#0a0a0a", highlightthickness=0,
        )
        self._follow_debug_canvas.pack(fill="both", expand=True)
        self._follow_debug_canvas.create_text(
            self._DBG_W // 2, self._DBG_H // 2,
            text="等待第一幀畫面…",
            fill="#444444", font=("Helvetica", 11),
        )

        bot_bar = ctk.CTkFrame(win, height=34, corner_radius=0, fg_color=("gray80", "gray18"))
        bot_bar.pack(fill="x")
        bot_bar.pack_propagate(False)

        self._dbg_self_lbl = ctk.CTkLabel(
            bot_bar, text="自身：—", font=FONT_MONO, text_color=HINT_GRAY,
        )
        self._dbg_self_lbl.pack(side="left", padx=(10, 0))

        self._dbg_target_lbl = ctk.CTkLabel(
            bot_bar, text="目標：—", font=FONT_MONO, text_color=HINT_GRAY,
        )
        self._dbg_target_lbl.pack(side="left", padx=(16, 0))

        ctk.CTkButton(
            bot_bar, text="⏹ 停止跟隨", width=90, height=26,
            fg_color=("gray65", "gray30"),
            hover_color=("gray55", "gray22"),
            command=self._close_debug_win,
        ).pack(side="right", padx=8, pady=4)

        self._follow_debug_win = win

        win.update_idletasks()
        sw = win.winfo_screenwidth()
        ww = win.winfo_reqwidth()
        # slot 1 的視窗偏移一點，避免完全重疊
        x_offset = self._slot_index * 30
        win.geometry(f"+{(sw - ww) // 2 + x_offset}+{40 + self._slot_index * 30}")

    def _close_debug_win_only(self) -> None:
        """僅關閉偵錯視窗，不停止跟隨。"""
        self._follow_debug_canvas = None
        self._follow_debug_photo  = None
        if self._follow_debug_win is not None:
            try:
                self._follow_debug_win.destroy()
            except tk.TclError:
                pass
            self._follow_debug_win = None

    def _close_debug_win(self) -> None:
        """關閉偵錯視窗並停止跟隨（WM_DELETE_WINDOW / 停止按鈕 回呼）。"""
        self._close_debug_win_only()
        if self._ctrl and self._ctrl.is_running:
            self._ctrl.stop()
            self._refresh_start_btn()
