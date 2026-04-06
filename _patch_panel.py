"""
【僅供開發／批次修改腳本】
main.py / AppWindow 不引用此檔；請勿當正式模組 import。執行前自行備份。
"""
from pathlib import Path

p = Path("ui/follow_slot_panel.py")
t = p.read_text(encoding="utf-8")

t = t.replace(
    "from typing import Callable\n",
    "from typing import Callable, Optional\n",
)
t = t.replace(
    "from core.profile_manager import ProfileManager, CONTROLLER_COUNT\n",
    "from core.profile_manager import ProfileManager, CONTROLLER_COUNT, FOLLOW_SLOT_COUNT\n"
    "from vision.shared_minimap_grab import SharedMinimapGrabber\n",
)

t = t.replace(
    "    _DBG_W = 344\n    _DBG_H = 251\n\n    def __init__(",
    "    _DBG_W = 344\n    _DBG_H = 251\n"
    "    _PREVIEW_FRAME_STRIDE = 2\n"
    "    _SAVE_DEBOUNCE_MS = 400\n\n    def __init__(",
)

old_sig = """    def __init__(
        self,
        parent,
        slot_index: int,
        profile_manager: ProfileManager,
        get_manager: Callable[[], GamepadManager | None],
        hotkey_manager: HotkeyManager,
    ) -> None:
        super().__init__(parent, fg_color="transparent")

        self._slot_index   = slot_index
        self._profiles     = profile_manager
        self._get_manager  = get_manager
        self._hotkey_manager = hotkey_manager

        # 跟隨控制器（模擬啟動後才建立）
        self._ctrl: FollowController | None = None
"""
new_sig = """    def __init__(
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

        # 跟隨控制器（模擬啟動後才建立）
        self._ctrl: FollowController | None = None
"""
if old_sig not in t:
    raise SystemExit("__init__ sig block missing")
t = t.replace(old_sig, new_sig, 1)

old_os = """        self._ctrl = FollowController(manager)
        self._ctrl.on_update   = lambda s: self.after(0, lambda st=s: self._on_follow_update(st))
"""
new_os = """        self._ctrl = FollowController(manager)
        if self._shared_grabber is not None:
            self._ctrl.shared_minimap_grabber = self._shared_grabber
        self._ctrl.on_update   = lambda s: self.after(0, lambda st=s: self._on_follow_update(st))
"""
t = t.replace(old_os, new_os, 1)

insert_after = """    @property
    def slot_index(self) -> int:
        return self._slot_index

    def on_simulation_start(self) -> None:"""

insert_block = """    @property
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

    def on_simulation_start(self) -> None:"""

t = t.replace(insert_after, insert_block, 1)

t = t.replace(
    "            command=lambda v: (\n                self._ctrl_var.set(int(v) - 1),\n                self._save_settings(),\n            ),",
    "            command=lambda v: (\n                self._ctrl_var.set(int(v) - 1),\n                self._schedule_save_settings(),\n            ),",
)
t = t.replace(
    "                self._save_settings(),\n            ),\n        )\n\n        # 搖桿強度",
    "                self._schedule_save_settings(),\n            ),\n        )\n\n        # 搖桿強度",
)
t = t.replace(
    "                self._save_settings(),\n            ),\n        )\n\n        # 反轉 Y 軸",
    "                self._schedule_save_settings(),\n            ),\n        )\n\n        # 反轉 Y 軸",
)
t = t.replace(
    "            command=self._save_settings,",
    "            command=self._schedule_save_settings,",
)
t = t.replace(
    "                self._save_settings(),\n            ),\n        )\n        ctk.CTkLabel(\n            cfg_card,\n            text=\"路徑與牆壁保持",
    "                self._schedule_save_settings(),\n            ),\n        )\n        ctk.CTkLabel(\n            cfg_card,\n            text=\"路徑與牆壁保持",
)
t = t.replace(
    "                self._save_settings(),\n            ),",
    "                self._schedule_save_settings(),\n            ),",
    1,
)

old_save = """    def _save_settings(self) -> None:
        \"\"\"將目前 UI 狀態寫回 ProfileManager。\"\"\"
        if not hasattr(self, "_ctrl_var"):
            return

        settings: dict = {
            "controller":      self._ctrl_var.get(),
            "stop_distance":   round(self._stopdist_var.get(), 1),
            "stick_magnitude": round(self._mag_var.get(), 3),
            "invert_y":        bool(self._invert_var.get()),
            "wall_margin_px":  int(self._margin_var.get()),
            "debug_mode":      bool(self._debug_var.get()),
            "follow_hotkey":   self._hotkey_var.get() or (
                "f9" if self._slot_index == 0 else "f10"
            ),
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

        self._profiles.set_follow_settings(settings, slot=self._slot_index)
"""

new_save = """    def _cancel_save_debounce(self) -> None:
        if self._save_debounce_after is not None:
            try:
                self.after_cancel(self._save_debounce_after)
            except (tk.TclError, ValueError):
                pass
            self._save_debounce_after = None

    def _schedule_save_settings(self) -> None:
        self._cancel_save_debounce()
        self._save_debounce_after = self.after(
            self._SAVE_DEBOUNCE_MS, self._debounced_persist
        )

    def _debounced_persist(self) -> None:
        self._save_debounce_after = None
        self._persist_settings()

    def _collect_settings_dict(self) -> dict:
        settings: dict = {
            "controller":      self._ctrl_var.get(),
            "stop_distance":   round(self._stopdist_var.get(), 1),
            "stick_magnitude": round(self._mag_var.get(), 3),
            "invert_y":        bool(self._invert_var.get()),
            "wall_margin_px":  int(self._margin_var.get()),
            "debug_mode":      bool(self._debug_var.get()),
            "follow_hotkey":   self._hotkey_var.get() or (
                "f9" if self._slot_index == 0 else "f10"
            ),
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

    def _persist_settings(self) -> None:
        if not hasattr(self, "_ctrl_var"):
            return
        settings = self._collect_settings_dict()
        self._profiles.set_follow_settings(settings, slot=self._slot_index, persist=True)

    def _save_settings(self) -> None:
        self._cancel_save_debounce()
        self._persist_settings()
"""

if old_save not in t:
    raise SystemExit("_save_settings block missing")
t = t.replace(old_save, new_save, 1)

t = t.replace(
    '            return\n        self._save_settings()\n        messagebox.showinfo(\n            "已儲存",',
    '            return\n        self._cancel_save_debounce()\n        self._save_settings()\n        messagebox.showinfo(\n            "已儲存",',
)

t = t.replace(
    '            return\n        self._save_settings()\n        messagebox.showinfo("已儲存", "HSV',
    '            return\n        self._cancel_save_debounce()\n        self._save_settings()\n        messagebox.showinfo("已儲存", "HSV',
)

old_fin = """    def _finalize_hotkey(self, key: str) -> None:
        if self._follow_hk_hook is not None:
            try:
                keyboard.unhook(self._follow_hk_hook)
            except Exception:
                pass
            self._follow_hk_hook = None

        key = key.lower()
        old_key = self._hotkey_var.get()

        if old_key:
            try:
                self._hotkey_manager.unregister(old_key)
            except Exception:
                pass
        self._hotkey_var.set(key)
        self._save_settings()

        # 若模擬執行中，立即重新註冊
        if self._ctrl is not None:
            try:
                self._hotkey_manager.register(key, lambda: self.after(0, self._toggle_follow))
            except Exception:
                pass

        display = key.upper()
        self._hk_btn.configure(
            text=f"[{display}]",
            fg_color=("gray75", "gray25"),
            hover_color=("gray65", "gray32"),
        )
        self._hk_badge.configure(text=f"[{display}]")
"""

new_fin = """    def _other_slot_follow_hotkey(self) -> str | None:
        for s in range(FOLLOW_SLOT_COUNT):
            if s == self._slot_index:
                continue
            hk = self._profiles.get_follow_settings(s).get("follow_hotkey")
            if hk:
                return str(hk).lower().strip()
        return None

    def _finalize_hotkey(self, key: str) -> None:
        if self._follow_hk_hook is not None:
            try:
                keyboard.unhook(self._follow_hk_hook)
            except Exception:
                pass
            self._follow_hk_hook = None

        key = key.lower().strip()
        old_key = self._hotkey_var.get()
        other = self._other_slot_follow_hotkey()
        if other and key == other:
            messagebox.showerror(
                "熱鍵衝突",
                "此熱鍵已用於另一個「跟隨」分頁，請選其他按鍵。",
                parent=self.winfo_toplevel(),
            )
            disp = (old_key or "f9").upper()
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

        display = key.upper()
        self._hk_btn.configure(
            text=f"[{display}]",
            fg_color=("gray75", "gray25"),
            hover_color=("gray65", "gray32"),
        )
        self._hk_badge.configure(text=f"[{display}]")
"""

if old_fin not in t:
    raise SystemExit("_finalize_hotkey block missing")
t = t.replace(old_fin, new_fin, 1)

old_upd = """        if state.frame_bgr is None:
            return

        try:
            from PIL import Image, ImageTk
            import cv2 as _cv2
            rgb      = _cv2.cvtColor(state.frame_bgr, _cv2.COLOR_BGR2RGB)
            orig_img = Image.fromarray(rgb)

            scale = min(self._FOLLOW_CANVAS_W / orig_img.width,
                        self._FOLLOW_CANVAS_H / orig_img.height)
            new_w = int(orig_img.width  * scale)
            new_h = int(orig_img.height * scale)
            thumb = orig_img.resize((new_w, new_h), Image.BILINEAR)
            photo = ImageTk.PhotoImage(image=thumb)
            self._canvas.itemconfigure(self._canvas_hint, state="hidden")
            x_off = (self._FOLLOW_CANVAS_W - new_w) // 2
            y_off = (self._FOLLOW_CANVAS_H - new_h) // 2
            self._canvas.delete("frame")
            self._canvas.create_image(x_off, y_off, anchor="nw", image=photo, tags="frame")
            self._follow_photo = photo

            # 更新偵錯視窗
            if self._follow_debug_win is not None and self._follow_debug_canvas is not None:
"""

new_upd = """        if state.frame_bgr is None:
            return

        try:
            from PIL import Image, ImageTk
            import cv2 as _cv2
            rgb      = _cv2.cvtColor(state.frame_bgr, _cv2.COLOR_BGR2RGB)
            orig_img = Image.fromarray(rgb)

            self._preview_frame_counter += 1
            tab_ok = self._is_tab_visible()
            do_thumb = tab_ok and (
                self._preview_frame_counter % self._PREVIEW_FRAME_STRIDE == 0
            )

            if do_thumb:
                scale = min(self._FOLLOW_CANVAS_W / orig_img.width,
                            self._FOLLOW_CANVAS_H / orig_img.height)
                new_w = int(orig_img.width  * scale)
                new_h = int(orig_img.height * scale)
                thumb = orig_img.resize((new_w, new_h), Image.BILINEAR)
                photo = ImageTk.PhotoImage(image=thumb)
                self._canvas.itemconfigure(self._canvas_hint, state="hidden")
                x_off = (self._FOLLOW_CANVAS_W - new_w) // 2
                y_off = (self._FOLLOW_CANVAS_H - new_h) // 2
                self._canvas.delete("frame")
                self._canvas.create_image(x_off, y_off, anchor="nw", image=photo, tags="frame")
                self._follow_photo = photo

            # 更新偵錯視窗
            if self._follow_debug_win is not None and self._follow_debug_canvas is not None:
"""

if old_upd not in t:
    raise SystemExit("_on_follow_update block missing")
t = t.replace(old_upd, new_upd, 1)

p.write_text(t, encoding="utf-8")
print("panel patch done")
