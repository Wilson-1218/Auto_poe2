"""設定彈出視窗輔助。"""

from __future__ import annotations

import customtkinter as ctk


def open_settings_window(
    parent: ctk.CTk | ctk.CTkToplevel | ctk.CTkFrame,
    *,
    title: str,
    width: int = 520,
    height: int = 520,
    scrollable: bool = True,
) -> tuple[ctk.CTkToplevel, ctk.CTkFrame]:
    """建立置頂設定視窗，回傳 (視窗, 內容容器)。"""
    win = ctk.CTkToplevel(parent.winfo_toplevel())
    win.title(title)
    win.geometry(f"{width}x{height}")
    win.transient(parent.winfo_toplevel())
    win.grab_set()

    if scrollable:
        body = ctk.CTkScrollableFrame(win, fg_color="transparent")
    else:
        body = ctk.CTkFrame(win, fg_color="transparent")
    body.pack(fill="both", expand=True, padx=10, pady=10)
    return win, body
