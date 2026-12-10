"""巨集分頁全局熱鍵列 UI（鍵盤捕獲 + 手把下拉）。"""

from __future__ import annotations

from typing import Callable

import customtkinter as ctk

from core.constants import PHYSICAL_BUTTON_DISPLAY, PHYSICAL_DISPLAY_TO_CODE
from core.hotkey_capture import KeyboardCaptureSession
from core.hotkey_spec import (
    PAD_COMBO_NONE_LABEL,
    format_hotkey_display,
    is_pad_hotkey,
    normalize_hotkey_spec,
    parse_pad_code,
)
from core.physical_gamepad import XINPUT_AVAILABLE
from ui.theme import FONT_BODY, FONT_MONO, FONT_SM, FONT_TITLE, HINT_GRAY


class MacroHotkeyBindingPanel(ctk.CTkFrame):
    """
    可重複使用的熱鍵設定列（說明 + 鍵盤捕獲 + 手把下拉）。

    透過 callback 通知 AppWindow 更新 HotkeyManager 與 profiles.json。
    """

    def __init__(
        self,
        parent,
        *,
        label: str,
        description: str,
        profile_key: str,
        get_hotkey: Callable[[], str | None],
        set_hotkey: Callable[[str | None], None],
        on_capture_start: Callable[[], None],
        on_capture_end: Callable[[], None],
        schedule: Callable[[Callable[[], None]], None],
        pad_combo_values: list[str],
    ) -> None:
        super().__init__(parent, fg_color="transparent")
        self._profile_key = profile_key
        self._get_hotkey = get_hotkey
        self._set_hotkey = set_hotkey
        self._on_capture_start = on_capture_start
        self._on_capture_end = on_capture_end
        self._schedule = schedule
        self._pad_combo_suppress = False
        self._capture: KeyboardCaptureSession | None = None

        ctk.CTkLabel(
            self,
            text=description,
            font=FONT_SM,
            text_color=HINT_GRAY,
            wraplength=720,
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x")

        ctk.CTkLabel(row, text=label, font=FONT_BODY).pack(
            side="left", padx=(0, 8)
        )

        self._set_btn = ctk.CTkButton(
            row, text="點擊設定", width=80, height=26,
            font=FONT_BODY,
            fg_color="transparent", border_width=1,
            command=self._start_capture,
        )
        self._set_btn.pack(side="left", padx=(0, 4))

        self._badge = ctk.CTkLabel(
            row, text="",
            font=FONT_MONO,
            fg_color=("#1E6B8F", "#154A63"), corner_radius=4,
            text_color="white",
        )

        self._clear_btn = ctk.CTkButton(
            row, text="✕", width=22, height=22,
            fg_color="transparent",
            hover_color=("gray70", "gray32"),
            text_color=("gray45", "gray60"),
            font=FONT_TITLE,
            command=self._clear_hotkey,
        )

        ctk.CTkLabel(
            row, text="（鍵盤）",
            font=FONT_BODY, text_color="gray45",
        ).pack(side="left", padx=(8, 0))

        pad_row = ctk.CTkFrame(self, fg_color="transparent")
        pad_row.pack(fill="x", pady=(6, 0))

        ctk.CTkLabel(
            pad_row,
            text="或 手把（XInput，與上方擇一）：",
            font=FONT_SM, text_color=HINT_GRAY,
        ).pack(side="left", padx=(0, 8))

        self._pad_combo = ctk.CTkComboBox(
            pad_row,
            values=pad_combo_values,
            width=280,
            height=26,
            font=FONT_BODY,
            state="readonly" if XINPUT_AVAILABLE else "disabled",
            command=self._on_pad_combo_change,
        )
        self._pad_combo.set(PAD_COMBO_NONE_LABEL)
        self._pad_combo.pack(side="left", padx=(0, 8))

        ctk.CTkLabel(
            self,
            text=(
                "背鍵（L4/R4）：XInput 有線/2.4G 下需先在 GameSir 用 M+背鍵映射到 "
                "Back/Start 等，再於此選對應手把鍵；執行 python scripts/probe_physical_buttons.py "
                "可查看實際收到的按鍵代碼。"
            ),
            font=FONT_SM,
            text_color=HINT_GRAY,
            wraplength=720,
            anchor="w",
            justify="left",
        ).pack(fill="x", pady=(4, 0))

        self.refresh_ui()

    def refresh_ui(self) -> None:
        hk = self._get_hotkey()
        if hk:
            self._set_btn.configure(
                text="重新設定", width=72,
                fg_color="transparent", border_width=1,
                hover_color=("gray70", "gray32"),
                command=self._start_capture,
            )
            self._badge.configure(text=f"  {format_hotkey_display(hk)}  ")
            self._badge.pack(side="left", padx=(0, 4))
            self._clear_btn.pack(side="left", padx=(0, 4))
        else:
            self._set_btn.configure(
                text="點擊設定", width=80,
                fg_color="transparent", border_width=1,
                hover_color=("gray70", "gray32"),
                command=self._start_capture,
            )
            self._badge.pack_forget()
            self._clear_btn.pack_forget()
        self._sync_pad_combo()

    def cancel_capture(self) -> None:
        if self._capture is not None:
            self._capture.cancel()
            self._capture = None
        self.refresh_ui()

    def _start_capture(self) -> None:
        if self._capture and self._capture.active:
            self._capture.cancel()
            self.refresh_ui()
            return

        self._set_btn.configure(
            text="按任意鍵…（取消點此）",
            fg_color=("#C87020", "#7A4400"),
            hover_color=("#A85E10", "#5A3200"),
            command=self._start_capture,
            width=145,
        )
        self._badge.pack_forget()
        self._clear_btn.pack_forget()

        self._capture = KeyboardCaptureSession(
            on_key=self._finalize_capture,
            on_start=self._on_capture_start,
            on_end=self._on_capture_end,
            schedule=self._schedule,
        )
        self._capture.start()

    def _finalize_capture(self, key: str) -> None:
        spec = normalize_hotkey_spec(key.lower()) or key.lower()
        self._set_hotkey(spec)
        self.refresh_ui()

    def _clear_hotkey(self) -> None:
        self._set_hotkey(None)
        self.refresh_ui()

    def _sync_pad_combo(self) -> None:
        self._pad_combo_suppress = True
        try:
            k = self._get_hotkey()
            if k and is_pad_hotkey(k):
                code = parse_pad_code(k)
                disp = PHYSICAL_BUTTON_DISPLAY.get(code or "", PAD_COMBO_NONE_LABEL)
                self._pad_combo.set(disp)
            else:
                self._pad_combo.set(PAD_COMBO_NONE_LABEL)
        finally:
            self._pad_combo_suppress = False

    def _on_pad_combo_change(self, choice: str) -> None:
        if self._pad_combo_suppress:
            return
        if choice == PAD_COMBO_NONE_LABEL:
            k = self._get_hotkey()
            if k and is_pad_hotkey(k):
                self._set_hotkey(None)
                self.refresh_ui()
            return
        code = PHYSICAL_DISPLAY_TO_CODE.get(choice)
        if not code:
            return
        self._set_hotkey(normalize_hotkey_spec(f"pad:{code}"))
        self.refresh_ui()
