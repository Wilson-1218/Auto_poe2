"""HSV 即時過濾視窗：滑桿調閾值、原圖＋mask、形態學去雜訊。"""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox
from typing import Callable

import cv2
import customtkinter as ctk
import numpy as np
from PIL import Image, ImageTk

from ui.theme import FONT_BODY, FONT_H2, FONT_MONO, FONT_SM, HINT_GRAY
from vision.hsv_from_roi import H_MAX, SV_MAX
from vision.hsv_live_filter import apply_hsv_mask, clamp_hsv_bounds, mask_to_preview_bgr

_GROUP_LABELS: dict[str, str] = {
    "自身（綠）": "self",
    "目標（洋紅）": "target",
    "牆壁（黃）": "wall",
}

_PREVIEW_MAX_W = 420
_PREVIEW_MAX_H = 320


def open_hsv_live_filter_window(
    parent,
    *,
    frame_bgr: np.ndarray,
    initial_lo: tuple[int, int, int],
    initial_hi: tuple[int, int, int],
    initial_group_label: str = "自身（綠）",
    slot_label: str = "",
    on_apply: Callable[[str, tuple[int, int, int], tuple[int, int, int]], None] | None = None,
    on_apply_and_save: Callable[
        [str, tuple[int, int, int], tuple[int, int, int]], None
    ]
    | None = None,
    get_group_bounds: Callable[
        [str], tuple[tuple[int, int, int], tuple[int, int, int]]
    ]
    | None = None,
) -> ctk.CTkToplevel:
    """
    開啟 HSV 即時過濾視窗。

    on_apply(group_key, lo, hi)：只寫回欄位。
    on_apply_and_save：寫回欄位並儲存 profiles。
    get_group_bounds(group_key) -> (lo, hi)：切換套用目標時載入該組現值。
    """
    topw = parent.winfo_toplevel() if hasattr(parent, "winfo_toplevel") else parent
    title = "HSV 即時過濾"
    if slot_label:
        title = f"{title}（{slot_label}）"

    # 設定窗用了 grab_set，子視窗否則收不到滑鼠；先釋放再由此窗接管
    prev_grab = topw.grab_current()
    try:
        if prev_grab is not None:
            prev_grab.grab_release()
    except tk.TclError:
        prev_grab = None

    win = ctk.CTkToplevel(topw)
    win.title(title)
    win.transient(topw)
    win.wm_attributes("-topmost", True)
    win.minsize(900, 640)
    win.geometry("960x700")
    win.lift()
    win.focus_force()
    try:
        win.grab_set()
    except tk.TclError:
        pass

    state: dict = {
        "bgr": np.ascontiguousarray(frame_bgr.copy()),
        "bgr_alt": None,
        "use_alt": False,
        "photo_mask": None,
        "photo_src": None,
        "refresh_job": None,
        "closed": False,
    }

    def _restore_grab_and_destroy() -> None:
        if state["closed"]:
            return
        state["closed"] = True
        try:
            win.grab_release()
        except tk.TclError:
            pass
        try:
            win.destroy()
        except tk.TclError:
            pass
        if prev_grab is not None:
            try:
                if prev_grab.winfo_exists():
                    prev_grab.grab_set()
                    prev_grab.lift()
            except tk.TclError:
                pass

    win.protocol("WM_DELETE_WINDOW", _restore_grab_and_destroy)

    # ── 頂列 ─────────────────────────────────────────────────────────
    top = ctk.CTkFrame(win, fg_color="transparent")
    top.pack(fill="x", padx=12, pady=(10, 4))

    ctk.CTkLabel(top, text="套用至：", font=FONT_BODY).pack(side="left", padx=(0, 6))
    group_combo = ctk.CTkComboBox(
        top,
        values=list(_GROUP_LABELS.keys()),
        width=140,
        height=28,
        font=FONT_BODY,
        state="readonly",
    )
    if initial_group_label in _GROUP_LABELS:
        group_combo.set(initial_group_label)
    else:
        group_combo.set("自身（綠）")
    group_combo.pack(side="left", padx=(0, 12))

    def _load_image() -> None:
        path = filedialog.askopenfilename(
            parent=win,
            title="載入參考圖片",
            filetypes=[
                ("圖片", "*.png;*.jpg;*.jpeg;*.bmp;*.webp"),
                ("所有檔案", "*.*"),
            ],
        )
        if not path:
            return
        img = cv2.imread(path)
        if img is None:
            messagebox.showerror("載入失敗", f"無法讀取：\n{path}", parent=win)
            return
        state["bgr_alt"] = img
        state["use_alt"] = True
        src_toggle.select()
        _schedule_refresh()

    def _toggle_source() -> None:
        if bool(src_toggle.get()) and state["bgr_alt"] is None:
            src_toggle.deselect()
            messagebox.showinfo("尚無參考圖", "請先按「載入圖片…」。", parent=win)
            return
        state["use_alt"] = bool(src_toggle.get()) and state["bgr_alt"] is not None
        _schedule_refresh()

    ctk.CTkButton(
        top, text="載入圖片…", width=100, height=28, font=FONT_BODY, command=_load_image
    ).pack(side="left", padx=(0, 8))

    src_toggle = ctk.CTkCheckBox(
        top,
        text="使用載入圖",
        font=FONT_SM,
        command=_toggle_source,
    )
    src_toggle.pack(side="left", padx=(0, 8))

    # ── 滑桿區（用 set()，避免 IntVar 與 CTkSlider 不同步）────────────
    ctrl = ctk.CTkFrame(win, corner_radius=10)
    ctrl.pack(fill="x", padx=12, pady=6)

    lo0, hi0 = clamp_hsv_bounds(initial_lo, initial_hi)
    vals = {
        "h_l": int(lo0[0]),
        "h_u": int(hi0[0]),
        "s_l": int(lo0[1]),
        "s_u": int(hi0[1]),
        "v_l": int(lo0[2]),
        "v_u": int(hi0[2]),
        "open": 3,
        "close": 0,
    }
    sliders: dict[str, ctk.CTkSlider] = {}
    value_lbls: dict[str, ctk.CTkLabel] = {}

    def _row(parent_f, label: str, vmin: int, vmax: int, key: str) -> None:
        row = ctk.CTkFrame(parent_f, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=4)
        ctk.CTkLabel(row, text=label, font=FONT_BODY, width=36).pack(side="left")
        lbl = ctk.CTkLabel(
            row,
            text=f"{vals[f'{key}_l']} – {vals[f'{key}_u']}",
            font=FONT_MONO,
            width=90,
            anchor="w",
        )
        lbl.pack(side="left", padx=(4, 8))
        value_lbls[key] = lbl

        def _on_lo(v: str | float) -> None:
            iv = int(round(float(v)))
            if iv > vals[f"{key}_u"]:
                vals[f"{key}_u"] = iv
                sliders[f"{key}_u"].set(iv)
            vals[f"{key}_l"] = iv
            value_lbls[key].configure(text=f"{vals[f'{key}_l']} – {vals[f'{key}_u']}")
            _schedule_refresh()

        def _on_hi(v: str | float) -> None:
            iv = int(round(float(v)))
            if iv < vals[f"{key}_l"]:
                vals[f"{key}_l"] = iv
                sliders[f"{key}_l"].set(iv)
            vals[f"{key}_u"] = iv
            value_lbls[key].configure(text=f"{vals[f'{key}_l']} – {vals[f'{key}_u']}")
            _schedule_refresh()

        ctk.CTkLabel(row, text="Min", font=FONT_SM, text_color=HINT_GRAY).pack(
            side="left", padx=(0, 4)
        )
        s_lo = ctk.CTkSlider(
            row, from_=vmin, to=vmax, number_of_steps=max(1, vmax - vmin),
            command=_on_lo, width=220,
        )
        s_lo.set(vals[f"{key}_l"])
        s_lo.pack(side="left", padx=(0, 10))
        sliders[f"{key}_l"] = s_lo

        ctk.CTkLabel(row, text="Max", font=FONT_SM, text_color=HINT_GRAY).pack(
            side="left", padx=(0, 4)
        )
        s_hi = ctk.CTkSlider(
            row, from_=vmin, to=vmax, number_of_steps=max(1, vmax - vmin),
            command=_on_hi, width=220,
        )
        s_hi.set(vals[f"{key}_u"])
        s_hi.pack(side="left")
        sliders[f"{key}_u"] = s_hi

    ctk.CTkLabel(ctrl, text="HSV 範圍", font=FONT_H2, anchor="w").pack(
        fill="x", padx=12, pady=(8, 2)
    )
    _row(ctrl, "Hue", 0, H_MAX, "h")
    _row(ctrl, "Sat", 0, SV_MAX, "s")
    _row(ctrl, "Val", 0, SV_MAX, "v")

    morph_row = ctk.CTkFrame(ctrl, fg_color="transparent")
    morph_row.pack(fill="x", padx=10, pady=(4, 10))
    ctk.CTkLabel(morph_row, text="去雜訊", font=FONT_BODY, width=48).pack(side="left")
    ctk.CTkLabel(morph_row, text="Open", font=FONT_SM, text_color=HINT_GRAY).pack(
        side="left", padx=(8, 4)
    )
    open_lbl = ctk.CTkLabel(morph_row, text="3", font=FONT_MONO, width=28)
    open_lbl.pack(side="left")

    def _on_open(v: str | float) -> None:
        vals["open"] = int(round(float(v)))
        open_lbl.configure(text=str(vals["open"]))
        _schedule_refresh()

    s_open = ctk.CTkSlider(
        morph_row, from_=0, to=15, number_of_steps=15,
        command=_on_open, width=140,
    )
    s_open.set(vals["open"])
    s_open.pack(side="left", padx=(4, 12))

    ctk.CTkLabel(morph_row, text="Close", font=FONT_SM, text_color=HINT_GRAY).pack(
        side="left", padx=(0, 4)
    )
    close_lbl = ctk.CTkLabel(morph_row, text="0", font=FONT_MONO, width=28)
    close_lbl.pack(side="left")

    def _on_close(v: str | float) -> None:
        vals["close"] = int(round(float(v)))
        close_lbl.configure(text=str(vals["close"]))
        _schedule_refresh()

    s_close = ctk.CTkSlider(
        morph_row, from_=0, to=15, number_of_steps=15,
        command=_on_close, width=140,
    )
    s_close.set(vals["close"])
    s_close.pack(side="left", padx=(4, 0))

    def _apply_bounds_to_sliders(
        lo_t: tuple[int, int, int], hi_t: tuple[int, int, int]
    ) -> None:
        lo_a, hi_a = clamp_hsv_bounds(lo_t, hi_t)
        vals["h_l"], vals["s_l"], vals["v_l"] = int(lo_a[0]), int(lo_a[1]), int(lo_a[2])
        vals["h_u"], vals["s_u"], vals["v_u"] = int(hi_a[0]), int(hi_a[1]), int(hi_a[2])
        for k in ("h", "s", "v"):
            sliders[f"{k}_l"].set(vals[f"{k}_l"])
            sliders[f"{k}_u"].set(vals[f"{k}_u"])
            value_lbls[k].configure(text=f"{vals[f'{k}_l']} – {vals[f'{k}_u']}")
        _schedule_refresh()

    def _on_group_change(choice: str) -> None:
        if get_group_bounds is None:
            return
        key = _GROUP_LABELS.get(choice, "self")
        try:
            lo_t, hi_t = get_group_bounds(key)
        except Exception:
            return
        _apply_bounds_to_sliders(lo_t, hi_t)

    group_combo.configure(command=_on_group_change)

    # ── 預覽 ─────────────────────────────────────────────────────────
    prev = ctk.CTkFrame(win, corner_radius=10)
    prev.pack(fill="both", expand=True, padx=12, pady=6)
    prev.grid_columnconfigure((0, 1), weight=1)
    prev.grid_rowconfigure(1, weight=1)

    ctk.CTkLabel(prev, text="Mask", font=FONT_BODY).grid(
        row=0, column=0, sticky="w", padx=10, pady=(8, 2)
    )
    ctk.CTkLabel(prev, text="原圖", font=FONT_BODY).grid(
        row=0, column=1, sticky="w", padx=10, pady=(8, 2)
    )

    mask_lbl = tk.Label(prev, bg="#111111", bd=0)
    mask_lbl.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 8))
    src_lbl = tk.Label(prev, bg="#111111", bd=0)
    src_lbl.grid(row=1, column=1, sticky="nsew", padx=8, pady=(0, 8))

    def _current_bgr() -> np.ndarray:
        if state["use_alt"] and state["bgr_alt"] is not None:
            return state["bgr_alt"]
        return state["bgr"]

    def _fit(bgr: np.ndarray) -> Image.Image:
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        scale = min(_PREVIEW_MAX_W / max(w, 1), _PREVIEW_MAX_H / max(h, 1), 1.0)
        if scale < 1.0:
            nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
            rgb = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA)
        return Image.fromarray(rgb)

    def _refresh() -> None:
        state["refresh_job"] = None
        if state["closed"]:
            return
        bgr = _current_bgr()
        lo = (vals["h_l"], vals["s_l"], vals["v_l"])
        hi = (vals["h_u"], vals["s_u"], vals["v_u"])
        try:
            mask = apply_hsv_mask(
                bgr, lo, hi,
                morph_open=vals["open"],
                morph_close=vals["close"],
            )
        except Exception as e:
            messagebox.showerror("計算失敗", str(e), parent=win)
            return
        pm = ImageTk.PhotoImage(_fit(mask_to_preview_bgr(mask)), master=win)
        ps = ImageTk.PhotoImage(_fit(bgr), master=win)
        state["photo_mask"] = pm
        state["photo_src"] = ps
        mask_lbl.configure(image=pm)
        src_lbl.configure(image=ps)

    def _schedule_refresh(_event=None) -> None:
        if state["closed"]:
            return
        if state["refresh_job"] is not None:
            try:
                win.after_cancel(state["refresh_job"])
            except Exception:
                pass
        state["refresh_job"] = win.after(40, _refresh)

    def _current_bounds() -> tuple[str, tuple[int, int, int], tuple[int, int, int]]:
        label = group_combo.get()
        key = _GROUP_LABELS.get(label, "self")
        lo_a, hi_a = clamp_hsv_bounds(
            (vals["h_l"], vals["s_l"], vals["v_l"]),
            (vals["h_u"], vals["s_u"], vals["v_u"]),
        )
        lo_t = (int(lo_a[0]), int(lo_a[1]), int(lo_a[2]))
        hi_t = (int(hi_a[0]), int(hi_a[1]), int(hi_a[2]))
        return key, lo_t, hi_t

    def _do_apply() -> None:
        key, lo_t, hi_t = _current_bounds()
        if on_apply:
            on_apply(key, lo_t, hi_t)
        messagebox.showinfo(
            "已套用",
            f"已填入「{group_combo.get()}」HSV。\n可再按「套用並儲存」寫入設定檔。",
            parent=win,
        )

    def _do_apply_save() -> None:
        key, lo_t, hi_t = _current_bounds()
        if on_apply_and_save:
            on_apply_and_save(key, lo_t, hi_t)
        elif on_apply:
            on_apply(key, lo_t, hi_t)
        messagebox.showinfo(
            "已儲存",
            "HSV 已套用並寫入設定檔。\n重新啟動跟隨後生效。",
            parent=win,
        )

    bot = ctk.CTkFrame(win, fg_color="transparent")
    bot.pack(fill="x", padx=12, pady=(4, 12))
    ctk.CTkButton(bot, text="套用至欄位", width=110, command=_do_apply).pack(
        side="left", padx=4
    )
    ctk.CTkButton(bot, text="套用並儲存", width=110, command=_do_apply_save).pack(
        side="left", padx=4
    )
    ctk.CTkButton(bot, text="關閉", width=80, command=_restore_grab_and_destroy).pack(
        side="right", padx=4
    )

    win.after(50, _refresh)
    return win
