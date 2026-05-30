"""
主視窗 (AppWindow) - Phase 5：自動化與巨集擴展

架構：
  AppWindow (CTk)
  ├── 側邊欄 (CTkFrame)
  │     ├── 啟動/停止模擬按鈕
  │     └── HidHide 裝置屏蔽區塊（開關 + 管理按鈕）
  └── 內容區 (CTkTabview)
        ├── 控制器 1 / 控制器 2 (ControllerTab)
        │     ├── "鍵盤映射" 子分頁
        │     └── "實體手把映射" 子分頁
        └── 自動化 (AutomationTab)
              ├── 載入 JSON 腳本
              ├── 動作清單顯示
              └── 播放 / 暫停 / 停止控制

執行緒安全：
  - keyboard.hook() 和 PhysicalGamepadListener._run() 皆在各自的背景執行緒。
  - MacroEngine 在獨立執行緒執行，透過 on_progress/on_finished/on_error 回呼 GUI。
  - 所有跨執行緒 UI 更新透過 widget.after(0, fn) 排程至主執行緒。
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Callable

import customtkinter as ctk
import keyboard
from automation.macro_engine import MacroAction, MacroEngine, MacroScript
from core.constants import (
    BUTTON_NAME_TO_CONST,
    BUTTON_NAMES,
    PHYSICAL_BUTTON_CODES,
    PHYSICAL_BUTTON_DISPLAY,
    PHYSICAL_DISPLAY_TO_CODE,
    STICK_NAME_TO_AXIS,
)
from core.gamepad_manager import GamepadManager
from core.hotkey_spec import (
    PAD_COMBO_NONE_LABEL,
    format_hotkey_display,
    is_pad_hotkey,
    normalize_hotkey_spec,
    parse_pad_code,
)
from core.hotkey_manager import HotkeyManager
from core.mapper import ButtonBinding, InputMapper, StickBinding
from core.physical_gamepad import (
    XINPUT_AVAILABLE,
    PhysicalEvent,
    PhysicalGamepadListener,
)
from core.gamepad_preset_manager import GamepadPresetManager
from core.profile_manager import ProfileManager, FOLLOW_SLOT_COUNT
from ui.follow_slot_panel import FollowSlotPanel
from ui.home_tab import build_home_tab
from vision.shared_minimap_grab import SharedMinimapGrabber, capture_regions_equal
from ui.macro_editor import MacroEditorPanel

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

CONTROLLER_COUNT = 2
WINDOW_WIDTH = 1180
WINDOW_HEIGHT = 820
SIDEBAR_WIDTH = 230

# ── 全局字體與次要文字色（與 AppWindow.__init__ self.font_* 對齊）──────────────
FONT_H1 = ("Microsoft JhengHei", 24, "bold")    # 左側軟體大標題
FONT_H2 = ("Microsoft JhengHei", 18, "bold")   # 區塊標題、啟動按鈕、重要狀態
FONT_BODY = ("Microsoft JhengHei", 14)         # 一般按鈕、Tab、選項
FONT_SM = ("Microsoft JhengHei", 12)            # 提示、副標
FONT_MONO = ("Consolas", 13)                     # 狀態數據、快捷鍵、等寬
FONT_TITLE = FONT_H2                             # 向後相容舊名（區塊標題）
HINT_GRAY = "#A0A0A0"                            # 次要提示文字


# ──────────────────────────────────────────────────────────────────────────────
# ControllerTab（含鍵盤映射 + 實體手把映射兩個子分頁）
# ──────────────────────────────────────────────────────────────────────────────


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
        self._capture_hook = None
        self._capture_in_progress = False
        self._captured_key = None
        self.after(0, self._reset_capture_btn)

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


# ──────────────────────────────────────────────────────────────────────────────
# MacroSlotWidget（單一巨集執行槽位）
# ──────────────────────────────────────────────────────────────────────────────


class MacroSlotWidget(ctk.CTkFrame):
    """
    單一巨集執行槽位 UI 元件。

    每個槽位擁有獨立的 MacroEngine 實例，互相不干擾，
    可同時在不同（或相同）虛擬控制器上執行不同腳本。

    生命週期：
      - activate(manager)  → 模擬啟動後，建立引擎並自動套用暫存腳本
      - deactivate()       → 模擬停止後，停止引擎並清除引用
    """

    _TYPE_COLORS: dict[str, tuple[str, str]] = {
        "button_press":   ("#1a5c38", "#1a4d30"),
        "button_hold":    ("#1a4060", "#0e2a45"),
        "button_release": ("gray35", "gray28"),
        "joystick":       ("#4a2a7a", "#321a55"),
        "trigger":        ("#5a3a10", "#3a2508"),
        "wait":           ("gray22", "gray18"),
    }
    _TYPE_LABELS: dict[str, str] = {
        "button_press":   "按壓",
        "button_hold":    "按住",
        "button_release": "放開",
        "joystick":       "搖桿",
        "trigger":        "板機",
        "wait":           "等待",
    }

    def __init__(
        self,
        parent,
        slot_index: int,
        controller_count: int,
        on_remove: Callable[[MacroSlotWidget], None],
        on_hotkey_capture_start: Callable[[], None] | None = None,
        on_hotkey_capture_end: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent, corner_radius=10, fg_color=("gray88", "gray20"))
        self._slot_index = slot_index
        self._controller_count = controller_count
        self._on_remove = on_remove
        self._on_hotkey_capture_start = on_hotkey_capture_start
        self._on_hotkey_capture_end = on_hotkey_capture_end

        self._engine: MacroEngine | None = None
        self._manager: GamepadManager | None = None
        self._script_path: str | None = None   # 已選取的腳本路徑（跨模擬啟停保留）
        self._script: MacroScript | None = None

        # 熱鍵捕獲狀態
        self._hotkey_str: str | None = None
        self._hk_capture_active: bool = False
        self._hk_capture_hook: Callable | None = None
        self._hk_hook_fired: list[bool] = [False]
        self._hk_pad_combo_suppress: bool = False

        # 外部回呼
        self.on_hotkey_changed: Callable[[str | None], None] | None = None
        # 腳本路徑變更時通知 AppWindow 存檔（None = 取消選取）
        self.on_script_path_changed: Callable[[str | None], None] | None = None

        self._build_ui()

    # ── UI 建構 ──────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)

        # ── 標題列 ──────────────────────────────────────────────────
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 2))
        header.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header,
            text=f" #{self._slot_index + 1} ",
            font=FONT_MONO,
            fg_color=("gray55", "gray38"),
            corner_radius=4,
            text_color="white",
        ).grid(row=0, column=0, padx=(0, 8))

        self._name_label = ctk.CTkLabel(
            header,
            text="尚未載入腳本…",
            font=FONT_SM,
            text_color=HINT_GRAY,
            anchor="w",
        )
        self._name_label.grid(row=0, column=1, sticky="ew")

        # 移除按鈕
        ctk.CTkButton(
            header,
            text="✕",
            width=26, height=26,
            fg_color="transparent",
            hover_color=("gray70", "gray32"),
            text_color=("gray45", "gray60"),
            font=FONT_TITLE,
            command=lambda: self._on_remove(self),
        ).grid(row=0, column=2, padx=(8, 0))

        # ── 控制列 ──────────────────────────────────────────────────
        ctrl_row = ctk.CTkFrame(self, fg_color="transparent")
        ctrl_row.grid(row=1, column=0, sticky="ew", padx=10, pady=(6, 8))

        ctk.CTkButton(
            ctrl_row, text="載入 JSON", width=88, height=28,
            font=FONT_BODY,
            command=self._on_load,
        ).pack(side="left", padx=(0, 10))

        ctk.CTkLabel(
            ctrl_row, text="執行在：",
            font=FONT_SM, text_color=HINT_GRAY,
        ).pack(side="left")

        ctrl_options = [f"控制器 {i + 1}" for i in range(self._controller_count)]
        self._ctrl_combo = ctk.CTkComboBox(
            ctrl_row,
            values=ctrl_options,
            width=100, height=28,
            font=FONT_BODY,
            state="readonly",
        )
        self._ctrl_combo.set(ctrl_options[0])
        self._ctrl_combo.pack(side="left", padx=(0, 12))

        self._status_label = ctk.CTkLabel(
            ctrl_row,
            text="● 停止",
            font=FONT_BODY,
            text_color=HINT_GRAY,
        )
        self._status_label.pack(side="left", padx=(0, 8))

        self._progress_label = ctk.CTkLabel(
            ctrl_row,
            text="",
            font=FONT_MONO,
            text_color=HINT_GRAY,
            width=46,
            anchor="w",
        )
        self._progress_label.pack(side="left")

        # ── 進度條 ──────────────────────────────────────────────────
        self._progress_bar = ctk.CTkProgressBar(self, height=6)
        self._progress_bar.set(0)
        self._progress_bar.grid(row=2, column=0, sticky="ew", padx=10, pady=(2, 4))

        # ── 熱鍵列 ──────────────────────────────────────────────────
        hk_row = ctk.CTkFrame(self, fg_color="transparent")
        hk_row.grid(row=3, column=0, sticky="ew", padx=10, pady=(0, 2))

        ctk.CTkLabel(
            hk_row, text="熱鍵：",
            font=FONT_SM, text_color=HINT_GRAY,
        ).pack(side="left", padx=(0, 4))

        self._hk_set_btn = ctk.CTkButton(
            hk_row, text="點擊設定", width=90, height=24,
            font=FONT_BODY,
            fg_color="transparent", border_width=1,
            command=self._start_hk_capture,
        )
        self._hk_set_btn.pack(side="left", padx=(0, 4))

        self._hk_badge = ctk.CTkLabel(
            hk_row, text="",
            font=FONT_MONO,
            fg_color=("gray55", "gray38"), corner_radius=4,
            text_color="white",
        )
        self._hk_badge.pack_forget()

        self._hk_clear_btn = ctk.CTkButton(
            hk_row, text="✕", width=22, height=22,
            fg_color="transparent",
            hover_color=("gray70", "gray32"),
            text_color=("gray45", "gray60"),
            font=FONT_TITLE,
            command=self._clear_hotkey,
        )
        self._hk_clear_btn.pack_forget()

        # 說明文字
        self._hk_hint = ctk.CTkLabel(
            hk_row, text="（啟動模擬後觸發）",
            font=FONT_BODY, text_color="gray45",
        )
        self._hk_hint.pack(side="left", padx=(8, 0))

        _macro_pad_vals = [PAD_COMBO_NONE_LABEL] + list(PHYSICAL_BUTTON_DISPLAY.values())
        self._hk_pad_combo = ctk.CTkComboBox(
            hk_row,
            values=_macro_pad_vals,
            width=260,
            height=24,
            font=FONT_BODY,
            state="readonly" if XINPUT_AVAILABLE else "disabled",
            command=self._on_hk_pad_combo_change,
        )
        self._hk_pad_combo.set(PAD_COMBO_NONE_LABEL)
        self._hk_pad_combo.pack(side="left", padx=(8, 0))

        # ── 操作按鈕列 ──────────────────────────────────────────────
        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.grid(row=4, column=0, sticky="e", padx=10, pady=(0, 8))

        self._play_btn = ctk.CTkButton(
            btn_row, text="▶  播放", width=88, height=28,
            font=FONT_TITLE,
            command=self._on_play,
            state="disabled",
        )
        self._play_btn.pack(side="left", padx=(0, 4))

        self._pause_btn = ctk.CTkButton(
            btn_row, text="⏸  暫停", width=78, height=28,
            fg_color="transparent", border_width=1,
            command=self._on_pause,
            state="disabled",
        )
        self._pause_btn.pack(side="left", padx=(0, 4))

        self._stop_btn = ctk.CTkButton(
            btn_row, text="⏹  停止", width=78, height=28,
            fg_color="transparent", border_width=1,
            command=self._on_stop,
            state="disabled",
        )
        self._stop_btn.pack(side="left")

    # ── 生命週期 ─────────────────────────────────────────────────────────

    def activate(self, manager: GamepadManager) -> None:
        """模擬啟動後呼叫：建立 MacroEngine，並自動套用暫存腳本路徑。"""
        self._manager = manager
        self._engine = MacroEngine(manager)
        self._engine.on_progress = self._on_engine_progress
        self._engine.on_finished = self._on_engine_finished
        self._engine.on_error    = self._on_engine_error

        if self._script_path:
            try:
                self._engine.load_script(self._script_path)
                self._script = self._engine.script
            except Exception:
                pass

        self._refresh_ui()

    def deactivate(self) -> None:
        """模擬停止後呼叫：停止引擎，清除引用。"""
        if self._engine and self._engine.is_running:
            self._engine.stop()
        self._engine = None
        self._manager = None
        self._refresh_ui()

    def update_slot_number(self, new_index: int) -> None:
        """槽位移除後重新編號（更新 badge）。"""
        self._slot_index = new_index

    # ── 熱鍵公開介面 ─────────────────────────────────────────────────────

    def get_hotkey(self) -> str | None:
        """回傳目前設定的熱鍵字串（None 表示未設定）。"""
        return self._hotkey_str

    def set_hotkey_display(self, key_str: str | None) -> None:
        """由外部設定熱鍵字串並更新 UI（不觸發 on_hotkey_changed 回呼）。"""
        if key_str:
            n = normalize_hotkey_spec(key_str)
            self._hotkey_str = n if n else None
        else:
            self._hotkey_str = None
        self._update_hk_ui()

    def toggle(self) -> None:
        """熱鍵觸發：執行中→停止，停止→播放。由 AppWindow 排程至主執行緒呼叫。"""
        if self._engine is None:
            return
        if self._engine.is_running:
            self._engine.stop()
            self._refresh_ui()
        else:
            self._on_play()

    # ── 熱鍵捕獲 ─────────────────────────────────────────────────────────

    def _start_hk_capture(self) -> None:
        if self._hk_capture_active:
            return
        self._hk_capture_active = True
        self._hk_hook_fired[0] = False

        self._hk_set_btn.configure(
            text="按任意鍵…（取消點此）",
            fg_color=("#C87020", "#7A4400"),
            hover_color=("#A85E10", "#5A3200"),
            command=self._cancel_hk_capture,
            width=145,
        )
        self._hk_badge.pack_forget()
        self._hk_clear_btn.pack_forget()

        if self._on_hotkey_capture_start:
            self._on_hotkey_capture_start()

        def _one_shot(event: keyboard.KeyboardEvent) -> None:
            if event.event_type == keyboard.KEY_DOWN and not self._hk_hook_fired[0]:
                self._hk_hook_fired[0] = True
                captured = event.name
                self.after(0, lambda k=captured: self._finalize_hk_capture(k))

        self._hk_capture_hook = keyboard.hook(_one_shot, suppress=False)

    def _finalize_hk_capture(self, key: str) -> None:
        if self._hk_capture_hook is not None:
            try:
                keyboard.unhook(self._hk_capture_hook)
            except Exception:
                pass
            self._hk_capture_hook = None

        self._hk_capture_active = False
        self._hotkey_str = key.lower().strip()
        self._update_hk_ui()

        if self._on_hotkey_capture_end:
            self._on_hotkey_capture_end()
        if self.on_hotkey_changed:
            self.on_hotkey_changed(self._hotkey_str)

    def _cancel_hk_capture(self) -> None:
        if self._hk_capture_hook is not None:
            try:
                keyboard.unhook(self._hk_capture_hook)
            except Exception:
                pass
            self._hk_capture_hook = None
        self._hk_capture_active = False
        self._update_hk_ui()

        if self._on_hotkey_capture_end:
            self._on_hotkey_capture_end()

    def _clear_hotkey(self) -> None:
        self._hotkey_str = None
        self._update_hk_ui()
        if self.on_hotkey_changed:
            self.on_hotkey_changed(None)

    def _sync_hk_pad_combo(self) -> None:
        if not hasattr(self, "_hk_pad_combo"):
            return
        self._hk_pad_combo_suppress = True
        try:
            k = self._hotkey_str
            if k and is_pad_hotkey(k):
                code = parse_pad_code(k)
                disp = PHYSICAL_BUTTON_DISPLAY.get(code or "", PAD_COMBO_NONE_LABEL)
                self._hk_pad_combo.set(disp)
            else:
                self._hk_pad_combo.set(PAD_COMBO_NONE_LABEL)
        finally:
            self._hk_pad_combo_suppress = False

    def _on_hk_pad_combo_change(self, choice: str) -> None:
        if self._hk_pad_combo_suppress:
            return
        if choice == PAD_COMBO_NONE_LABEL:
            if self._hotkey_str and is_pad_hotkey(self._hotkey_str):
                self._clear_hotkey()
            return
        code = PHYSICAL_DISPLAY_TO_CODE.get(choice)
        if not code:
            return
        spec = normalize_hotkey_spec(f"pad:{code}")
        self._hotkey_str = spec
        self._update_hk_ui()
        if self.on_hotkey_changed:
            self.on_hotkey_changed(spec)

    def _update_hk_ui(self) -> None:
        """根據 _hotkey_str 刷新熱鍵列的顯示狀態。"""
        if not hasattr(self, "_hk_set_btn"):
            return
        if self._hotkey_str:
            self._hk_set_btn.configure(
                text="重新設定",
                fg_color="transparent", border_width=1,
                hover_color=("gray70", "gray32"),
                command=self._start_hk_capture,
                width=72,
            )
            disp = format_hotkey_display(self._hotkey_str)
            self._hk_badge.configure(text=f"  {disp}  ")
            self._hk_badge.pack(side="left", padx=(0, 4))
            self._hk_clear_btn.pack(side="left", padx=(0, 4))
        else:
            self._hk_set_btn.configure(
                text="點擊設定",
                fg_color="transparent", border_width=1,
                hover_color=("gray70", "gray32"),
                command=self._start_hk_capture,
                width=72,
            )
            self._hk_badge.pack_forget()
            self._hk_clear_btn.pack_forget()
        self._sync_hk_pad_combo()

    def load_path(self, path: str) -> None:
        """
        外部呼叫：從指定路徑設定腳本（初始化還原用，不觸發 on_script_path_changed）。
        若引擎已啟動則立即載入；否則預覽並暫存路徑。
        """
        from pathlib import Path as _Path
        if not _Path(path).exists():
            self._name_label.configure(
                text=f"⚠ 找不到：{_Path(path).name}",
                text_color=("#CC8800", "#FFCC44"),
            )
            return

        self._script_path = path
        if self._engine is None:
            self._preview_script(path)
        else:
            try:
                self._engine.load_script(path)
                self._script = self._engine.script
            except Exception:
                self._name_label.configure(
                    text=f"⚠ 載入失敗：{_Path(path).name}",
                    text_color=("#CC8800", "#FFCC44"),
                )
                self._script_path = None
                return
        self._refresh_ui()

    # ── 腳本載入 ─────────────────────────────────────────────────────────

    def _on_load(self) -> None:
        path = filedialog.askopenfilename(
            title="選擇巨集腳本",
            filetypes=[("JSON 腳本", "*.json"), ("所有檔案", "*.*")],
            initialdir="macros",
            parent=self.winfo_toplevel(),
        )
        if not path:
            return

        if self._engine is None:
            self._script_path = path
            self._preview_script(path)
        else:
            try:
                self._engine.load_script(path)
                self._script = self._engine.script
            except Exception as e:
                messagebox.showerror("腳本載入失敗", str(e), parent=self.winfo_toplevel())
                return
            self._script_path = path

        self._refresh_ui()

        if self.on_script_path_changed:
            self.on_script_path_changed(path)

    def _preview_script(self, path: str) -> None:
        """不依賴 MacroEngine，直接解析 JSON 以便顯示預覽資訊。"""
        import json as _json
        from pathlib import Path as _Path

        try:
            with _Path(path).open(encoding="utf-8") as f:
                data = _json.load(f)
            actions_raw = data.get("actions", [])
            actions = [
                MacroAction(
                    type=a.get("type", "wait"),
                    button=a.get("button"),
                    stick=str(a.get("stick", "left")),
                    x=float(a.get("x", 0.0)),
                    y=float(a.get("y", 0.0)),
                    value=int(a.get("value", 0)),
                    duration_ms=int(a.get("duration_ms", 0)),
                )
                for a in actions_raw if isinstance(a, dict)
            ]
            self._script = MacroScript(
                name=str(data.get("name", "未命名腳本")),
                controller=int(data.get("controller", 0)),
                loop=bool(data.get("loop", False)),
                actions=actions,
            )
        except Exception as e:
            messagebox.showerror("腳本預覽失敗", str(e), parent=self.winfo_toplevel())

    # ── 播放控制 ─────────────────────────────────────────────────────────

    def _on_play(self) -> None:
        if self._engine is None:
            return
        if self._engine.is_running and self._engine.is_paused:
            self._engine.resume()
            self._refresh_ui()
            return
        # 從下拉選單解析目標控制器（0-based）
        try:
            ctrl_override = int(self._ctrl_combo.get().split()[-1]) - 1
        except Exception:
            ctrl_override = 0
        try:
            self._engine.start(controller_override=ctrl_override)
            self._refresh_ui()
        except RuntimeError as e:
            messagebox.showerror("啟動失敗", str(e), parent=self.winfo_toplevel())

    def _on_pause(self) -> None:
        if self._engine:
            self._engine.pause()
            self._refresh_ui()

    def _on_stop(self) -> None:
        if self._engine:
            self._engine.stop()
            self._refresh_ui()

    # ── UI 刷新 ──────────────────────────────────────────────────────────

    def _refresh_ui(self) -> None:
        """根據引擎狀態刷新所有控件的顯示與可用性。"""
        engine = self._engine
        has_script = self._script is not None
        is_sim_on = engine is not None

        # 腳本名稱
        if has_script:
            s = self._script
            loop_mark = " ↻" if s.loop else ""
            self._name_label.configure(
                text=f"{s.name}{loop_mark}  ({len(s.actions)} 個動作)",
                text_color="white",
            )
        else:
            self._name_label.configure(text="尚未載入腳本…", text_color=HINT_GRAY)

        if not is_sim_on:
            self._status_label.configure(text="⚠ 模擬未啟動", text_color=("#BB8800", "#FFCC44"))
            self._play_btn.configure(state="disabled", text="▶  播放",
                                     fg_color=("gray75", "gray30"), hover_color=("gray65", "gray38"))
            self._pause_btn.configure(state="disabled")
            self._stop_btn.configure(state="disabled")
            self._progress_bar.set(0)
            self._progress_label.configure(text="")
            return

        if not has_script:
            self._status_label.configure(text="● 停止", text_color=HINT_GRAY)
            self._play_btn.configure(state="disabled", text="▶  播放",
                                     fg_color=("gray75", "gray30"), hover_color=("gray65", "gray38"))
            self._pause_btn.configure(state="disabled")
            self._stop_btn.configure(state="disabled")
            self._progress_bar.set(0)
            self._progress_label.configure(text="")
            return

        if engine.is_running:
            if engine.is_paused:
                self._status_label.configure(text="⏸ 暫停中", text_color=("#CC8800", "#FFBB33"))
                self._play_btn.configure(
                    text="▶  繼續", state="normal",
                    fg_color=("#1a6644", "#134d33"),
                    hover_color=("#22884e", "#1a6644"),
                )
            else:
                self._status_label.configure(text="▶ 執行中", text_color=("#1E9E40", "#33DD66"))
                self._play_btn.configure(
                    text="▶  播放", state="disabled",
                    fg_color=("gray75", "gray30"), hover_color=("gray65", "gray38"),
                )
            self._pause_btn.configure(state="normal")
            self._stop_btn.configure(state="normal")
        else:
            self._status_label.configure(text="● 停止", text_color=HINT_GRAY)
            self._play_btn.configure(
                text="▶  播放", state="normal",
                fg_color=("#3B8ED0", "#1F6AA5"),
                hover_color=("#36719F", "#144870"),
            )
            self._pause_btn.configure(state="disabled")
            self._stop_btn.configure(state="disabled")
            self._progress_bar.set(0)
            self._progress_label.configure(text="")

    # ── MacroEngine 回呼（背景執行緒 → 主執行緒）────────────────────────────

    def _on_engine_progress(self, current: int, total: int) -> None:
        self.after(0, lambda c=current, t=total: self._do_progress(c, t))

    def _do_progress(self, current: int, total: int) -> None:
        frac = (current + 1) / total if total > 0 else 0
        self._progress_bar.set(frac)
        self._progress_label.configure(text=f"{current + 1}/{total}")

    def _on_engine_finished(self) -> None:
        self.after(0, self._do_finished)

    def _do_finished(self) -> None:
        self._progress_bar.set(1.0)
        self._progress_label.configure(text="完畢")
        self._status_label.configure(text="✓ 完畢", text_color=("#1E9E40", "#33DD66"))
        self._play_btn.configure(
            text="▶  播放", state="normal",
            fg_color=("#3B8ED0", "#1F6AA5"),
            hover_color=("#36719F", "#144870"),
        )
        self._pause_btn.configure(state="disabled")
        self._stop_btn.configure(state="disabled")

    def _on_engine_error(self, message: str) -> None:
        self.after(0, lambda m=message: self._do_error(m))

    def _do_error(self, message: str) -> None:
        self._refresh_ui()
        messagebox.showerror("巨集執行錯誤", message, parent=self.winfo_toplevel())


# ──────────────────────────────────────────────────────────────────────────────
# AppWindow
# ──────────────────────────────────────────────────────────────────────────────


class AppWindow(ctk.CTk):
    """
    應用程式主視窗。

    整合：
      - GamepadManager          (虛擬 Xbox 360 手把，延遲初始化)
      - InputMapper             (鍵盤 + 實體手把映射)
      - PhysicalGamepadListener (實體手把事件監聽)
      - ProfileManager          (設定讀寫 config/profiles.json)
    """

    def __init__(self) -> None:
        super().__init__()
        self.title("Auto_POE2 1.0 — Virtual Gamepad Simulator")
        self.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        self.minsize(880, 600)

        self._manager: GamepadManager | None = None
        self._mapper: InputMapper | None = None
        self._physical_listener: PhysicalGamepadListener | None = None
        self._macro_slots: list[MacroSlotWidget] = []
        self._is_running: bool = False

        # 自動跟隨面板（_build_follow_tab 建立後填入）
        self._follow_panels: list[FollowSlotPanel] = []
        self._follow_inner_tabview: ctk.CTkTabview | None = None
        self._follow_shared_grabber: SharedMinimapGrabber | None = None

        self._profiles = ProfileManager()
        self._profiles.load()

        self._hotkey_manager = HotkeyManager()

        # 全局停止熱鍵捕獲狀態
        self._global_stop_key: str | None = None
        self._gs_capture_active: bool = False
        self._gs_capture_hook: Callable | None = None
        self._gs_hook_fired: list[bool] = [False]

        self._physical_route_hotkey: str | None = None
        self._pr_capture_active: bool = False
        self._pr_capture_hook: Callable | None = None
        self._pr_hook_fired: list[bool] = [False]

        self._physical_dual_sync_hotkey: str | None = None
        self._pds_capture_active: bool = False
        self._pds_capture_hook: Callable | None = None
        self._pds_hook_fired: list[bool] = [False]

        # 在 ViGEm 初始化前先掃描實體手把槽位（ViGEm 會佔用低編號槽位）
        self._physical_slots_pre_vgem: list[int] = (
            PhysicalGamepadListener.scan_connected_controllers()
            if XINPUT_AVAILABLE else []
        )

        # ── 全局字體規範（供 _build_* 與子元件一致使用）──
        self.font_h1 = FONT_H1
        self.font_h2 = FONT_H2
        self.font_body = FONT_BODY
        self.font_sm = FONT_SM
        self.font_mono = FONT_MONO
        self.font_title = self.font_h2  # 向後相容

        self._build_layout()
        self._rescan_physical()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── 佈局建構 ──────────────────────────────────────────────────────

    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._build_sidebar().grid(
            row=0, column=0, sticky="nsew", padx=(12, 6), pady=12
        )
        self._build_content().grid(
            row=0, column=1, sticky="nsew", padx=(6, 12), pady=12
        )

    def _build_sidebar(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, width=SIDEBAR_WIDTH, corner_radius=12)
        frame.grid_propagate(False)
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(15, weight=1)

        # 標題
        ctk.CTkLabel(
            frame, text="Auto_POE2 1.0",
            font=FONT_H1, anchor="w",
        ).grid(row=0, column=0, padx=16, pady=(22, 2), sticky="w")
        ctk.CTkLabel(
            frame, text="Virtual Gamepad Simulator",
            font=FONT_SM, text_color=HINT_GRAY, anchor="w",
        ).grid(row=1, column=0, padx=16, pady=(0, 10), sticky="w")

        ctk.CTkFrame(frame, height=1, fg_color="gray30").grid(
            row=2, column=0, sticky="ew", padx=14, pady=4
        )

        # 模擬狀態
        status_row = ctk.CTkFrame(frame, fg_color="transparent")
        status_row.grid(row=3, column=0, padx=14, pady=(12, 4), sticky="w")
        ctk.CTkLabel(status_row, text="狀態 ", font=FONT_BODY).pack(side="left")
        self._status_dot = ctk.CTkLabel(
            status_row, text="●", font=FONT_BODY,
            text_color="#FF5555",
        )
        self._status_dot.pack(side="left")
        self._status_label = ctk.CTkLabel(
            status_row, text=" 已停止",
            font=FONT_H2,
            text_color="#FF5555",
        )
        self._status_label.pack(side="left")

        # 啟動/停止按鈕
        self._start_btn = ctk.CTkButton(
            frame, text="▶  啟動模擬",
            font=FONT_H2,
            height=52, corner_radius=10,
            command=self._toggle_simulation,
        )
        self._start_btn.grid(row=4, column=0, padx=14, pady=(6, 2), sticky="ew")
        self._btn_default_fg = self._start_btn.cget("fg_color")
        self._btn_default_hover = self._start_btn.cget("hover_color")

        ctk.CTkLabel(
            frame, text="管理 2 個虛擬 Xbox 360 手把",
            font=FONT_SM, text_color=HINT_GRAY,
        ).grid(row=5, column=0, padx=14, pady=(2, 10), sticky="w")

        # ── 實體手把偵測區塊 ──────────────────────────────────────────
        ctk.CTkFrame(frame, height=1, fg_color="gray30").grid(
            row=6, column=0, sticky="ew", padx=14, pady=2
        )
        phys_row = ctk.CTkFrame(frame, fg_color="transparent")
        phys_row.grid(row=7, column=0, padx=14, pady=(8, 2), sticky="ew")
        phys_row.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            phys_row, text="實體手把",
            font=FONT_TITLE, anchor="w",
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            phys_row, text="重新偵測", width=72, height=24,
            font=FONT_BODY,
            command=self._do_rescan,
        ).grid(row=0, column=1, sticky="e")

        self._phys_status_label = ctk.CTkLabel(
            frame, text="正在偵測…",
            font=FONT_SM, text_color=HINT_GRAY, anchor="w",
        )
        self._phys_status_label.grid(row=8, column=0, padx=14, pady=(0, 6), sticky="w")

        ctk.CTkFrame(frame, height=1, fg_color="gray30").grid(
            row=9, column=0, sticky="ew", padx=14, pady=(8, 4)
        )
        ctk.CTkLabel(
            frame,
            text="設定檔 profiles.json",
            font=FONT_TITLE,
            anchor="w",
        ).grid(row=10, column=0, padx=14, pady=(4, 2), sticky="w")
        ctk.CTkLabel(
            frame,
            text="實體手把「自訂預設」另存於 config/gamepad_presets/",
            font=FONT_SM,
            text_color=HINT_GRAY,
            anchor="w",
            wraplength=SIDEBAR_WIDTH - 28,
            justify="left",
        ).grid(row=11, column=0, padx=14, pady=(0, 6), sticky="w")

        ctk.CTkButton(
            frame,
            text="儲存所有設定",
            font=FONT_BODY,
            height=30,
            command=self._save_all_profile_settings,
        ).grid(row=12, column=0, padx=14, pady=(0, 4), sticky="ew")
        ctk.CTkButton(
            frame,
            text="重新載入設定檔",
            font=FONT_BODY,
            height=30,
            fg_color="transparent",
            border_width=1,
            border_color=("gray60", "gray45"),
            text_color=("gray30", "gray75"),
            hover_color=("gray85", "gray25"),
            command=self._reload_profile_from_disk,
        ).grid(row=13, column=0, padx=14, pady=(0, 4), sticky="ew")

        ex_row = ctk.CTkFrame(frame, fg_color="transparent")
        ex_row.grid(row=14, column=0, padx=14, pady=(0, 8), sticky="ew")
        ex_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            ex_row,
            text="匯出…",
            font=FONT_SM,
            height=26,
            width=88,
            fg_color="transparent",
            border_width=1,
            border_color=("gray60", "gray45"),
            command=self._export_profile_json,
        ).grid(row=0, column=0, padx=(0, 4), sticky="ew")
        ctk.CTkButton(
            ex_row,
            text="匯入…",
            font=FONT_SM,
            height=26,
            width=88,
            fg_color="transparent",
            border_width=1,
            border_color=("gray60", "gray45"),
            command=self._import_profile_json,
        ).grid(row=0, column=1, padx=(4, 0), sticky="ew")

        return frame

    def _build_content(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, corner_radius=12)
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)

        tab_view = ctk.CTkTabview(frame, corner_radius=8)
        tab_view.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)

        # ── 主頁（預設第一個分頁）────────────────────────────────────
        tab_view.add("主頁")
        home_parent = tab_view.tab("主頁")
        build_home_tab(home_parent)

        self._controller_tabs: list[ControllerTab] = []
        for i in range(CONTROLLER_COUNT):
            label = f"控制器 {i + 1}"
            tab_view.add(label)
            tab = ControllerTab(
                parent=tab_view.tab(label),
                controller_index=i,
                profile_manager=self._profiles,
                on_bindings_changed=self._on_bindings_changed,
                on_capture_start=self._on_capture_start,
                on_capture_end=self._on_capture_end,
            )
            tab.pack(fill="both", expand=True)
            self._controller_tabs.append(tab)

        # ── 巨集分頁 ────────────────────────────────────────────────
        tab_view.add("巨集")
        self._build_macro_tab(tab_view.tab("巨集"))

        # ── 巨集編輯分頁 ─────────────────────────────────────────────
        tab_view.add("巨集編輯")
        editor_parent = tab_view.tab("巨集編輯")
        editor_parent.grid_columnconfigure(0, weight=1)
        editor_parent.grid_rowconfigure(0, weight=1)
        self._macro_editor = MacroEditorPanel(
            parent=editor_parent,
            controller_count=CONTROLLER_COUNT,
        )
        self._macro_editor.grid(row=0, column=0, sticky="nsew")

        # ── 自動跟隨分頁 ─────────────────────────────────────────────
        tab_view.add("自動跟隨")
        self._build_follow_tab(tab_view.tab("自動跟隨"))

        return frame

    # ── 實體手把掃描 ──────────────────────────────────────────────────

    def _do_rescan(self) -> None:
        """手動觸發：重新掃描實體手把（只在模擬未執行時才更新紀錄）。"""
        if not self._is_running:
            self._physical_slots_pre_vgem = (
                PhysicalGamepadListener.scan_connected_controllers()
                if XINPUT_AVAILABLE else []
            )
        self._rescan_physical()

    def _rescan_physical(self) -> None:
        """掃描 XInput 槽位 0-3，更新側邊欄狀態標籤。"""
        if not XINPUT_AVAILABLE:
            self._phys_status_label.configure(
                text="XInput DLL 不可用", text_color=("#888888", "#AAAAAA")
            )
            return

        # 若 ViGEm 尚未啟動，直接掃描；已啟動則沿用啟動前的紀錄
        connected = (
            self._physical_slots_pre_vgem
            if self._physical_slots_pre_vgem
            else PhysicalGamepadListener.scan_connected_controllers()
        )
        if connected:
            slots_str = "、".join(f"槽位 {i}" for i in connected)
            self._phys_status_label.configure(
                text=f"已偵測：{slots_str}",
                text_color=("#1E8C38", "#33CC55"),
            )
        else:
            self._phys_status_label.configure(
                text="未偵測到 XInput 手把",
                text_color=("#CC6600", "#FF9933"),
            )

    # ── 模擬控制 ──────────────────────────────────────────────────────

    def _toggle_simulation(self) -> None:
        if self._is_running:
            self._stop_simulation()
        else:
            self._start_simulation()

    def _start_simulation(self) -> None:
        if self._manager is None:
            try:
                self._manager = GamepadManager(count=CONTROLLER_COUNT)
            except RuntimeError as e:
                messagebox.showerror("初始化失敗", str(e), parent=self)
                return

        if self._mapper is None:
            self._mapper = InputMapper(self._manager, bindings={})

        # 建立實體手把監聽器：使用 ViGEm 初始化前掃描到的槽位，
        # 避免 ViGEm 虛擬手把佔用低編號槽位後造成誤選
        phys_slot = (
            self._physical_slots_pre_vgem[0]
            if self._physical_slots_pre_vgem
            else 0
        )
        self._physical_listener = PhysicalGamepadListener(
            on_button_event=self._on_physical_button_chain,
            on_analog_event=self._mapper._on_physical_analog,
            gamepad_index=phys_slot,
        )
        self._mapper.set_physical_listener(self._physical_listener)

        self._reload_all_bindings()
        self._mapper.start()
        self._is_running = True
        self._update_virtual_slot_labels()
        self._update_status_ui()
        # 啟動所有巨集槽（建立各自的 MacroEngine）
        for slot in self._macro_slots:
            slot.activate(self._manager)
        # 註冊所有巨集熱鍵
        self._register_all_hotkeys()
        # 兩槽截圖區域相同時共用單一 mss 執行緒
        r0 = self._profiles.get_follow_settings(0).get("capture_region")
        r1 = self._profiles.get_follow_settings(1).get("capture_region")
        if capture_regions_equal(r0, r1) and r0 is not None:
            self._follow_shared_grabber = SharedMinimapGrabber(r0, fps=12.0)
        else:
            self._follow_shared_grabber = None
        for panel in self._follow_panels:
            panel.set_shared_grabber(self._follow_shared_grabber)
        # 通知各跟隨面板：模擬已啟動（建立 FollowController 並啟用按鈕）
        for panel in self._follow_panels:
            panel.on_simulation_start()

    def _stop_simulation(self) -> None:
        for tab in self._controller_tabs:
            if tab._capture_in_progress:
                tab.force_cancel_capture()

        # 先停止所有跟隨面板
        for panel in self._follow_panels:
            panel.on_simulation_stop()

        # 先停止所有巨集槽，再停止映射器
        for slot in self._macro_slots:
            slot.deactivate()
        # 取消所有熱鍵
        self._hotkey_manager.unregister_all()

        if self._mapper:
            self._mapper.set_physical_output_override(None)
            self._mapper.stop()
        if self._manager:
            for i in range(CONTROLLER_COUNT):
                try:
                    self._manager.reset_all(i)
                except Exception:
                    pass

        self._is_running = False
        self._update_virtual_slot_labels()
        self._update_status_ui()

    def _save_all_profile_settings(self) -> None:
        """將記憶體中設定（含跟隨 debounce）寫入 config/profiles.json。"""
        for panel in self._follow_panels:
            panel.flush_pending_save()
        self._profiles.save()
        messagebox.showinfo(
            "已儲存",
            f"已將所有設定寫入：\n{self._profiles.path}",
            parent=self,
        )

    def _reload_profile_from_disk(self) -> None:
        """從磁碟重新讀取 profiles.json 並套用至介面。"""
        try:
            self._profiles.reload_from_disk()
        except Exception as e:
            messagebox.showerror("載入失敗", str(e), parent=self)
            return
        self._apply_profile_to_open_windows()
        messagebox.showinfo(
            "已重新載入",
            "已從 profiles.json 更新介面。\n"
            "跟隨截圖區／參數若與執行中不符，請停止後再啟動模擬與跟隨。",
            parent=self,
        )

    def _export_profile_json(self) -> None:
        for panel in self._follow_panels:
            panel.flush_pending_save()
        path = filedialog.asksaveasfilename(
            title="匯出設定檔",
            defaultextension=".json",
            filetypes=[("JSON", "*.json"), ("所有檔案", "*.*")],
            initialfile="Auto_POE2_profiles_backup.json",
            parent=self,
        )
        if not path:
            return
        try:
            self._profiles.export_to_path(Path(path))
        except Exception as e:
            messagebox.showerror("匯出失敗", str(e), parent=self)
            return
        messagebox.showinfo("已匯出", path, parent=self)

    def _import_profile_json(self) -> None:
        if not messagebox.askyesno(
            "確認匯入",
            "將以選取的 JSON 覆寫主設定檔（profiles.json）。\n"
            "建議先使用「匯出」備份。是否繼續？",
            parent=self,
        ):
            return
        path = filedialog.askopenfilename(
            title="匯入設定檔",
            filetypes=[("JSON", "*.json"), ("所有檔案", "*.*")],
            parent=self,
        )
        if not path:
            return
        try:
            self._profiles.import_from_path(Path(path))
        except Exception as e:
            messagebox.showerror("匯入失敗", str(e), parent=self)
            return
        self._apply_profile_to_open_windows()
        messagebox.showinfo(
            "已匯入",
            "已覆寫 profiles.json 並更新介面。",
            parent=self,
        )

    @staticmethod
    def _restore_macro_slot_script(slot: MacroSlotWidget, path: str | None) -> None:
        if path and Path(path).exists():
            slot.load_path(path)
            return
        if slot._engine:
            try:
                slot._engine.stop()
            except Exception:
                pass
        slot._script_path = None
        slot._script = None
        slot._refresh_ui()

    def _apply_profile_to_open_windows(self) -> None:
        """設定檔已載入記憶體後，同步控制器／巨集／跟隨 UI 與執行中映射。"""
        for tab in self._controller_tabs:
            tab.refresh_all()

        saved_hk = self._profiles.get_macro_hotkeys()
        gs_key = saved_hk.get("global_stop")
        self._global_stop_key = (
            normalize_hotkey_spec(str(gs_key)) if gs_key else None
        )
        pr_key = saved_hk.get("physical_route_toggle")
        self._physical_route_hotkey = (
            normalize_hotkey_spec(str(pr_key)) if pr_key else None
        )
        pds_key = saved_hk.get("physical_dual_sync_toggle")
        self._physical_dual_sync_hotkey = (
            normalize_hotkey_spec(str(pds_key)) if pds_key else None
        )
        self._update_gs_ui()
        self._update_pr_ui()
        self._update_pds_ui()

        scripts = self._profiles.get_macro_scripts()
        for idx, slot in enumerate(self._macro_slots):
            sk = saved_hk.get(f"slot_{idx}")
            slot.set_hotkey_display(sk if sk else None)
            self._restore_macro_slot_script(slot, scripts.get(f"slot_{idx}"))

        for panel in self._follow_panels:
            panel.reload_ui_from_profile()

        if self._is_running and self._mapper:
            self._reload_all_bindings()
            self._hotkey_manager.unregister_all()
            self._register_all_hotkeys()
            for panel in self._follow_panels:
                panel.reregister_follow_hotkey_if_active()

    def _reload_all_bindings(self) -> None:
        """從 ProfileManager 整合所有鍵盤和實體手把映射，同步至 InputMapper。"""
        if self._mapper is None:
            return

        # 鍵盤映射（按鈕 + 搖桿方向分開處理）
        kb_bindings:    dict[str, ButtonBinding] = {}
        stick_bindings: dict[str, StickBinding]  = {}
        for ci in range(CONTROLLER_COUNT):
            for b in self._profiles.get_bindings(ci):
                key = b["key"]
                btn = b["button"]
                if btn in BUTTON_NAME_TO_CONST:
                    kb_bindings[key] = ButtonBinding(
                        controller_index=ci,
                        button=BUTTON_NAME_TO_CONST[btn],
                    )
                elif btn in STICK_NAME_TO_AXIS:
                    axis, direction = STICK_NAME_TO_AXIS[btn]
                    stick_bindings[key] = StickBinding(
                        controller_index=ci,
                        axis=axis,
                        direction=direction,
                    )
        self._mapper.reload_bindings(kb_bindings)
        self._mapper.reload_stick_bindings(stick_bindings)

        # 實體手把映射
        phys_bindings: dict[str, ButtonBinding] = {}
        for ci in range(CONTROLLER_COUNT):
            for b in self._profiles.get_physical_bindings(ci):
                code = b["physical_button"]
                btn = b["button"]
                if btn in BUTTON_NAME_TO_CONST:
                    phys_bindings[code] = ButtonBinding(
                        controller_index=ci,
                        button=BUTTON_NAME_TO_CONST[btn],
                    )
        self._mapper.reload_physical_bindings(phys_bindings)

    # ── 狀態 UI ───────────────────────────────────────────────────────

    def _update_virtual_slot_labels(self) -> None:
        """
        啟動/停止模擬後，偵測虛擬手把所佔用的 XInput Slot，
        將 Tab 標題更新為「虛擬手把 N  [Slot X]」，方便在 Windows 內區分。
        停止後恢復為「控制器 N」。
        """
        if not XINPUT_AVAILABLE:
            return

        if self._is_running:
            # 目前所有已連接槽位（虛擬 + 實體）
            all_slots = set(PhysicalGamepadListener.scan_connected_controllers())
            phys_set  = set(self._physical_slots_pre_vgem)
            # 新出現的槽位 = ViGEm 虛擬手把佔用的槽位
            virtual_slots = sorted(all_slots - phys_set)
        else:
            virtual_slots = []

        for i, tab in enumerate(self._controller_tabs):
            if virtual_slots and i < len(virtual_slots):
                slot = virtual_slots[i]
                new_label = f"虛擬手把 {i + 1}  [Slot {slot}]"
            else:
                new_label = f"控制器 {i + 1}"
            # CustomTkinter TabView 不直接支援重命名分頁；
            # 改用在 ControllerTab 頂部顯示標題 Label
            tab.update_slot_label(new_label)

    def _update_status_ui(self) -> None:
        if self._is_running:
            green = "#55FF55"
            self._status_dot.configure(text_color=green)
            self._status_label.configure(text=" 執行中", text_color=green)
            self._start_btn.configure(
                text="⏹  停止模擬",
                fg_color=("#992222", "#771A1A"),
                hover_color=("#BB2A2A", "#992020"),
            )
        else:
            red = "#FF5555"
            self._status_dot.configure(text_color=red)
            self._status_label.configure(text=" 已停止", text_color=red)
            self._start_btn.configure(
                text="▶  啟動模擬",
                fg_color=self._btn_default_fg,
                hover_color=self._btn_default_hover,
            )

    # ── Callbacks ─────────────────────────────────────────────────────

    def _on_bindings_changed(self) -> None:
        if self._is_running and self._mapper:
            self._reload_all_bindings()

    def _on_capture_start(self) -> None:
        if self._mapper:
            self._mapper.paused = True

    def _on_capture_end(self) -> None:
        if self._mapper:
            self._mapper.paused = False

    def _on_close(self) -> None:
        for panel in self._follow_panels:
            panel.flush_pending_save()
        self._stop_simulation()
        self.destroy()

    def _on_physical_button_chain(self, event: PhysicalEvent) -> None:
        """先分派手把熱鍵，再交給 InputMapper（未映射按鍵仍可觸發熱鍵）。"""
        if self._mapper is None:
            return
        self._hotkey_manager.dispatch_physical_button(
            event.code,
            event.value,
            lambda cb: self.after(0, cb),
        )
        self._mapper._on_physical_event(event)

    # ──────────────────────────────────────────────────────────────────────────
    # 熱鍵管理
    # ──────────────────────────────────────────────────────────────────────────

    def _register_all_hotkeys(self) -> None:
        """模擬啟動後，將所有設定好的熱鍵全部註冊至 HotkeyManager。"""
        # 全局停止
        if self._global_stop_key:
            self._hotkey_manager.register(
                self._global_stop_key,
                lambda: self.after(0, self._stop_all_macros),
            )
        if self._physical_route_hotkey:
            self._hotkey_manager.register(
                self._physical_route_hotkey,
                lambda: self.after(0, self._toggle_physical_virtual_route),
            )
        if self._physical_dual_sync_hotkey:
            self._hotkey_manager.register(
                self._physical_dual_sync_hotkey,
                lambda: self.after(0, self._toggle_physical_dual_sync),
            )
        # 各槽位熱鍵
        for idx, slot in enumerate(self._macro_slots):
            key = slot.get_hotkey()
            if key:
                self._hotkey_manager.register(
                    key,
                    lambda i=idx: self.after(0, lambda ii=i: self._trigger_slot_hotkey(ii)),
                )
        # 跟隨熱鍵由各 FollowSlotPanel.on_simulation_start() 自行登記

    def _trigger_slot_hotkey(self, slot_idx: int) -> None:
        """槽位熱鍵觸發（在主執行緒中執行）：切換播放/停止。"""
        if 0 <= slot_idx < len(self._macro_slots):
            self._macro_slots[slot_idx].toggle()

    def _stop_all_macros(self) -> None:
        """全局停止：停止所有執行中的巨集槽。"""
        for slot in self._macro_slots:
            slot._on_stop()

    def _toggle_physical_virtual_route(self) -> None:
        """熱鍵：實體手把輸出在虛擬控制器 1 / 2 之間切換。"""
        if not self._is_running or self._mapper is None:
            return
        self._mapper.flush_physical_held_state()
        if self._mapper.physical_dual_sync:
            self._mapper.set_physical_dual_sync(False)
        if self._mapper.physical_output_override == 1:
            self._mapper.set_physical_output_override(None)
        else:
            self._mapper.set_physical_output_override(1)

    def _toggle_physical_dual_sync(self) -> None:
        """熱鍵：實體手把輸出同時映射至兩支虛擬手把（再按關閉）。"""
        if not self._is_running or self._mapper is None:
            return
        self._mapper.flush_physical_held_state()
        if self._mapper.physical_dual_sync:
            self._mapper.set_physical_dual_sync(False)
        else:
            self._mapper.set_physical_output_override(None)
            self._mapper.set_physical_dual_sync(True)

    def _on_slot_hotkey_changed(self, slot: MacroSlotWidget, key_str: str | None) -> None:
        """槽位熱鍵變更回呼：更新 HotkeyManager 並存檔。"""
        if slot not in self._macro_slots:
            return
        slot_idx = self._macro_slots.index(slot)

        # 找出並取消此槽位的舊熱鍵
        hotkeys = self._profiles.get_macro_hotkeys()
        old_key = hotkeys.get(f"slot_{slot_idx}")
        if old_key:
            self._hotkey_manager.unregister(old_key)

        # 儲存新熱鍵
        if key_str:
            hotkeys[f"slot_{slot_idx}"] = key_str
        else:
            hotkeys.pop(f"slot_{slot_idx}", None)
        self._profiles.set_macro_hotkeys(hotkeys)

        # 若模擬執行中，立即重新註冊
        if self._is_running and key_str:
            self._hotkey_manager.register(
                key_str,
                lambda i=slot_idx: self.after(0, lambda ii=i: self._trigger_slot_hotkey(ii)),
            )

    def _on_slot_script_changed(self, slot: MacroSlotWidget, path: str | None) -> None:
        """槽位腳本路徑變更回呼：將路徑存入設定檔，下次啟動自動還原。"""
        if slot not in self._macro_slots:
            return
        slot_idx = self._macro_slots.index(slot)
        scripts = self._profiles.get_macro_scripts()
        if path:
            scripts[f"slot_{slot_idx}"] = path
        else:
            scripts.pop(f"slot_{slot_idx}", None)
        self._profiles.set_macro_scripts(scripts)

    # ── 自動跟隨：UI 建立 ────────────────────────────────────────────────────

    def _build_follow_tab(self, parent: ctk.CTkFrame) -> None:
        """建立「自動跟隨」分頁：內嵌 CTkTabview，各槽各放一個 FollowSlotPanel。"""
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=1)

        inner_tab = ctk.CTkTabview(parent, corner_radius=8)
        inner_tab.grid(row=0, column=0, sticky="nsew")
        self._follow_inner_tabview = inner_tab

        def _tab_visible_for(si: int):
            def _fn() -> bool:
                try:
                    return inner_tab.get() == f"跟隨 {si + 1}"
                except Exception:
                    return True
            return _fn

        self._follow_panels = []
        for slot in range(FOLLOW_SLOT_COUNT):
            label = f"跟隨 {slot + 1}"
            inner_tab.add(label)
            panel = FollowSlotPanel(
                parent          = inner_tab.tab(label),
                slot_index      = slot,
                profile_manager = self._profiles,
                get_manager     = lambda: self._manager,
                hotkey_manager  = self._hotkey_manager,
                is_tab_visible  = _tab_visible_for(slot),
            )
            panel.pack(fill="both", expand=True)
            self._follow_panels.append(panel)

    # ── 全局停止熱鍵捕獲 ──────────────────────────────────────────────────

    def _start_gs_capture(self) -> None:
        if self._gs_capture_active or self._pr_capture_active or self._pds_capture_active:
            return
        self._gs_capture_active = True
        self._gs_hook_fired[0] = False

        self._gs_set_btn.configure(
            text="按任意鍵…（取消點此）",
            fg_color=("#C87020", "#7A4400"),
            hover_color=("#A85E10", "#5A3200"),
            command=self._cancel_gs_capture,
            width=145,
        )
        self._gs_badge.pack_forget()
        self._gs_clear_btn.pack_forget()

        self._on_capture_start()

        def _one_shot(event: keyboard.KeyboardEvent) -> None:
            if event.event_type == keyboard.KEY_DOWN and not self._gs_hook_fired[0]:
                self._gs_hook_fired[0] = True
                captured = event.name
                self.after(0, lambda k=captured: self._finalize_gs_capture(k))

        self._gs_capture_hook = keyboard.hook(_one_shot, suppress=False)

    def _finalize_gs_capture(self, key: str) -> None:
        if self._gs_capture_hook is not None:
            try:
                keyboard.unhook(self._gs_capture_hook)
            except Exception:
                pass
            self._gs_capture_hook = None

        self._gs_capture_active = False

        # 取消舊的全局停止熱鍵
        if self._global_stop_key:
            self._hotkey_manager.unregister(self._global_stop_key)

        self._global_stop_key = key.lower()
        self._update_gs_ui()
        self._on_capture_end()

        # 儲存
        hotkeys = self._profiles.get_macro_hotkeys()
        hotkeys["global_stop"] = self._global_stop_key
        self._profiles.set_macro_hotkeys(hotkeys)

        # 若模擬執行中，立即註冊
        if self._is_running:
            self._hotkey_manager.register(
                self._global_stop_key,
                lambda: self.after(0, self._stop_all_macros),
            )

    def _cancel_gs_capture(self) -> None:
        if self._gs_capture_hook is not None:
            try:
                keyboard.unhook(self._gs_capture_hook)
            except Exception:
                pass
            self._gs_capture_hook = None
        self._gs_capture_active = False
        self._update_gs_ui()
        self._on_capture_end()

    def _clear_gs_hotkey(self) -> None:
        if self._global_stop_key:
            self._hotkey_manager.unregister(self._global_stop_key)
        self._global_stop_key = None
        self._update_gs_ui()
        hotkeys = self._profiles.get_macro_hotkeys()
        hotkeys.pop("global_stop", None)
        self._profiles.set_macro_hotkeys(hotkeys)

    def _sync_gs_pad_combo(self) -> None:
        if not hasattr(self, "_gs_pad_combo"):
            return
        self._gs_pad_combo_suppress = True
        try:
            k = self._global_stop_key
            if k and is_pad_hotkey(k):
                code = parse_pad_code(k)
                disp = PHYSICAL_BUTTON_DISPLAY.get(code or "", PAD_COMBO_NONE_LABEL)
                self._gs_pad_combo.set(disp)
            else:
                self._gs_pad_combo.set(PAD_COMBO_NONE_LABEL)
        finally:
            self._gs_pad_combo_suppress = False

    def _on_gs_pad_combo_change(self, choice: str) -> None:
        if getattr(self, "_gs_pad_combo_suppress", False):
            return
        if choice == PAD_COMBO_NONE_LABEL:
            if self._global_stop_key and is_pad_hotkey(self._global_stop_key):
                if self._global_stop_key:
                    self._hotkey_manager.unregister(self._global_stop_key)
                self._global_stop_key = None
                self._update_gs_ui()
                hotkeys = self._profiles.get_macro_hotkeys()
                hotkeys.pop("global_stop", None)
                self._profiles.set_macro_hotkeys(hotkeys)
            return
        code = PHYSICAL_DISPLAY_TO_CODE.get(choice)
        if not code:
            return
        if self._global_stop_key:
            self._hotkey_manager.unregister(self._global_stop_key)
        spec = normalize_hotkey_spec(f"pad:{code}")
        self._global_stop_key = spec
        self._update_gs_ui()
        hotkeys = self._profiles.get_macro_hotkeys()
        hotkeys["global_stop"] = spec
        self._profiles.set_macro_hotkeys(hotkeys)
        if self._is_running:
            self._hotkey_manager.register(
                spec, lambda: self.after(0, self._stop_all_macros),
            )

    def _update_gs_ui(self) -> None:
        """根據 _global_stop_key 刷新全局停止熱鍵按鈕顯示。"""
        if not hasattr(self, "_gs_set_btn"):
            return
        if self._global_stop_key:
            self._gs_set_btn.configure(
                text="重新設定",
                fg_color="transparent", border_width=1,
                hover_color=("gray70", "gray32"),
                command=self._start_gs_capture,
                width=72,
            )
            disp = format_hotkey_display(self._global_stop_key)
            self._gs_badge.configure(text=f"  {disp}  ")
            self._gs_badge.pack(side="left", padx=(0, 4))
            self._gs_clear_btn.pack(side="left", padx=(0, 4))
        else:
            self._gs_set_btn.configure(
                text="點擊設定",
                fg_color="transparent", border_width=1,
                hover_color=("gray70", "gray32"),
                command=self._start_gs_capture,
                width=80,
            )
            self._gs_badge.pack_forget()
            self._gs_clear_btn.pack_forget()
        self._sync_gs_pad_combo()

    # ── 實體手把暫切虛擬槽熱鍵（與全局停止分開欄位）──────────────────────────

    def _start_pr_capture(self) -> None:
        if self._pr_capture_active or self._gs_capture_active or self._pds_capture_active:
            return
        self._pr_capture_active = True
        self._pr_hook_fired[0] = False

        self._pr_set_btn.configure(
            text="按任意鍵…（取消點此）",
            fg_color=("#C87020", "#7A4400"),
            hover_color=("#A85E10", "#5A3200"),
            command=self._cancel_pr_capture,
            width=145,
        )
        self._pr_badge.pack_forget()
        self._pr_clear_btn.pack_forget()

        self._on_capture_start()

        def _one_shot(event: keyboard.KeyboardEvent) -> None:
            if event.event_type == keyboard.KEY_DOWN and not self._pr_hook_fired[0]:
                self._pr_hook_fired[0] = True
                captured = event.name
                self.after(0, lambda k=captured: self._finalize_pr_capture(k))

        self._pr_capture_hook = keyboard.hook(_one_shot, suppress=False)

    def _finalize_pr_capture(self, key: str) -> None:
        if self._pr_capture_hook is not None:
            try:
                keyboard.unhook(self._pr_capture_hook)
            except Exception:
                pass
            self._pr_capture_hook = None

        self._pr_capture_active = False

        if self._physical_route_hotkey:
            self._hotkey_manager.unregister(self._physical_route_hotkey)

        spec = normalize_hotkey_spec(key.lower()) or key.lower()
        self._physical_route_hotkey = spec
        self._update_pr_ui()
        self._on_capture_end()

        hotkeys = self._profiles.get_macro_hotkeys()
        hotkeys["physical_route_toggle"] = spec
        self._profiles.set_macro_hotkeys(hotkeys)

        if self._is_running:
            self._hotkey_manager.register(
                spec,
                lambda: self.after(0, self._toggle_physical_virtual_route),
            )

    def _cancel_pr_capture(self) -> None:
        if self._pr_capture_hook is not None:
            try:
                keyboard.unhook(self._pr_capture_hook)
            except Exception:
                pass
            self._pr_capture_hook = None
        self._pr_capture_active = False
        self._update_pr_ui()
        self._on_capture_end()

    def _clear_pr_hotkey(self) -> None:
        if self._physical_route_hotkey:
            self._hotkey_manager.unregister(self._physical_route_hotkey)
        self._physical_route_hotkey = None
        self._update_pr_ui()
        hotkeys = self._profiles.get_macro_hotkeys()
        hotkeys.pop("physical_route_toggle", None)
        self._profiles.set_macro_hotkeys(hotkeys)

    def _sync_pr_pad_combo(self) -> None:
        if not hasattr(self, "_pr_pad_combo"):
            return
        self._pr_pad_combo_suppress = True
        try:
            k = self._physical_route_hotkey
            if k and is_pad_hotkey(k):
                code = parse_pad_code(k)
                disp = PHYSICAL_BUTTON_DISPLAY.get(code or "", PAD_COMBO_NONE_LABEL)
                self._pr_pad_combo.set(disp)
            else:
                self._pr_pad_combo.set(PAD_COMBO_NONE_LABEL)
        finally:
            self._pr_pad_combo_suppress = False

    def _on_pr_pad_combo_change(self, choice: str) -> None:
        if getattr(self, "_pr_pad_combo_suppress", False):
            return
        if choice == PAD_COMBO_NONE_LABEL:
            if self._physical_route_hotkey and is_pad_hotkey(self._physical_route_hotkey):
                self._hotkey_manager.unregister(self._physical_route_hotkey)
                self._physical_route_hotkey = None
                self._update_pr_ui()
                hotkeys = self._profiles.get_macro_hotkeys()
                hotkeys.pop("physical_route_toggle", None)
                self._profiles.set_macro_hotkeys(hotkeys)
            return
        code = PHYSICAL_DISPLAY_TO_CODE.get(choice)
        if not code:
            return
        if self._physical_route_hotkey:
            self._hotkey_manager.unregister(self._physical_route_hotkey)
        spec = normalize_hotkey_spec(f"pad:{code}")
        self._physical_route_hotkey = spec
        self._update_pr_ui()
        hotkeys = self._profiles.get_macro_hotkeys()
        hotkeys["physical_route_toggle"] = spec
        self._profiles.set_macro_hotkeys(hotkeys)
        if self._is_running:
            self._hotkey_manager.register(
                spec,
                lambda: self.after(0, self._toggle_physical_virtual_route),
            )

    def _update_pr_ui(self) -> None:
        if not hasattr(self, "_pr_set_btn"):
            return
        if self._physical_route_hotkey:
            self._pr_set_btn.configure(
                text="重新設定",
                fg_color="transparent", border_width=1,
                hover_color=("gray70", "gray32"),
                command=self._start_pr_capture,
                width=72,
            )
            disp = format_hotkey_display(self._physical_route_hotkey)
            self._pr_badge.configure(text=f"  {disp}  ")
            self._pr_badge.pack(side="left", padx=(0, 4))
            self._pr_clear_btn.pack(side="left", padx=(0, 4))
        else:
            self._pr_set_btn.configure(
                text="點擊設定",
                fg_color="transparent", border_width=1,
                hover_color=("gray70", "gray32"),
                command=self._start_pr_capture,
                width=80,
            )
            self._pr_badge.pack_forget()
            self._pr_clear_btn.pack_forget()
        self._sync_pr_pad_combo()

    # ── 實體手把雙槽同步熱鍵 ───────────────────────────────────────────────

    def _start_pds_capture(self) -> None:
        if self._pds_capture_active or self._gs_capture_active or self._pr_capture_active:
            return
        self._pds_capture_active = True
        self._pds_hook_fired[0] = False

        self._pds_set_btn.configure(
            text="按任意鍵…（取消點此）",
            fg_color=("#C87020", "#7A4400"),
            hover_color=("#A85E10", "#5A3200"),
            command=self._cancel_pds_capture,
            width=145,
        )
        self._pds_badge.pack_forget()
        self._pds_clear_btn.pack_forget()

        self._on_capture_start()

        def _one_shot(event: keyboard.KeyboardEvent) -> None:
            if event.event_type == keyboard.KEY_DOWN and not self._pds_hook_fired[0]:
                self._pds_hook_fired[0] = True
                captured = event.name
                self.after(0, lambda k=captured: self._finalize_pds_capture(k))

        self._pds_capture_hook = keyboard.hook(_one_shot, suppress=False)

    def _finalize_pds_capture(self, key: str) -> None:
        if self._pds_capture_hook is not None:
            try:
                keyboard.unhook(self._pds_capture_hook)
            except Exception:
                pass
            self._pds_capture_hook = None

        self._pds_capture_active = False

        if self._physical_dual_sync_hotkey:
            self._hotkey_manager.unregister(self._physical_dual_sync_hotkey)

        spec = normalize_hotkey_spec(key.lower()) or key.lower()
        self._physical_dual_sync_hotkey = spec
        self._update_pds_ui()
        self._on_capture_end()

        hotkeys = self._profiles.get_macro_hotkeys()
        hotkeys["physical_dual_sync_toggle"] = spec
        self._profiles.set_macro_hotkeys(hotkeys)

        if self._is_running:
            self._hotkey_manager.register(
                spec,
                lambda: self.after(0, self._toggle_physical_dual_sync),
            )

    def _cancel_pds_capture(self) -> None:
        if self._pds_capture_hook is not None:
            try:
                keyboard.unhook(self._pds_capture_hook)
            except Exception:
                pass
            self._pds_capture_hook = None
        self._pds_capture_active = False
        self._update_pds_ui()
        self._on_capture_end()

    def _clear_pds_hotkey(self) -> None:
        if self._physical_dual_sync_hotkey:
            self._hotkey_manager.unregister(self._physical_dual_sync_hotkey)
        self._physical_dual_sync_hotkey = None
        self._update_pds_ui()
        hotkeys = self._profiles.get_macro_hotkeys()
        hotkeys.pop("physical_dual_sync_toggle", None)
        self._profiles.set_macro_hotkeys(hotkeys)

    def _sync_pds_pad_combo(self) -> None:
        if not hasattr(self, "_pds_pad_combo"):
            return
        self._pds_pad_combo_suppress = True
        try:
            k = self._physical_dual_sync_hotkey
            if k and is_pad_hotkey(k):
                code = parse_pad_code(k)
                disp = PHYSICAL_BUTTON_DISPLAY.get(code or "", PAD_COMBO_NONE_LABEL)
                self._pds_pad_combo.set(disp)
            else:
                self._pds_pad_combo.set(PAD_COMBO_NONE_LABEL)
        finally:
            self._pds_pad_combo_suppress = False

    def _on_pds_pad_combo_change(self, choice: str) -> None:
        if getattr(self, "_pds_pad_combo_suppress", False):
            return
        if choice == PAD_COMBO_NONE_LABEL:
            if self._physical_dual_sync_hotkey and is_pad_hotkey(self._physical_dual_sync_hotkey):
                self._hotkey_manager.unregister(self._physical_dual_sync_hotkey)
                self._physical_dual_sync_hotkey = None
                self._update_pds_ui()
                hotkeys = self._profiles.get_macro_hotkeys()
                hotkeys.pop("physical_dual_sync_toggle", None)
                self._profiles.set_macro_hotkeys(hotkeys)
            return
        code = PHYSICAL_DISPLAY_TO_CODE.get(choice)
        if not code:
            return
        if self._physical_dual_sync_hotkey:
            self._hotkey_manager.unregister(self._physical_dual_sync_hotkey)
        spec = normalize_hotkey_spec(f"pad:{code}")
        self._physical_dual_sync_hotkey = spec
        self._update_pds_ui()
        hotkeys = self._profiles.get_macro_hotkeys()
        hotkeys["physical_dual_sync_toggle"] = spec
        self._profiles.set_macro_hotkeys(hotkeys)
        if self._is_running:
            self._hotkey_manager.register(
                spec,
                lambda: self.after(0, self._toggle_physical_dual_sync),
            )

    def _update_pds_ui(self) -> None:
        if not hasattr(self, "_pds_set_btn"):
            return
        if self._physical_dual_sync_hotkey:
            self._pds_set_btn.configure(
                text="重新設定",
                fg_color="transparent", border_width=1,
                hover_color=("gray70", "gray32"),
                command=self._start_pds_capture,
                width=72,
            )
            disp = format_hotkey_display(self._physical_dual_sync_hotkey)
            self._pds_badge.configure(text=f"  {disp}  ")
            self._pds_badge.pack(side="left", padx=(0, 4))
            self._pds_clear_btn.pack(side="left", padx=(0, 4))
        else:
            self._pds_set_btn.configure(
                text="點擊設定",
                fg_color="transparent", border_width=1,
                hover_color=("gray70", "gray32"),
                command=self._start_pds_capture,
                width=80,
            )
            self._pds_badge.pack_forget()
            self._pds_clear_btn.pack_forget()
        self._sync_pds_pad_combo()

    def _build_macro_tab(self, parent: ctk.CTkFrame) -> None:
        """建立「巨集」分頁：熱鍵設定 + 多槽位可捲動清單 + 新增按鈕。"""
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(1, weight=1)

        # ── 全局熱鍵設定卡片 ─────────────────────────────────────────
        hk_card = ctk.CTkFrame(parent, corner_radius=10)
        hk_card.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        hk_card.grid_columnconfigure(0, weight=1)

        _hk_pad_vals = [PAD_COMBO_NONE_LABEL] + list(PHYSICAL_BUTTON_DISPLAY.values())

        # 卡片標題
        title_row = ctk.CTkFrame(hk_card, fg_color="transparent")
        title_row.pack(fill="x", padx=14, pady=(10, 6))
        title_row.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            title_row,
            text="熱鍵設定",
            font=FONT_TITLE,
            anchor="w",
        ).pack(side="left")

        ctk.CTkLabel(
            title_row,
            text="啟動模擬後生效  ·  鍵盤或實體手把（XInput）",
            font=FONT_SM,
            text_color=HINT_GRAY,
        ).pack(side="right")

        # 全局停止熱鍵：鍵盤捕獲 + 手把下拉（互斥，存同一欄位）
        gs_block = ctk.CTkFrame(hk_card, fg_color="transparent")
        gs_block.pack(fill="x", padx=14, pady=(0, 10))

        gs_row = ctk.CTkFrame(gs_block, fg_color="transparent")
        gs_row.pack(fill="x")

        ctk.CTkLabel(
            gs_row,
            text="全局停止（停止所有巨集）：",
            font=FONT_BODY,
        ).pack(side="left", padx=(0, 8))

        self._gs_set_btn = ctk.CTkButton(
            gs_row, text="點擊設定", width=80, height=26,
            font=FONT_BODY,
            fg_color="transparent", border_width=1,
            command=self._start_gs_capture,
        )
        self._gs_set_btn.pack(side="left", padx=(0, 4))

        self._gs_badge = ctk.CTkLabel(
            gs_row, text="",
            font=FONT_MONO,
            fg_color=("#992222", "#771818"), corner_radius=4,
            text_color="white",
        )
        self._gs_badge.pack_forget()

        self._gs_clear_btn = ctk.CTkButton(
            gs_row, text="✕", width=22, height=22,
            fg_color="transparent",
            hover_color=("gray70", "gray32"),
            text_color=("gray45", "gray60"),
            font=FONT_TITLE,
            command=self._clear_gs_hotkey,
        )
        self._gs_clear_btn.pack_forget()

        ctk.CTkLabel(
            gs_row,
            text="（鍵盤）",
            font=FONT_BODY, text_color="gray45",
        ).pack(side="left", padx=(8, 0))

        gs_pad_row = ctk.CTkFrame(gs_block, fg_color="transparent")
        gs_pad_row.pack(fill="x", pady=(6, 0))

        ctk.CTkLabel(
            gs_pad_row,
            text="或 手把（XInput，與上方擇一）：",
            font=FONT_SM, text_color=HINT_GRAY,
        ).pack(side="left", padx=(0, 8))

        self._gs_pad_combo_suppress = False
        self._gs_pad_combo = ctk.CTkComboBox(
            gs_pad_row,
            values=_hk_pad_vals,
            width=280,
            height=26,
            font=FONT_BODY,
            state="readonly" if XINPUT_AVAILABLE else "disabled",
            command=self._on_gs_pad_combo_change,
        )
        self._gs_pad_combo.set(PAD_COMBO_NONE_LABEL)
        self._gs_pad_combo.pack(side="left", padx=(0, 8))
        if not XINPUT_AVAILABLE:
            ctk.CTkLabel(
                gs_pad_row,
                text="（目前無法使用 XInput）",
                font=FONT_BODY,
                text_color="gray45",
            ).pack(side="left")

        ctk.CTkLabel(
            gs_block,
            text="手把熱鍵與「實體→虛擬映射」分開；同一顆實體鍵可能同時觸發兩者。",
            font=FONT_SM,
            text_color=HINT_GRAY,
            wraplength=720,
            anchor="w",
        ).pack(fill="x", pady=(6, 0))

        pr_block = ctk.CTkFrame(hk_card, fg_color="transparent")
        pr_block.pack(fill="x", padx=14, pady=(4, 10))

        ctk.CTkLabel(
            pr_block,
            text="實體手把暫切虛擬控制器 2：按一下將實體輸出改導向虛擬手把 2，再按還原為設定檔中的目標。",
            font=FONT_SM,
            text_color=HINT_GRAY,
            wraplength=720,
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        pr_row = ctk.CTkFrame(pr_block, fg_color="transparent")
        pr_row.pack(fill="x")

        ctk.CTkLabel(
            pr_row,
            text="切換熱鍵：",
            font=FONT_BODY,
        ).pack(side="left", padx=(0, 8))

        self._pr_set_btn = ctk.CTkButton(
            pr_row, text="點擊設定", width=80, height=26,
            font=FONT_BODY,
            fg_color="transparent", border_width=1,
            command=self._start_pr_capture,
        )
        self._pr_set_btn.pack(side="left", padx=(0, 4))

        self._pr_badge = ctk.CTkLabel(
            pr_row, text="",
            font=FONT_MONO,
            fg_color=("#1E6B8F", "#154A63"), corner_radius=4,
            text_color="white",
        )
        self._pr_badge.pack_forget()

        self._pr_clear_btn = ctk.CTkButton(
            pr_row, text="✕", width=22, height=22,
            fg_color="transparent",
            hover_color=("gray70", "gray32"),
            text_color=("gray45", "gray60"),
            font=FONT_TITLE,
            command=self._clear_pr_hotkey,
        )
        self._pr_clear_btn.pack_forget()

        ctk.CTkLabel(
            pr_row,
            text="（鍵盤）",
            font=FONT_BODY, text_color="gray45",
        ).pack(side="left", padx=(8, 0))

        pr_pad_row = ctk.CTkFrame(pr_block, fg_color="transparent")
        pr_pad_row.pack(fill="x", pady=(6, 0))

        ctk.CTkLabel(
            pr_pad_row,
            text="或 手把（XInput，與上方擇一）：",
            font=FONT_SM, text_color=HINT_GRAY,
        ).pack(side="left", padx=(0, 8))

        self._pr_pad_combo_suppress = False
        self._pr_pad_combo = ctk.CTkComboBox(
            pr_pad_row,
            values=_hk_pad_vals,
            width=280,
            height=26,
            font=FONT_BODY,
            state="readonly" if XINPUT_AVAILABLE else "disabled",
            command=self._on_pr_pad_combo_change,
        )
        self._pr_pad_combo.set(PAD_COMBO_NONE_LABEL)
        self._pr_pad_combo.pack(side="left", padx=(0, 8))

        pds_block = ctk.CTkFrame(hk_card, fg_color="transparent")
        pds_block.pack(fill="x", padx=14, pady=(8, 10))

        ctk.CTkLabel(
            pds_block,
            text="實體手把雙槽同步：啟用後將實體輸入（按鍵與搖桿／板機）同時映射至虛擬手把 1 與 2，再按一次關閉。",
            font=FONT_SM,
            text_color=HINT_GRAY,
            wraplength=720,
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        pds_row = ctk.CTkFrame(pds_block, fg_color="transparent")
        pds_row.pack(fill="x")

        ctk.CTkLabel(
            pds_row,
            text="同步熱鍵：",
            font=FONT_BODY,
        ).pack(side="left", padx=(0, 8))

        self._pds_set_btn = ctk.CTkButton(
            pds_row, text="點擊設定", width=80, height=26,
            font=FONT_BODY,
            fg_color="transparent", border_width=1,
            command=self._start_pds_capture,
        )
        self._pds_set_btn.pack(side="left", padx=(0, 4))

        self._pds_badge = ctk.CTkLabel(
            pds_row, text="",
            font=FONT_MONO,
            fg_color=("#1E6B8F", "#154A63"), corner_radius=4,
            text_color="white",
        )
        self._pds_badge.pack_forget()

        self._pds_clear_btn = ctk.CTkButton(
            pds_row, text="✕", width=22, height=22,
            fg_color="transparent",
            hover_color=("gray70", "gray32"),
            text_color=("gray45", "gray60"),
            font=FONT_TITLE,
            command=self._clear_pds_hotkey,
        )
        self._pds_clear_btn.pack_forget()

        ctk.CTkLabel(
            pds_row,
            text="（鍵盤）",
            font=FONT_BODY, text_color="gray45",
        ).pack(side="left", padx=(8, 0))

        pds_pad_row = ctk.CTkFrame(pds_block, fg_color="transparent")
        pds_pad_row.pack(fill="x", pady=(6, 0))

        ctk.CTkLabel(
            pds_pad_row,
            text="或 手把（XInput，與上方擇一）：",
            font=FONT_SM, text_color=HINT_GRAY,
        ).pack(side="left", padx=(0, 8))

        self._pds_pad_combo_suppress = False
        self._pds_pad_combo = ctk.CTkComboBox(
            pds_pad_row,
            values=_hk_pad_vals,
            width=280,
            height=26,
            font=FONT_BODY,
            state="readonly" if XINPUT_AVAILABLE else "disabled",
            command=self._on_pds_pad_combo_change,
        )
        self._pds_pad_combo.set(PAD_COMBO_NONE_LABEL)
        self._pds_pad_combo.pack(side="left", padx=(0, 8))

        # ── 可捲動的槽位容器 ─────────────────────────────────────────
        self._macro_scroll = ctk.CTkScrollableFrame(parent, label_text="")
        self._macro_scroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=(2, 4))
        self._macro_scroll.grid_columnconfigure(0, weight=1)

        # ── 底部工具列 ───────────────────────────────────────────────
        footer = ctk.CTkFrame(parent, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", padx=8, pady=(2, 8))

        self._add_slot_btn = ctk.CTkButton(
            footer, text="＋  新增巨集槽", width=130,
            fg_color="transparent", border_width=1,
            command=self._add_macro_slot,
        )
        self._add_slot_btn.pack(side="left", padx=(0, 10))

        self._slot_count_label = ctk.CTkLabel(
            footer, text="",
            font=FONT_SM, text_color=HINT_GRAY,
        )
        self._slot_count_label.pack(side="left")

        # 從設定檔載入全局停止熱鍵、實體切槽熱鍵
        saved_hk = self._profiles.get_macro_hotkeys()
        gs_key = saved_hk.get("global_stop")
        if gs_key:
            self._global_stop_key = normalize_hotkey_spec(str(gs_key)) or str(gs_key)
            self._update_gs_ui()
        pr_key = saved_hk.get("physical_route_toggle")
        if pr_key:
            self._physical_route_hotkey = (
                normalize_hotkey_spec(str(pr_key)) or str(pr_key)
            )
            self._update_pr_ui()
        pds_key = saved_hk.get("physical_dual_sync_toggle")
        if pds_key:
            self._physical_dual_sync_hotkey = (
                normalize_hotkey_spec(str(pds_key)) or str(pds_key)
            )
            self._update_pds_ui()

        # 預設建立 2 個槽位（會從設定檔載入各自的熱鍵）
        for _ in range(2):
            self._add_macro_slot()

    _MAX_MACRO_SLOTS = 5

    def _add_macro_slot(self) -> None:
        """新增一個巨集槽位（最多 _MAX_MACRO_SLOTS 個）。"""
        if len(self._macro_slots) >= self._MAX_MACRO_SLOTS:
            messagebox.showinfo(
                "已達上限",
                f"最多同時管理 {self._MAX_MACRO_SLOTS} 個巨集槽位。",
                parent=self,
            )
            return

        idx = len(self._macro_slots)
        slot = MacroSlotWidget(
            parent=self._macro_scroll,
            slot_index=idx,
            controller_count=CONTROLLER_COUNT,
            on_remove=self._remove_macro_slot,
            on_hotkey_capture_start=self._on_capture_start,
            on_hotkey_capture_end=self._on_capture_end,
        )
        slot.on_hotkey_changed = lambda key, s=slot: self._on_slot_hotkey_changed(s, key)
        slot.on_script_path_changed = lambda p, s=slot: self._on_slot_script_changed(s, p)
        slot.pack(fill="x", padx=4, pady=4)
        self._macro_slots.append(slot)

        # 從設定檔載入此槽位的已儲存熱鍵
        saved_hk = self._profiles.get_macro_hotkeys()
        saved_key = saved_hk.get(f"slot_{idx}")
        if saved_key:
            slot.set_hotkey_display(saved_key)

        # 從設定檔還原腳本路徑（在 activate 之前設定，讓引擎啟動時自動載入）
        saved_scripts = self._profiles.get_macro_scripts()
        saved_path = saved_scripts.get(f"slot_{idx}")
        if saved_path:
            slot.load_path(saved_path)

        # 若模擬已在執行，立即啟用此槽位並註冊熱鍵
        if self._is_running and self._manager:
            slot.activate(self._manager)
            if saved_key:
                self._hotkey_manager.register(
                    saved_key,
                    lambda i=idx: self.after(0, lambda ii=i: self._trigger_slot_hotkey(ii)),
                )

        self._update_slot_count_label()

    def _remove_macro_slot(self, slot: MacroSlotWidget) -> None:
        """移除指定槽位，清除熱鍵，並重新編號剩餘槽位。"""
        if slot not in self._macro_slots:
            return
        # 取消此槽位的熱鍵
        old_key = slot.get_hotkey()
        if old_key:
            self._hotkey_manager.unregister(old_key)
        slot.deactivate()
        slot.pack_forget()
        slot.destroy()
        self._macro_slots.remove(slot)
        self._update_slot_count_label()

    def _update_slot_count_label(self) -> None:
        n = len(self._macro_slots)
        limit = self._MAX_MACRO_SLOTS
        if hasattr(self, "_slot_count_label"):
            self._slot_count_label.configure(
                text=f"{n} / {limit} 個槽位"
                     + ("（已滿）" if n >= limit else ""),
                text_color="#707070" if n >= limit else HINT_GRAY,
            )
        if hasattr(self, "_add_slot_btn"):
            self._add_slot_btn.configure(
                state="disabled" if n >= limit else "normal"
            )

