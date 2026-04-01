"""
全螢幕（虛擬桌面）截圖後，在 Canvas 上拖曳矩形以取得 capture_region 字典。

座標與 vision/hsv_from_roi.grab_region_bgr 使用的 mss 像素座標一致。
"""

from __future__ import annotations

from typing import Any, Callable

import cv2
import customtkinter as ctk
import numpy as np
import tkinter as tk
from PIL import Image, ImageTk

_MAX_REGION_SIDE = 16384
_MIN_DRAG_PX = 3
_MAX_CANVAS_W = 920
_MAX_CANVAS_H = 620


def grab_virtual_desktop_bgr() -> tuple[np.ndarray, int, int, int, int]:
    """
    以 mss 擷取 monitors[0]（整個虛擬桌面）。

    Returns:
        bgr: BGR uint8，形狀 (H, W, 3)
        monitor_left, monitor_top: 虛擬桌面原點在螢幕座標中的偏移
        orig_w, orig_h: 與 bgr 寬高一致
    """
    import mss

    with mss.mss() as sct:
        mon = sct.monitors[0]
        raw = sct.grab(mon)
        bgra = np.asarray(raw, dtype=np.uint8)
    bgr = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
    h, w = bgr.shape[:2]
    return (
        bgr,
        int(mon["left"]),
        int(mon["top"]),
        int(w),
        int(h),
    )


def _canvas_to_image_rect(
    ax: int,
    ay: int,
    bx: int,
    by: int,
    *,
    dw: int,
    dh: int,
    w0: int,
    h0: int,
) -> tuple[int, int, int, int]:
    """Canvas 座標 → 截圖影像內的像素矩形 [ox0, oy0, ox1, oy1)。"""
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


def _image_rect_to_capture_region(
    ox0: int,
    oy0: int,
    ox1: int,
    oy1: int,
    monitor_left: int,
    monitor_top: int,
) -> dict[str, int] | None:
    left = monitor_left + ox0
    top = monitor_top + oy0
    width = ox1 - ox0
    height = oy1 - oy0
    if width < 1 or height < 1:
        return None
    if width > _MAX_REGION_SIDE or height > _MAX_REGION_SIDE:
        return None
    return {"left": left, "top": top, "width": width, "height": height}


def open_capture_region_picker(
    parent: tk.Misc,
    bgr_full: np.ndarray,
    monitor_left: int,
    monitor_top: int,
    *,
    title: str = "框選小地圖截圖區域",
    font_body: tuple[Any, ...] | str = ("Microsoft JhengHei", 14),
    on_done: Callable[[dict[str, int] | None], None],
) -> None:
    """
    顯示可縮放截圖與矩形框選；完成時呼叫 on_done(region) 或 on_done(None)。

    region 格式：{"left","top","width","height"}，與 profiles.json capture_region 相同。
    """
    h0, w0 = bgr_full.shape[:2]
    if w0 < 1 or h0 < 1:
        on_done(None)
        return

    scale = min(_MAX_CANVAS_W / max(w0, 1), _MAX_CANVAS_H / max(h0, 1), 1.0)
    dw = max(1, int(round(w0 * scale)))
    dh = max(1, int(round(h0 * scale)))
    bgr_disp = (
        bgr_full
        if scale >= 1.0 - 1e-6
        else cv2.resize(bgr_full, (dw, dh), interpolation=cv2.INTER_AREA)
    )
    rgb_disp = cv2.cvtColor(bgr_disp, cv2.COLOR_BGR2RGB)
    pil_disp = Image.fromarray(rgb_disp)

    win = ctk.CTkToplevel(parent)
    win.title(title)
    win.transient(parent)
    win.wm_attributes("-topmost", True)

    finished = {"done": False}

    def finish(result: dict[str, int] | None) -> None:
        if finished["done"]:
            return
        finished["done"] = True
        try:
            win.destroy()
        except tk.TclError:
            pass
        on_done(result)

    hint = ctk.CTkLabel(
        win,
        text="拖曳滑鼠畫出矩形，再按「套用」。Esc 取消。",
        font=font_body,
    )
    hint.pack(padx=8, pady=(8, 4))

    canvas = tk.Canvas(win, width=dw, height=dh, bg="#222", highlightthickness=0)
    canvas.pack(padx=8, pady=4)
    photo = ImageTk.PhotoImage(pil_disp)
    canvas.create_image(0, 0, anchor=tk.NW, image=photo)

    state: dict = {
        "x0": 0,
        "y0": 0,
        "x1": 0,
        "y1": 0,
        "drag": False,
        "rect": None,
    }

    apply_btn: ctk.CTkButton

    def set_apply_enabled(ok: bool) -> None:
        apply_btn.configure(state="normal" if ok else "disabled")

    def on_press(e: tk.Event) -> None:
        state["drag"] = True
        state["x0"] = state["x1"] = e.x
        state["y0"] = state["y1"] = e.y
        set_apply_enabled(False)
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
            state["x0"],
            state["y0"],
            e.x,
            e.y,
            outline="#00FF88",
            width=2,
        )

    def on_release(e: tk.Event) -> None:
        state["drag"] = False
        state["x1"], state["y1"] = e.x, e.y
        if state["rect"] is not None:
            canvas.delete(state["rect"])
        state["rect"] = canvas.create_rectangle(
            state["x0"],
            state["y0"],
            state["x1"],
            state["y1"],
            outline="#00FF88",
            width=2,
        )
        ox0, oy0, ox1, oy1 = _canvas_to_image_rect(
            state["x0"],
            state["y0"],
            state["x1"],
            state["y1"],
            dw=dw,
            dh=dh,
            w0=w0,
            h0=h0,
        )
        ok = (ox1 - ox0) >= _MIN_DRAG_PX and (oy1 - oy0) >= _MIN_DRAG_PX
        set_apply_enabled(ok)

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_motion)
    canvas.bind("<ButtonRelease-1>", on_release)

    win._cap_region_photo = photo  # noqa: SLF001 — 防止 GC

    def apply_selection() -> None:
        ox0, oy0, ox1, oy1 = _canvas_to_image_rect(
            state["x0"],
            state["y0"],
            state["x1"],
            state["y1"],
            dw=dw,
            dh=dh,
            w0=w0,
            h0=h0,
        )
        if (ox1 - ox0) < _MIN_DRAG_PX or (oy1 - oy0) < _MIN_DRAG_PX:
            return
        region = _image_rect_to_capture_region(
            ox0, oy0, ox1, oy1, monitor_left, monitor_top
        )
        if region is None:
            return
        finish(region)

    def reset_selection() -> None:
        state["drag"] = False
        if state["rect"] is not None:
            canvas.delete(state["rect"])
            state["rect"] = None
        set_apply_enabled(False)

    def on_cancel() -> None:
        finish(None)

    btn_row = ctk.CTkFrame(win, fg_color="transparent")
    btn_row.pack(pady=(4, 10))
    apply_btn = ctk.CTkButton(
        btn_row,
        text="套用",
        width=100,
        command=apply_selection,
        state="disabled",
    )
    apply_btn.pack(side="left", padx=4)
    ctk.CTkButton(btn_row, text="重選", width=80, command=reset_selection).pack(
        side="left", padx=4
    )
    ctk.CTkButton(btn_row, text="取消", width=80, command=on_cancel).pack(
        side="left", padx=4
    )

    win.protocol("WM_DELETE_WINDOW", on_cancel)
    win.bind("<Escape>", lambda _e: on_cancel())

    win.after(100, lambda: win.focus_force())
