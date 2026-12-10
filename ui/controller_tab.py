"""單一控制器設定分頁（鍵盤映射 + 實體手把映射）。"""
from __future__ import annotations

from typing import Callable

import customtkinter as ctk
import keyboard
from tkinter import messagebox

from core.constants import (
    BUTTON_NAME_TO_CONST,
    BUTTON_NAMES,
    PHYSICAL_BUTTON_CODES,
    PHYSICAL_BUTTON_DISPLAY,
    STICK_NAME_TO_AXIS,
)
from core.gamepad_preset_manager import GamepadPresetManager
from core.physical_gamepad import XINPUT_AVAILABLE
from core.profile_manager import ProfileManager
from ui.theme import FONT_BODY, FONT_MONO, FONT_SM, FONT_TITLE, HINT_GRAY

class ControllerTab(ctk.CTkFrame):
    """
    單一控制器設定分頁。

    內含兩個子分頁：
      - 鍵盤映射：按鍵捕獲 + 虛擬按鍵選擇
      - 實體手把映射：實體按鍵下拉 + 虛擬按鍵選擇
    """

    def __init__(
        self,
        parent: ctk.CTkFrame,
        controller_index: int,
        profile_manager: ProfileManager,
        on_bindings_changed: Callable[[], None],
        on_capture_start: Callable[[], None],
        on_capture_end: Callable[[], None],
        preset_manager: GamepadPresetManager | None = None,
    ) -> None:
        super().__init__(parent, fg_color="transparent")

        self.controller_index = controller_index
        self._profiles = profile_manager
        self._on_bindings_changed = on_bindings_changed
        self._on_capture_start = on_capture_start
        self._on_capture_end = on_capture_end
        self._preset_manager = preset_manager or GamepadPresetManager()

        self._capture_in_progress = False
        self._captured_key: str | None = None
        self._capture_hook: Callable | None = None
        self._hook_fired = [False]

        # 預設清單快取：[{name, description, is_builtin, path}, ...]
        self._preset_list: list[dict] = []

        self._build_ui()

    # ── UI 建構 ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # 頂部 Slot 標籤（啟動模擬後顯示 XInput Slot 編號）
        self._slot_label = ctk.CTkLabel(
            self,
            text=f"控制器 {self.controller_index + 1}",
            font=FONT_TITLE,
            text_color=HINT_GRAY,
            anchor="w",
        )
        self._slot_label.grid(row=0, column=0, sticky="w", padx=10, pady=(4, 0))

        inner = ctk.CTkTabview(self, corner_radius=8)
        inner.grid(row=1, column=0, sticky="nsew")
        inner.add("鍵盤映射")
        inner.add("實體手把映射")

        self._build_keyboard_tab(inner.tab("鍵盤映射"))
        self._build_physical_tab(inner.tab("實體手把映射"))

    def update_slot_label(self, text: str) -> None:
        """由 AppWindow 呼叫，更新頂部的 Slot 說明標籤。"""
        try:
            self._slot_label.configure(text=text)
        except Exception:
            pass

    # ── 鍵盤映射子分頁 ────────────────────────────────────────────────

    def _build_keyboard_tab(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=1)

        self._kb_list = ctk.CTkScrollableFrame(
            parent, label_text="  目前鍵盤綁定",
            label_font=FONT_TITLE,
        )
        self._kb_list.grid(row=0, column=0, sticky="nsew", padx=8, pady=(8, 4))

        add_card = ctk.CTkFrame(parent, corner_radius=10)
        add_card.grid(row=1, column=0, sticky="ew", padx=8, pady=(4, 8))
        add_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            add_card, text="新增 / 修改鍵盤綁定",
            font=FONT_TITLE,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=14, pady=(10, 6))

        ctk.CTkLabel(add_card, text="鍵盤按鍵：").grid(
            row=1, column=0, padx=(14, 6), pady=12, sticky="w"
        )
        self._capture_btn = ctk.CTkButton(
            add_card, text="點擊後按任意鍵", width=185, height=34,
            command=self._start_capture,
        )
        self._capture_btn.grid(row=1, column=1, padx=6, pady=12, sticky="w")
        self._cap_default_fg = self._capture_btn.cget("fg_color")
        self._cap_default_hover = self._capture_btn.cget("hover_color")

        ctk.CTkLabel(add_card, text="手把按鍵：").grid(
            row=2, column=0, padx=(14, 6), pady=12, sticky="w"
        )
        self._kb_btn_combo = ctk.CTkComboBox(
            add_card, values=BUTTON_NAMES, width=185, height=34
        )
        self._kb_btn_combo.set("A")
        self._kb_btn_combo.grid(row=2, column=1, padx=6, pady=12, sticky="w")

        ctk.CTkButton(
            add_card, text="新增", width=80, height=76,
            command=self._add_kb_binding,
        ).grid(row=1, column=2, rowspan=2, padx=(6, 14), pady=12)

        self._refresh_kb_bindings()

    # ── 實體手把映射子分頁 ────────────────────────────────────────────

    def _build_physical_tab(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(1, weight=1)

        # 可用性提示
        if not XINPUT_AVAILABLE:
            ctk.CTkLabel(
                parent,
                text="⚠  無法載入 XInput DLL\n（需要 Windows + DirectX Runtime）",
                font=FONT_BODY,
                text_color=("#BB8800", "#FFCC44"),
                justify="center",
            ).pack(expand=True)
            return

        # ── 預設面板 ────────────────────────────────────────────────────
        preset_card = ctk.CTkFrame(parent, corner_radius=10)
        preset_card.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        preset_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            preset_card, text="手把預設設定檔",
            font=FONT_TITLE,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=14, pady=(10, 4))

        # 下拉選單
        self._preset_combo = ctk.CTkComboBox(
            preset_card,
            values=["（無預設可用）"],
            width=220, height=34,
            command=self._on_preset_selected,
        )
        self._preset_combo.grid(row=1, column=0, columnspan=2, padx=(14, 6), pady=(4, 2), sticky="w")

        ctk.CTkButton(
            preset_card, text="載入", width=70, height=34,
            command=self._load_preset,
        ).grid(row=1, column=2, padx=(4, 14), pady=(4, 2))

        # 說明 Label
        self._preset_desc_label = ctk.CTkLabel(
            preset_card,
            text="",
            font=FONT_SM,
            text_color=HINT_GRAY,
            wraplength=330,
            justify="left",
            anchor="w",
        )
        self._preset_desc_label.grid(row=2, column=0, columnspan=2, padx=14, pady=(0, 4), sticky="w")

        ctk.CTkButton(
            preset_card, text="另存為自訂預設", width=130, height=28,
            fg_color="transparent",
            border_width=1,
            border_color=("gray60", "gray45"),
            text_color=("gray30", "gray75"),
            hover_color=("gray85", "gray25"),
            font=FONT_SM,
            command=self._save_as_preset,
        ).grid(row=2, column=2, padx=(4, 14), pady=(0, 6))

        self._refresh_preset_combo()

        # ── 現有映射清單 ──────────────────────────────────────────────
        self._phys_list = ctk.CTkScrollableFrame(
            parent, label_text="  目前實體手把映射",
            label_font=FONT_TITLE,
        )
        self._phys_list.grid(row=1, column=0, sticky="nsew", padx=8, pady=(4, 4))

        add_card = ctk.CTkFrame(parent, corner_radius=10)
        add_card.grid(row=2, column=0, sticky="ew", padx=8, pady=(4, 8))
        add_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            add_card, text="新增 / 修改實體手把映射",
            font=FONT_TITLE,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=14, pady=(10, 6))

        ctk.CTkLabel(add_card, text="實體按鍵：").grid(
            row=1, column=0, padx=(14, 6), pady=12, sticky="w"
        )
        self._phys_src_combo = ctk.CTkComboBox(
            add_card, values=PHYSICAL_BUTTON_CODES, width=185, height=34
        )
        self._phys_src_combo.set(PHYSICAL_BUTTON_CODES[0])
        self._phys_src_combo.grid(row=1, column=1, padx=6, pady=12, sticky="w")

        ctk.CTkLabel(add_card, text="虛擬按鍵：").grid(
            row=2, column=0, padx=(14, 6), pady=12, sticky="w"
        )
        self._phys_btn_combo = ctk.CTkComboBox(
            add_card, values=BUTTON_NAMES, width=185, height=34
        )
        self._phys_btn_combo.set("A")
        self._phys_btn_combo.grid(row=2, column=1, padx=6, pady=12, sticky="w")

        ctk.CTkButton(
            add_card, text="新增", width=80, height=76,
            command=self._add_phys_binding,
        ).grid(row=1, column=2, rowspan=2, padx=(6, 14), pady=12)

        self._refresh_phys_bindings()

    # ── 預設管理 ──────────────────────────────────────────────────────

    def _refresh_preset_combo(self) -> None:
        """重新載入所有預設並更新下拉選單。"""
        self._preset_list = self._preset_manager.list_all()
        names = [p["name"] for p in self._preset_list]
        if names:
            self._preset_combo.configure(values=names)
            self._preset_combo.set(names[0])
            self._on_preset_selected(names[0])
        else:
            self._preset_combo.configure(values=["（無預設可用）"])
            self._preset_combo.set("（無預設可用）")
            self._preset_desc_label.configure(text="")

    def _on_preset_selected(self, selected_name: str) -> None:
        """下拉選單切換時，更新說明 Label。"""
        for p in self._preset_list:
            if p["name"] == selected_name:
                desc = p["description"]
                self._preset_desc_label.configure(
                    text=desc if desc else "（無說明）"
                )
                return
        self._preset_desc_label.configure(text="")

    def _load_preset(self) -> None:
        """載入選定預設，覆蓋目前 physical_bindings。"""
        selected_name = self._preset_combo.get()
        target = next(
            (p for p in self._preset_list if p["name"] == selected_name), None
        )
        if target is None:
            messagebox.showwarning(
                "找不到預設", "請先選擇一個有效的預設設定檔。",
                parent=self.winfo_toplevel(),
            )
            return
        try:
            bindings = self._preset_manager.load(target["path"])
        except Exception as e:
            messagebox.showerror(
                "載入失敗", f"無法載入預設：{e}",
                parent=self.winfo_toplevel(),
            )
            return

        self._profiles.set_physical_bindings(self.controller_index, bindings)
        self._on_bindings_changed()
        self._refresh_phys_bindings()
        messagebox.showinfo(
            "載入成功",
            f"已套用預設「{selected_name}」\n共載入 {len(bindings)} 條映射。",
            parent=self.winfo_toplevel(),
        )

    def _save_as_preset(self) -> None:
        """將目前 physical_bindings 另存為使用者自訂預設。"""
        bindings = list(self._profiles.get_physical_bindings(self.controller_index))
        if not bindings:
            messagebox.showwarning(
                "無映射可儲存", "目前沒有任何實體手把映射，無法儲存為預設。",
                parent=self.winfo_toplevel(),
            )
            return

        dialog = ctk.CTkInputDialog(
            text="請輸入自訂預設名稱：",
            title="另存為自訂預設",
        )
        name = dialog.get_input()
        if not name or not name.strip():
            return

        desc_dialog = ctk.CTkInputDialog(
            text="請輸入說明文字（可留空）：",
            title="另存為自訂預設",
        )
        desc = desc_dialog.get_input() or ""

        try:
            self._preset_manager.save_user(name.strip(), desc.strip(), bindings)
        except Exception as e:
            messagebox.showerror(
                "儲存失敗", f"無法儲存預設：{e}",
                parent=self.winfo_toplevel(),
            )
            return

        self._refresh_preset_combo()
        self._preset_combo.set(name.strip())
        messagebox.showinfo(
            "儲存成功",
            f"已儲存自訂預設「{name.strip()}」。",
            parent=self.winfo_toplevel(),
        )

    # ── 鍵盤綁定清單 ─────────────────────────────────────────────────

    def _refresh_kb_bindings(self) -> None:
        if not hasattr(self, "_kb_list"):
            return
        for w in self._kb_list.winfo_children():
            w.destroy()
        bindings = self._profiles.get_bindings(self.controller_index)
        if not bindings:
            ctk.CTkLabel(
                self._kb_list, text="尚無鍵盤綁定",
                text_color="gray60", font=FONT_BODY,
            ).pack(pady=16)
            return
        for i, b in enumerate(bindings):
            self._render_row(self._kb_list, b["key"].upper(), b["button"], i, "kb")

    def _render_row(
        self,
        parent: ctk.CTkScrollableFrame,
        src_text: str,
        dst_text: str,
        index: int,
        kind: str,
    ) -> None:
        row = ctk.CTkFrame(parent, fg_color=("gray88", "gray18"), corner_radius=8)
        row.pack(fill="x", padx=4, pady=3)

        ctk.CTkLabel(
            row, text=f"  {src_text}  ",
            font=FONT_MONO,
            fg_color=("gray78", "gray30"), corner_radius=6,
            width=90, anchor="center",
        ).pack(side="left", padx=(8, 4), pady=7)

        ctk.CTkLabel(
            row, text="→", text_color="gray60", font=FONT_BODY
        ).pack(side="left", padx=4)

        ctk.CTkLabel(
            row, text=f"  {dst_text}  ",
            font=FONT_BODY,
            fg_color=("gray72", "gray35"), corner_radius=6,
            width=115, anchor="center",
        ).pack(side="left", padx=(4, 8), pady=7)

        delete_cmd = (
            (lambda i=index: self._delete_kb_binding(i))
            if kind == "kb"
            else (lambda i=index: self._delete_phys_binding(i))
        )
        ctk.CTkButton(
            row, text="✕", width=30, height=30,
            fg_color="transparent",
            hover_color=("gray70", "gray28"),
            text_color=("gray45", "gray60"),
            font=FONT_TITLE,
            command=delete_cmd,
        ).pack(side="right", padx=(4, 8), pady=7)

    # ── 實體手把綁定清單 ──────────────────────────────────────────────

    def _refresh_phys_bindings(self) -> None:
        if not hasattr(self, "_phys_list"):
            return
        for w in self._phys_list.winfo_children():
            w.destroy()
        bindings = self._profiles.get_physical_bindings(self.controller_index)
        if not bindings:
            ctk.CTkLabel(
                self._phys_list,
                text="尚無實體手把映射",
                text_color="gray60", font=FONT_BODY,
            ).pack(pady=16)
            return
        for i, b in enumerate(bindings):
            display = PHYSICAL_BUTTON_DISPLAY.get(b["physical_button"], b["physical_button"])
            self._render_row(self._phys_list, display, b["button"], i, "phys")

    # ── 鍵盤捕獲邏輯 ─────────────────────────────────────────────────

    def _start_capture(self) -> None:
        if self._capture_in_progress:
            return
        self._capture_in_progress = True
        self._captured_key = None
        self._hook_fired[0] = False

        self._capture_btn.configure(
            text="請按下任意鍵…（點擊取消）",
            fg_color=("#C87020", "#7A4400"),
            hover_color=("#A85E10", "#5A3200"),
            command=self._cancel_capture,
        )
        self._on_capture_start()

        def _one_shot(event: keyboard.KeyboardEvent) -> None:
            if event.event_type == keyboard.KEY_DOWN and not self._hook_fired[0]:
                self._hook_fired[0] = True
                captured = event.name
                self.after(0, lambda: self._finalize_capture(captured))

        self._capture_hook = keyboard.hook(_one_shot, suppress=False)

    def _finalize_capture(self, key: str) -> None:
        if self._capture_hook is not None:
            try:
                keyboard.unhook(self._capture_hook)
            except Exception:
                pass
            self._capture_hook = None
        self._captured_key = key.lower()
        self._capture_in_progress = False
        self._capture_btn.configure(
            text=f"已選：{key.upper()}  ✓",
            fg_color=("#226E30", "#145220"),
            hover_color=("#1A5A26", "#0E3E18"),
            command=self._start_capture,
        )
        self._on_capture_end()

    def _cancel_capture(self) -> None:
        if self._capture_hook is not None:
            try:
                keyboard.unhook(self._capture_hook)
            except Exception:
                pass
            self._capture_hook = None
        self._capture_in_progress = False
        self._captured_key = None
        self._reset_capture_btn()
        self._on_capture_end()

    def _reset_capture_btn(self) -> None:
        if hasattr(self, "_capture_btn"):
            self._capture_btn.configure(
                text="點擊後按任意鍵",
                fg_color=self._cap_default_fg,
                hover_color=self._cap_default_hover,
                command=self._start_capture,
            )

    def force_cancel_capture(self) -> None:
        """供外部呼叫（模擬停止時）強制終止進行中的捕獲。"""
        was_active = self._capture_in_progress
        if self._capture_hook is not None:
            try:
                keyboard.unhook(self._capture_hook)
            except Exception:
                pass
            self._capture_hook = None
        self._capture_in_progress = False
        self._captured_key = None
        self.after(0, self._reset_capture_btn)
        if was_active:
            self._on_capture_end()

    # ── 鍵盤綁定 CRUD ─────────────────────────────────────────────────

    def _add_kb_binding(self) -> None:
        if not self._captured_key:
            messagebox.showwarning(
                "尚未選擇按鍵", "請先點擊「點擊後按任意鍵」選擇鍵盤按鍵。",
                parent=self.winfo_toplevel(),
            )
            return
        selected = self._kb_btn_combo.get()
        if not selected or (
            selected not in BUTTON_NAME_TO_CONST
            and selected not in STICK_NAME_TO_AXIS
        ):
            messagebox.showwarning(
                "按鍵無效", "請從下拉選單選擇有效的手把按鍵。",
                parent=self.winfo_toplevel(),
            )
            return
        bindings = list(self._profiles.get_bindings(self.controller_index))
        keys = [b["key"] for b in bindings]
        if self._captured_key in keys:
            bindings[keys.index(self._captured_key)]["button"] = selected
        else:
            bindings.append({"key": self._captured_key, "button": selected})
        self._profiles.set_bindings(self.controller_index, bindings)
        self._on_bindings_changed()
        self._captured_key = None
        self._reset_capture_btn()
        self._refresh_kb_bindings()

    def _delete_kb_binding(self, index: int) -> None:
        bindings = list(self._profiles.get_bindings(self.controller_index))
        if 0 <= index < len(bindings):
            bindings.pop(index)
            self._profiles.set_bindings(self.controller_index, bindings)
            self._on_bindings_changed()
            self._refresh_kb_bindings()

    # ── 實體手把綁定 CRUD ─────────────────────────────────────────────

    def _add_phys_binding(self) -> None:
        phys_code = self._phys_src_combo.get()
        virt_btn = self._phys_btn_combo.get()
        if not phys_code or not virt_btn or virt_btn not in BUTTON_NAME_TO_CONST:
            messagebox.showwarning(
                "設定無效", "請選擇有效的實體按鍵與虛擬按鍵。",
                parent=self.winfo_toplevel(),
            )
            return
        bindings = list(
            self._profiles.get_physical_bindings(self.controller_index)
        )
        codes = [b["physical_button"] for b in bindings]
        if phys_code in codes:
            bindings[codes.index(phys_code)]["button"] = virt_btn
        else:
            bindings.append({"physical_button": phys_code, "button": virt_btn})
        self._profiles.set_physical_bindings(self.controller_index, bindings)
        self._on_bindings_changed()
        self._refresh_phys_bindings()

    def _delete_phys_binding(self, index: int) -> None:
        bindings = list(
            self._profiles.get_physical_bindings(self.controller_index)
        )
        if 0 <= index < len(bindings):
            bindings.pop(index)
            self._profiles.set_physical_bindings(self.controller_index, bindings)
            self._on_bindings_changed()
            self._refresh_phys_bindings()

    def refresh_all(self) -> None:
        """外部強制刷新兩個子分頁的清單。"""
        self._refresh_kb_bindings()
        self._refresh_phys_bindings()

