"""跟隨槽路徑預覽偵錯視窗。"""
from __future__ import annotations

import tkinter as tk

import customtkinter as ctk

from automation.follow_controller import STATUS_COLOR
from ui.theme import FONT_MONO, FONT_TITLE, HINT_GRAY


class FollowDebugWindowMixin:
    """Mixin：偵錯視窗開關。"""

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

