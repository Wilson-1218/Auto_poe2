"""跟隨槽熱鍵列與鍵盤／手把捕獲。"""
from __future__ import annotations

from tkinter import messagebox

import customtkinter as ctk

from core.constants import PHYSICAL_BUTTON_DISPLAY, PHYSICAL_DISPLAY_TO_CODE
from core.hotkey_capture import KeyboardCaptureSession
from core.hotkey_spec import (
    PAD_COMBO_NONE_LABEL,
    format_hotkey_display,
    hotkeys_equivalent,
    is_pad_hotkey,
    normalize_hotkey_spec,
    parse_pad_code,
)
from core.physical_gamepad import XINPUT_AVAILABLE
from core.profile_manager import FOLLOW_SLOT_COUNT
from ui.theme import FONT_BODY, FONT_MONO, FONT_SM, HINT_GRAY


class FollowHotkeyRowMixin:
    """Mixin：build_hotkey_row 與捕獲邏輯（掛在 FollowSlotPanel）。"""

    def build_hotkey_row(self, parent) -> None:
        """在父容器建立本槽跟隨熱鍵設定列（供自動跟隨分頁頂部彙總卡呼叫）。"""
        if hasattr(self, "_hk_btn"):
            return

        _def_hk = "f9" if self._slot_index == 0 else "f10"
        hk_disp = format_hotkey_display(self._hotkey_var.get() or _def_hk)

        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(2, 6))

        ctk.CTkLabel(
            row,
            text=f"跟隨 {self._slot_index + 1}",
            font=FONT_BODY,
            width=56,
            anchor="w",
        ).pack(side="left", padx=(0, 8))

        self._hk_btn = ctk.CTkButton(
            row,
            text=f"[{hk_disp}]",
            width=100,
            height=28,
            font=FONT_MONO,
            fg_color=("gray75", "gray25"),
            text_color=("gray20", "gray85"),
            hover_color=("gray65", "gray32"),
            command=self._start_hotkey_capture,
        )
        self._hk_btn.pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            row,
            text="還原預設",
            width=80,
            height=28,
            font=FONT_BODY,
            fg_color="transparent",
            border_width=1,
            border_color=("gray60", "gray45"),
            text_color=("gray30", "gray75"),
            hover_color=("gray85", "gray25"),
            command=lambda k=_def_hk: self._finalize_hotkey(k),
        ).pack(side="left", padx=(0, 10))

        ctk.CTkLabel(
            row,
            text="手把：",
            font=FONT_SM,
            text_color=HINT_GRAY,
        ).pack(side="left", padx=(0, 4))

        _fpad_vals = [PAD_COMBO_NONE_LABEL] + list(PHYSICAL_BUTTON_DISPLAY.values())
        self._follow_pad_combo = ctk.CTkComboBox(
            row,
            values=_fpad_vals,
            width=240,
            height=28,
            font=FONT_BODY,
            state="readonly" if XINPUT_AVAILABLE else "disabled",
            command=self._on_follow_pad_combo_change,
        )
        self._follow_pad_combo.pack(side="left")
        self._sync_follow_pad_combo()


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
        session = getattr(self, "_hk_capture_session", None)
        if session is not None and session.active:
            return
        self._hk_btn.configure(
            text="請按任意鍵…",
            fg_color=("#C87020", "#7A4400"),
            hover_color=("#A85E10", "#5A3200"),
        )
        if session is not None:
            session.cancel()
        self._hk_capture_session = KeyboardCaptureSession(
            on_key=self._finalize_hotkey,
            schedule=lambda fn: self.after(0, fn),
        )
        self._hk_capture_session.start()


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
        self._sync_follow_pad_combo()

