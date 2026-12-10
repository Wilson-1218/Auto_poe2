"""跟隨槽視覺設定（截圖區域／HSV／模板）。"""
from __future__ import annotations

import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox

import cv2
import customtkinter as ctk
import numpy as np

from ui.capture_region_picker import grab_virtual_desktop_bgr, open_capture_region_picker
from ui.theme import FONT_BODY, FONT_H2, FONT_MONO, FONT_SM, HINT_GRAY
from vision.hsv_from_roi import grab_region_bgr, hsv_bounds_from_bgr_roi
from vision.minimap_analyzer import MinimapAnalyzer

# 最小化後等待使用者切回遊戲再擷取全桌面（毫秒）
_SCREEN_PICK_DELAY_MS = 600

# 框選 HSV 套用目標：顯示字串 → _hsv_vars 鍵
_HSV_ROI_GROUP_CHOICES: dict[str, str] = {
    "自身（綠）": "self",
    "目標（洋紅）": "target",
    "牆壁（黃）": "wall",
}


class FollowVisionSettingsMixin:
    """Mixin：視覺設定 UI 與相關操作。"""

    def _open_vision_settings(self) -> None:
        from ui.settings_window import open_settings_window

        fs = self._profiles.get_follow_settings(self._slot_index)
        win, body = open_settings_window(
            self,
            title=f"跟隨 {self._slot_index + 1} · 截圖與顏色",
            width=640,
            height=720,
            scrollable=False,
        )
        self._build_vision_settings_ui(body, fs)
        win.protocol("WM_DELETE_WINDOW", lambda: (win.grab_release(), win.destroy()))


    def _build_vision_settings_ui(self, parent: ctk.CTkFrame, fs: dict) -> None:
        parent.grid_columnconfigure(0, weight=1)
        vi = 0

        cap_card = ctk.CTkFrame(parent, corner_radius=10)
        cap_card.grid(row=vi, column=0, sticky="ew", pady=(0, 8))
        vi += 1
        cap_card.grid_columnconfigure((1, 3, 5, 7), weight=0)

        ctk.CTkLabel(cap_card, text="小地圖截圖區域", font=FONT_H2, anchor="w").grid(
            row=0, column=0, columnspan=8, sticky="w", padx=14, pady=(8, 4),
        )
        ctk.CTkLabel(
            cap_card,
            text="調整後需重新啟動跟隨",
            font=FONT_SM, text_color=HINT_GRAY,
        ).grid(row=1, column=0, columnspan=8, sticky="w", padx=14, pady=(0, 4))

        _cap_fields = [
            ("Left", "left"), ("Top", "top"), ("Width", "width"), ("Height", "height"),
        ]
        for col_idx, (label, key) in enumerate(_cap_fields):
            ctk.CTkLabel(cap_card, text=label, font=FONT_BODY).grid(
                row=2, column=col_idx * 2,
                padx=(14 if col_idx == 0 else 8, 4), pady=(4, 8), sticky="w",
            )
            ctk.CTkEntry(
                cap_card, textvariable=self._cap_vars[key],
                width=70, height=28, font=FONT_MONO,
            ).grid(row=2, column=col_idx * 2 + 1, padx=(0, 4), pady=(4, 8), sticky="w")

        cap_btn_row = ctk.CTkFrame(cap_card, fg_color="transparent")
        cap_btn_row.grid(row=3, column=0, columnspan=8, sticky="w", padx=10, pady=(0, 8))
        for text, width, cmd in (
            ("儲存", 70, self._save_capture_region),
            ("從螢幕框選…", 120, self._open_capture_region_from_screen),
            ("預覽截圖", 90, self._preview_capture_region),
            ("匯出 PNG…", 100, self._export_minimap_png),
            ("建立辨識模板", 110, self._save_marker_templates),
        ):
            ctk.CTkButton(
                cap_btn_row, text=text, width=width, height=28,
                fg_color="transparent" if text != "儲存" else None,
                border_width=0 if text == "儲存" else 1,
                border_color=("gray60", "gray45"),
                text_color=("gray30", "gray75") if text != "儲存" else None,
                hover_color=("gray85", "gray25") if text != "儲存" else None,
                command=cmd,
            ).pack(side="left", padx=4)

        hsv_card = ctk.CTkFrame(parent, corner_radius=10)
        hsv_card.grid(row=vi, column=0, sticky="ew", pady=4)
        hsv_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(hsv_card, text="HSV 顏色閾值", font=FONT_H2, anchor="w").grid(
            row=0, column=0, sticky="w", padx=14, pady=(8, 2),
        )
        ctk.CTkLabel(
            hsv_card,
            text="H∈[0,179] S/V∈[0,255] · 調整後需重啟跟隨",
            font=FONT_SM, text_color=HINT_GRAY,
        ).grid(row=1, column=0, sticky="w", padx=14, pady=(0, 6))

        hsv_tool = ctk.CTkFrame(hsv_card, fg_color="transparent")
        hsv_tool.grid(row=2, column=0, sticky="w", padx=14, pady=(0, 8))
        ctk.CTkLabel(hsv_tool, text="框選套用：", font=FONT_BODY).pack(side="left", padx=(0, 8))
        self._hsv_apply_combo = ctk.CTkComboBox(
            hsv_tool,
            values=list(_HSV_ROI_GROUP_CHOICES.keys()),
            width=140, height=28, font=FONT_BODY, state="readonly",
        )
        self._hsv_apply_combo.set("自身（綠）")
        self._hsv_apply_combo.pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            hsv_tool, text="從截圖框選顏色…", width=150, height=28,
            font=FONT_BODY, command=self._open_hsv_roi_picker,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            hsv_tool, text="HSV 即時過濾…", width=130, height=28,
            font=FONT_BODY, command=self._open_hsv_live_filter,
        ).pack(side="left")

        _hsv_groups = [
            ("自身", "自身（綠）", "self"),
            ("目標", "目標（洋紅）", "target"),
            ("牆壁", "牆壁（黃）", "wall"),
        ]
        _field_labels = ["H", "S", "V"]

        hsv_subtabs = ctk.CTkTabview(hsv_card, corner_radius=8)
        hsv_subtabs.grid(row=3, column=0, sticky="ew", padx=8, pady=(0, 4))

        for tab_name, grp_label, grp_key in _hsv_groups:
            hsv_subtabs.add(tab_name)
            sub_tab = hsv_subtabs.tab(tab_name)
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

            for ch_idx, ch in enumerate(_field_labels):
                ctk.CTkLabel(grp_frame, text=ch, font=FONT_BODY, width=16).grid(
                    row=0, column=ch_idx * 2 + 2, padx=(4, 2), pady=(6, 2),
                )
                ctk.CTkEntry(
                    grp_frame,
                    textvariable=self._hsv_vars[grp_key][f"{ch.lower()}_l"],
                    width=52, height=26, font=FONT_MONO,
                ).grid(row=0, column=ch_idx * 2 + 3, padx=(0, 4), pady=(6, 2))
                ctk.CTkLabel(grp_frame, text=ch, font=FONT_BODY, width=16).grid(
                    row=1, column=ch_idx * 2 + 2, padx=(4, 2), pady=(2, 6),
                )
                ctk.CTkEntry(
                    grp_frame,
                    textvariable=self._hsv_vars[grp_key][f"{ch.lower()}_u"],
                    width=52, height=26, font=FONT_MONO,
                ).grid(row=1, column=ch_idx * 2 + 3, padx=(0, 4), pady=(2, 6))

        ctk.CTkButton(
            hsv_card, text="儲存 HSV", width=90, height=28,
            command=self._save_hsv_settings,
        ).grid(row=4, column=0, sticky="w", padx=14, pady=(4, 10))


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


    def _save_marker_templates(self) -> None:
        """擷取一幀小地圖，將偵測到的自身／目標裁切為 vision/templates 模板。"""
        region = self._parse_capture_region_dict()
        if region is None:
            return

        fs = self._profiles.get_follow_settings(self._slot_index)

        def _arr(k: str):
            v = fs.get(k)
            return np.array(v, dtype=np.uint8) if v is not None else None

        analyzer = MinimapAnalyzer(
            capture_region=region,
            self_hsv_lower=_arr("self_hsv_lower"),
            self_hsv_upper=_arr("self_hsv_upper"),
            target_hsv_lower=_arr("target_hsv_lower"),
            target_hsv_upper=_arr("target_hsv_upper"),
            wall_hsv_lower=_arr("wall_hsv_lower"),
            wall_hsv_upper=_arr("wall_hsv_upper"),
            target_pick_farthest_when_pair=bool(
                fs.get("follow_pick_farthest_target", False)
            ),
            self_pick_closest_to_center_when_pair=bool(
                fs.get("follow_pick_closest_self_center", True)
            ),
        )
        try:
            frame = analyzer.capture()
            state = analyzer.analyze(frame)
        except Exception as e:
            messagebox.showerror(
                "擷取失敗",
                f"無法擷取或分析小地圖：{e}",
                parent=self.winfo_toplevel(),
            )
            analyzer.close()
            return

        saved: list[str] = []
        missing: list[str] = []
        try:
            if state.self_pos is not None:
                p = analyzer.save_template(frame, state.self_pos, "self_marker.png")
                saved.append(f"自身 → {p.name}")
            else:
                missing.append("自身（綠）")

            if state.target_pos is not None:
                p = analyzer.save_template(
                    frame, state.target_pos, "target_marker.png"
                )
                saved.append(f"目標 → {p.name}")
            else:
                missing.append("目標（洋紅）")
        finally:
            analyzer.close()

        if not saved:
            messagebox.showwarning(
                "無法建立模板",
                "本幀未偵測到可儲存的標記。\n"
                f"缺少：{', '.join(missing)}\n\n"
                "請確認遊戲內小地圖可見，並調整 HSV 後再試。",
                parent=self.winfo_toplevel(),
            )
            return

        msg = "已儲存：\n" + "\n".join(saved)
        if missing:
            msg += f"\n\n未偵測到：{', '.join(missing)}"
        msg += "\n\n重新啟動跟隨後會優先使用模板比對。"
        messagebox.showinfo("辨識模板", msg, parent=self.winfo_toplevel())


    def _open_hsv_live_filter(self) -> None:
        """開啟 HSV 即時過濾視窗（滑桿 + mask 預覽 + 形態學去雜訊）。"""
        from ui.hsv_live_filter_window import open_hsv_live_filter_window

        region = self._parse_capture_region_dict()
        if region is None:
            return
        try:
            frame = grab_region_bgr(region)
        except Exception as e:
            messagebox.showerror(
                "截圖失敗", f"無法擷取螢幕：{e}",
                parent=self.winfo_toplevel(),
            )
            return

        label = "自身（綠）"
        if hasattr(self, "_hsv_apply_combo"):
            label = self._hsv_apply_combo.get() or label
        grp = _HSV_ROI_GROUP_CHOICES.get(label, "self")
        hv = self._hsv_vars.get(grp, {})

        def _read_triplet(suffix: str) -> tuple[int, int, int]:
            try:
                return (
                    int(hv[f"h_{suffix}"].get()),
                    int(hv[f"s_{suffix}"].get()),
                    int(hv[f"v_{suffix}"].get()),
                )
            except (ValueError, KeyError, AttributeError):
                if grp == "target":
                    return (143, 225, 195) if suffix == "l" else (158, 255, 255)
                if grp == "wall":
                    return (24, 175, 175) if suffix == "l" else (36, 255, 255)
                return (50, 160, 180) if suffix == "l" else (75, 255, 255)

        lo = _read_triplet("l")
        hi = _read_triplet("u")

        def _write_group(
            key: str, lo_t: tuple[int, int, int], hi_t: tuple[int, int, int]
        ) -> None:
            vars_g = self._hsv_vars.get(key)
            if not vars_g:
                return
            vars_g["h_l"].set(str(lo_t[0]))
            vars_g["s_l"].set(str(lo_t[1]))
            vars_g["v_l"].set(str(lo_t[2]))
            vars_g["h_u"].set(str(hi_t[0]))
            vars_g["s_u"].set(str(hi_t[1]))
            vars_g["v_u"].set(str(hi_t[2]))

        def on_apply(
            key: str, lo_t: tuple[int, int, int], hi_t: tuple[int, int, int]
        ) -> None:
            _write_group(key, lo_t, hi_t)

        def on_apply_and_save(
            key: str, lo_t: tuple[int, int, int], hi_t: tuple[int, int, int]
        ) -> None:
            _write_group(key, lo_t, hi_t)
            self._cancel_save_debounce()
            self._save_settings()

        def get_group_bounds(
            key: str,
        ) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
            vars_g = self._hsv_vars.get(key, {})

            def _trip(suffix: str) -> tuple[int, int, int]:
                try:
                    return (
                        int(vars_g[f"h_{suffix}"].get()),
                        int(vars_g[f"s_{suffix}"].get()),
                        int(vars_g[f"v_{suffix}"].get()),
                    )
                except (ValueError, KeyError, AttributeError):
                    if key == "target":
                        return (143, 225, 195) if suffix == "l" else (158, 255, 255)
                    if key == "wall":
                        return (24, 175, 175) if suffix == "l" else (36, 255, 255)
                    return (50, 160, 180) if suffix == "l" else (75, 255, 255)

            return _trip("l"), _trip("u")

        open_hsv_live_filter_window(
            self,
            frame_bgr=frame,
            initial_lo=lo,
            initial_hi=hi,
            initial_group_label=label,
            slot_label=f"跟隨 {self._slot_index + 1}",
            on_apply=on_apply,
            on_apply_and_save=on_apply_and_save,
            get_group_bounds=get_group_bounds,
        )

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

