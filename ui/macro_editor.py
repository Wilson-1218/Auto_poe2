"""
巨集編輯器 (Macro Editor) - ui/macro_editor.py

提供 GUI 介面，讓使用者以視覺化方式建立和修改巨集 JSON 腳本，
無需手動編輯 JSON 原始碼。

元件：
  MacroActionRow    — 單一動作的可編輯 UI 行（inline 欄位，支援所有 action 類型）
  MacroEditorPanel  — 完整的巨集編輯器分頁

MacroActionRow 支援的欄位（隨 type 動態顯示/隱藏）：
  button_press   → 按鍵 (ComboBox) + 持續ms (Entry)
  button_hold    → 按鍵 (ComboBox)
  button_release → 按鍵 (ComboBox)
  joystick       → 搖桿 left/right + X (-1.0~1.0) + Y (-1.0~1.0) + 持續ms
  trigger        → 板機 left/right + 強度 (0~255) + 持續ms
  wait           → 持續ms
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Callable

import customtkinter as ctk

from core.constants import MACRO_BUTTON_NAMES, MACRO_VALID_BUTTONS


# ──────────────────────────────────────────────────────────────────────────────
# MacroActionRow
# ──────────────────────────────────────────────────────────────────────────────


class MacroActionRow(ctk.CTkFrame):
    """
    單一巨集動作的可編輯 UI 行。

    佈局（單行）：
      [#N]  [類型▼]  [動態欄位…]  [↑][↓][✕]

    類型改變時，只顯示對應的欄位（其餘 pack_forget）。
    """

    _ACTION_TYPES = [
        "button_press", "button_hold", "button_release",
        "joystick", "trigger", "wait",
    ]
    _TYPE_LABELS: dict[str, str] = {
        "button_press":   "按壓",
        "button_hold":    "按住",
        "button_release": "放開",
        "joystick":       "搖桿",
        "trigger":        "板機",
        "wait":           "等待",
    }
    _LABEL_TO_TYPE: dict[str, str] = {v: k for k, v in _TYPE_LABELS.items()}

    def __init__(
        self,
        parent,
        data: dict,
        index: int,
        on_delete: Callable[[MacroActionRow], None],
        on_move_up: Callable[[MacroActionRow], None],
        on_move_down: Callable[[MacroActionRow], None],
    ) -> None:
        super().__init__(parent, corner_radius=8, fg_color=("gray87", "gray22"))
        self._index = index
        self._on_delete = on_delete
        self._on_move_up = on_move_up
        self._on_move_down = on_move_down
        self._build_ui()
        self.load_data(data)

    # ── UI 建構 ──────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=6, pady=5)

        # 序號 badge
        self._index_label = ctk.CTkLabel(
            row,
            text=f"#{self._index + 1:02d}",
            font=ctk.CTkFont(size=10),
            text_color="gray50",
            width=28,
            anchor="e",
        )
        self._index_label.pack(side="left", padx=(0, 6))

        # 類型選擇器
        self._type_combo = ctk.CTkComboBox(
            row,
            values=list(self._TYPE_LABELS.values()),
            width=72, height=28,
            font=ctk.CTkFont(size=11),
            state="readonly",
            command=self._on_type_change,
        )
        self._type_combo.set("等待")
        self._type_combo.pack(side="left", padx=(0, 8))

        # ── 動態欄位容器 ──────────────────────────────────────────────
        self._dyn = ctk.CTkFrame(row, fg_color="transparent")
        self._dyn.pack(side="left", fill="x", expand=True)

        # 按鍵欄位
        self._btn_lbl = ctk.CTkLabel(self._dyn, text="按鍵：",
                                     font=ctk.CTkFont(size=11), text_color="gray60")
        self._btn_combo = ctk.CTkComboBox(self._dyn, values=MACRO_BUTTON_NAMES,
                                          width=80, height=28, font=ctk.CTkFont(size=11),
                                          state="readonly")
        self._btn_combo.set("A")

        # 搖桿/板機側邊選擇
        self._stick_lbl = ctk.CTkLabel(self._dyn, text="側邊：",
                                       font=ctk.CTkFont(size=11), text_color="gray60")
        self._stick_combo = ctk.CTkComboBox(self._dyn, values=["左 (left)", "右 (right)"],
                                            width=100, height=28, font=ctk.CTkFont(size=11),
                                            state="readonly")
        self._stick_combo.set("左 (left)")

        # X 軸
        self._x_lbl = ctk.CTkLabel(self._dyn, text="X：",
                                   font=ctk.CTkFont(size=11), text_color="gray60")
        self._x_entry = ctk.CTkEntry(self._dyn, width=54, height=28,
                                     font=ctk.CTkFont(size=11), placeholder_text="0.0")
        self._x_entry.insert(0, "0.0")

        # Y 軸
        self._y_lbl = ctk.CTkLabel(self._dyn, text="Y：",
                                   font=ctk.CTkFont(size=11), text_color="gray60")
        self._y_entry = ctk.CTkEntry(self._dyn, width=54, height=28,
                                     font=ctk.CTkFont(size=11), placeholder_text="0.0")
        self._y_entry.insert(0, "0.0")

        # 板機強度
        self._val_lbl = ctk.CTkLabel(self._dyn, text="強度(0-255)：",
                                     font=ctk.CTkFont(size=11), text_color="gray60")
        self._val_entry = ctk.CTkEntry(self._dyn, width=54, height=28,
                                       font=ctk.CTkFont(size=11), placeholder_text="255")
        self._val_entry.insert(0, "255")

        # 持續時間
        self._dur_lbl = ctk.CTkLabel(self._dyn, text="持續(ms)：",
                                     font=ctk.CTkFont(size=11), text_color="gray60")
        self._dur_entry = ctk.CTkEntry(self._dyn, width=60, height=28,
                                       font=ctk.CTkFont(size=11), placeholder_text="100")
        self._dur_entry.insert(0, "100")

        # ── 操作按鈕（靠右） ──────────────────────────────────────────
        btns = ctk.CTkFrame(row, fg_color="transparent")
        btns.pack(side="right", padx=(6, 0))

        for text, cmd in [("↑", lambda: self._on_move_up(self)),
                          ("↓", lambda: self._on_move_down(self))]:
            ctk.CTkButton(
                btns, text=text, width=26, height=26,
                fg_color="transparent", border_width=1,
                font=ctk.CTkFont(size=12),
                command=cmd,
            ).pack(side="left", padx=1)

        ctk.CTkButton(
            btns, text="✕", width=26, height=26,
            fg_color="transparent",
            hover_color=("gray70", "gray32"),
            text_color=("gray45", "gray60"),
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._on_delete(self),
        ).pack(side="left", padx=(2, 0))

    # ── 類型切換邏輯 ─────────────────────────────────────────────────────

    def _on_type_change(self, label: str) -> None:
        """根據所選類型，顯示對應欄位，隱藏其餘。"""
        if not hasattr(self, "_dyn"):
            return

        action_type = self._LABEL_TO_TYPE.get(label, "wait")

        # 全部先隱藏
        for w in self._dyn.winfo_children():
            w.pack_forget()

        needs_button   = action_type in ("button_press", "button_hold", "button_release")
        needs_stick    = action_type in ("joystick", "trigger")
        needs_xy       = action_type == "joystick"
        needs_value    = action_type == "trigger"
        needs_duration = action_type in ("button_press", "joystick", "trigger", "wait")

        stick_label_text = "搖桿：" if action_type == "joystick" else "板機："

        if needs_button:
            self._btn_lbl.pack(side="left", padx=(0, 2))
            self._btn_combo.pack(side="left", padx=(0, 10))

        if needs_stick:
            self._stick_lbl.configure(text=stick_label_text)
            self._stick_lbl.pack(side="left", padx=(0, 2))
            self._stick_combo.pack(side="left", padx=(0, 10))

        if needs_xy:
            self._x_lbl.pack(side="left", padx=(0, 2))
            self._x_entry.pack(side="left", padx=(0, 8))
            self._y_lbl.pack(side="left", padx=(0, 2))
            self._y_entry.pack(side="left", padx=(0, 10))

        if needs_value:
            self._val_lbl.pack(side="left", padx=(0, 2))
            self._val_entry.pack(side="left", padx=(0, 10))

        if needs_duration:
            self._dur_lbl.pack(side="left", padx=(0, 2))
            self._dur_entry.pack(side="left")

    # ── 資料存取 ─────────────────────────────────────────────────────────

    def get_data(self) -> dict:
        """讀取所有欄位的當前值，回傳動作 dict。"""
        label = self._type_combo.get()
        action_type = self._LABEL_TO_TYPE.get(label, "wait")
        data: dict = {"type": action_type}

        if action_type in ("button_press", "button_hold", "button_release"):
            data["button"] = self._btn_combo.get()

        if action_type in ("joystick", "trigger"):
            stick_val = self._stick_combo.get()
            data["stick"] = "right" if "right" in stick_val else "left"

        if action_type == "joystick":
            try:
                data["x"] = round(float(self._x_entry.get()), 4)
            except ValueError:
                data["x"] = 0.0
            try:
                data["y"] = round(float(self._y_entry.get()), 4)
            except ValueError:
                data["y"] = 0.0

        if action_type == "trigger":
            try:
                data["value"] = max(0, min(255, int(self._val_entry.get())))
            except ValueError:
                data["value"] = 0

        if action_type in ("button_press", "joystick", "trigger", "wait"):
            try:
                data["duration_ms"] = max(0, int(self._dur_entry.get()))
            except ValueError:
                data["duration_ms"] = 0

        return data

    def load_data(self, data: dict) -> None:
        """從動作 dict 載入值至各欄位，並更新顯示。"""
        action_type = data.get("type", "wait")
        label = self._TYPE_LABELS.get(action_type, "等待")
        self._type_combo.set(label)

        if "button" in data and data["button"] in MACRO_VALID_BUTTONS:
            self._btn_combo.set(data["button"])

        if "stick" in data:
            stick_disp = "右 (right)" if data["stick"] == "right" else "左 (left)"
            self._stick_combo.set(stick_disp)

        if "x" in data:
            self._x_entry.delete(0, "end")
            self._x_entry.insert(0, str(data["x"]))

        if "y" in data:
            self._y_entry.delete(0, "end")
            self._y_entry.insert(0, str(data["y"]))

        if "value" in data:
            self._val_entry.delete(0, "end")
            self._val_entry.insert(0, str(data["value"]))

        if "duration_ms" in data:
            self._dur_entry.delete(0, "end")
            self._dur_entry.insert(0, str(data["duration_ms"]))

        self._on_type_change(label)

    def set_index(self, index: int) -> None:
        self._index = index
        self._index_label.configure(text=f"#{index + 1:02d}")


# ──────────────────────────────────────────────────────────────────────────────
# MacroEditorPanel
# ──────────────────────────────────────────────────────────────────────────────


class MacroEditorPanel(ctk.CTkFrame):
    """
    巨集編輯器主面板。

    功能：
      - 設定腳本屬性（名稱、目標控制器、是否迴圈）
      - 以視覺化 UI 新增、編輯、刪除、排序動作
      - 新建 / 載入 / 儲存 JSON 腳本
      - 預覽目前腳本的 JSON 內容
    """

    _DEFAULT_ACTIONS = [
        {"type": "button_press",  "button": "A",   "duration_ms": 80},
        {"type": "wait",          "duration_ms": 120},
        {"type": "joystick",      "stick": "left",  "x": 0.0, "y": 1.0, "duration_ms": 500},
        {"type": "wait",          "duration_ms": 100},
    ]

    def __init__(self, parent, controller_count: int = 2) -> None:
        super().__init__(parent, fg_color="transparent")
        self._controller_count = controller_count
        self._action_rows: list[MacroActionRow] = []
        self._build_ui()

    # ── UI 建構 ──────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        self._build_meta_card()
        self._build_action_list()
        self._build_footer()

    def _build_meta_card(self) -> None:
        """頂部：腳本屬性卡片（名稱、控制器、迴圈）。"""
        card = ctk.CTkFrame(self, corner_radius=10)
        card.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            card, text="腳本屬性",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, columnspan=6, sticky="w", padx=14, pady=(10, 6))

        ctk.CTkLabel(card, text="名稱：",
                     font=ctk.CTkFont(size=11)).grid(
            row=1, column=0, padx=(14, 4), pady=(0, 10), sticky="w")

        self._name_entry = ctk.CTkEntry(
            card, placeholder_text="輸入腳本名稱", height=30,
            font=ctk.CTkFont(size=12),
        )
        self._name_entry.grid(row=1, column=1, padx=(0, 16), pady=(0, 10), sticky="ew")

        ctk.CTkLabel(card, text="控制器：",
                     font=ctk.CTkFont(size=11)).grid(
            row=1, column=2, padx=(0, 4), pady=(0, 10), sticky="w")

        ctrl_opts = [f"控制器 {i + 1}" for i in range(self._controller_count)]
        self._ctrl_combo = ctk.CTkComboBox(
            card, values=ctrl_opts, width=100, height=30,
            font=ctk.CTkFont(size=11), state="readonly",
        )
        self._ctrl_combo.set(ctrl_opts[0])
        self._ctrl_combo.grid(row=1, column=3, padx=(0, 16), pady=(0, 10))

        ctk.CTkLabel(card, text="迴圈執行：",
                     font=ctk.CTkFont(size=11)).grid(
            row=1, column=4, padx=(0, 4), pady=(0, 10), sticky="w")

        self._loop_var = ctk.StringVar(value="off")
        ctk.CTkSwitch(
            card, text="", variable=self._loop_var,
            onvalue="on", offvalue="off", width=46,
        ).grid(row=1, column=5, padx=(0, 14), pady=(0, 10))

    def _build_action_list(self) -> None:
        """中間：動作清單（可捲動，含標題與新增按鈕）。"""
        wrapper = ctk.CTkFrame(self, fg_color="transparent")
        wrapper.grid(row=1, column=0, sticky="nsew", padx=8, pady=4)
        wrapper.grid_columnconfigure(0, weight=1)
        wrapper.grid_rowconfigure(1, weight=1)

        # 標題列
        header = ctk.CTkFrame(wrapper, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header, text="動作清單",
            font=ctk.CTkFont(size=13, weight="bold"), anchor="w",
        ).grid(row=0, column=0, sticky="w")

        btns_right = ctk.CTkFrame(header, fg_color="transparent")
        btns_right.grid(row=0, column=1)

        ctk.CTkButton(
            btns_right, text="＋ 新增動作", width=100, height=28,
            font=ctk.CTkFont(size=11),
            command=self._add_default_action,
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            btns_right, text="全部清除", width=80, height=28,
            font=ctk.CTkFont(size=11),
            fg_color="transparent", border_width=1,
            hover_color=("gray70", "gray32"),
            command=self._clear_all,
        ).pack(side="left")

        # 可捲動清單
        self._scroll = ctk.CTkScrollableFrame(wrapper, label_text="")
        self._scroll.grid(row=1, column=0, sticky="nsew")
        self._scroll.grid_columnconfigure(0, weight=1)

        self._empty_lbl = ctk.CTkLabel(
            self._scroll,
            text="點擊「＋ 新增動作」加入第一個動作，\n或點擊「載入 JSON」載入現有腳本",
            text_color="gray55",
            font=ctk.CTkFont(size=12),
            justify="center",
        )
        self._empty_lbl.pack(pady=30)

    def _build_footer(self) -> None:
        """底部：操作按鈕 + 動作數量標籤。"""
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", padx=8, pady=(4, 8))
        footer.grid_columnconfigure(1, weight=1)

        left = ctk.CTkFrame(footer, fg_color="transparent")
        left.grid(row=0, column=0)

        for text, cmd, bold in [
            ("新建",       self._new_script, False),
            ("載入 JSON",  self._load_json,  False),
            ("💾 儲存 JSON", self._save_json, True),
            ("📋 預覽 JSON", self._preview_json, False),
        ]:
            ctk.CTkButton(
                left, text=text, width=110 if bold else 90, height=32,
                font=ctk.CTkFont(size=12, weight="bold" if bold else "normal"),
                fg_color=None if bold else "transparent",
                border_width=0 if bold else 1,
                command=cmd,
            ).pack(side="left", padx=(0, 6))

        self._count_label = ctk.CTkLabel(
            footer, text="0 個動作",
            font=ctk.CTkFont(size=11), text_color="gray55", anchor="e",
        )
        self._count_label.grid(row=0, column=1, sticky="e")

    # ── 動作列管理 ───────────────────────────────────────────────────────

    def _add_default_action(self) -> None:
        """新增一個預設的 wait 動作。"""
        self._add_action_row({"type": "wait", "duration_ms": 100})

    def _add_action_row(self, data: dict) -> None:
        """建立並插入一個 MacroActionRow。"""
        # 首次加入時，隱藏空白提示
        if self._empty_lbl.winfo_ismapped():
            self._empty_lbl.pack_forget()

        idx = len(self._action_rows)
        row = MacroActionRow(
            parent=self._scroll,
            data=data,
            index=idx,
            on_delete=self._delete_row,
            on_move_up=self._move_row_up,
            on_move_down=self._move_row_down,
        )
        row.pack(fill="x", padx=4, pady=3)
        self._action_rows.append(row)
        self._update_count()

    def _collect_data(self) -> list[dict]:
        """從所有 row widget 讀取動作資料。"""
        return [r.get_data() for r in self._action_rows]

    def _rebuild_rows(self, actions: list[dict]) -> None:
        """清除所有 row，依 actions 重新建立。"""
        for r in self._action_rows:
            r.pack_forget()
            r.destroy()
        self._action_rows.clear()

        for d in actions:
            self._add_action_row(d)

        if not self._action_rows:
            self._empty_lbl.pack(pady=30)

        self._update_count()

    def _delete_row(self, row: MacroActionRow) -> None:
        data = self._collect_data()
        idx = self._action_rows.index(row)
        data.pop(idx)
        self._rebuild_rows(data)

    def _move_row_up(self, row: MacroActionRow) -> None:
        data = self._collect_data()
        idx = self._action_rows.index(row)
        if idx > 0:
            data[idx], data[idx - 1] = data[idx - 1], data[idx]
            self._rebuild_rows(data)

    def _move_row_down(self, row: MacroActionRow) -> None:
        data = self._collect_data()
        idx = self._action_rows.index(row)
        if idx < len(data) - 1:
            data[idx], data[idx + 1] = data[idx + 1], data[idx]
            self._rebuild_rows(data)

    def _clear_all(self) -> None:
        if not self._action_rows:
            return
        if messagebox.askyesno(
            "確認清除",
            f"將刪除全部 {len(self._action_rows)} 個動作，確定繼續？",
            parent=self.winfo_toplevel(),
        ):
            self._rebuild_rows([])

    def _update_count(self) -> None:
        n = len(self._action_rows)
        self._count_label.configure(text=f"{n} 個動作")

    # ── 腳本 dict 組合 ────────────────────────────────────────────────────

    def _build_script_dict(self) -> dict:
        try:
            ctrl_idx = int(self._ctrl_combo.get().split()[-1]) - 1
        except Exception:
            ctrl_idx = 0
        return {
            "name":       self._name_entry.get().strip() or "未命名腳本",
            "controller": ctrl_idx,
            "loop":       self._loop_var.get() == "on",
            "actions":    self._collect_data(),
        }

    # ── 檔案操作 ─────────────────────────────────────────────────────────

    def _new_script(self) -> None:
        """清空所有內容，開始建立新腳本。"""
        if self._action_rows:
            if not messagebox.askyesno(
                "確認新建",
                "將清除目前所有動作，確定繼續？",
                parent=self.winfo_toplevel(),
            ):
                return
        self._name_entry.delete(0, "end")
        self._ctrl_combo.set("控制器 1")
        self._loop_var.set("off")
        self._rebuild_rows([])

    def _load_json(self) -> None:
        """從 JSON 檔案載入腳本到編輯器。"""
        path = filedialog.askopenfilename(
            title="載入巨集腳本",
            filetypes=[("JSON 腳本", "*.json"), ("所有檔案", "*.*")],
            initialdir="macros",
            parent=self.winfo_toplevel(),
        )
        if not path:
            return

        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            messagebox.showerror("JSON 格式錯誤", str(e), parent=self.winfo_toplevel())
            return
        except Exception as e:
            messagebox.showerror("載入失敗", str(e), parent=self.winfo_toplevel())
            return

        # 載入腳本屬性
        self._name_entry.delete(0, "end")
        self._name_entry.insert(0, str(data.get("name", "")))

        ctrl_idx = int(data.get("controller", 0))
        ctrl_opts = [f"控制器 {i + 1}" for i in range(self._controller_count)]
        self._ctrl_combo.set(
            ctrl_opts[ctrl_idx] if ctrl_idx < len(ctrl_opts) else ctrl_opts[0]
        )

        self._loop_var.set("on" if data.get("loop") else "off")

        # 載入動作（過濾掉 _comment 欄位和非 dict 項目）
        actions = [
            {k: v for k, v in a.items() if not k.startswith("_")}
            for a in data.get("actions", [])
            if isinstance(a, dict) and "type" in a
        ]
        self._rebuild_rows(actions)

        messagebox.showinfo(
            "載入成功",
            f"腳本「{data.get('name', '未命名')}」載入完畢\n共 {len(actions)} 個動作",
            parent=self.winfo_toplevel(),
        )

    def _save_json(self) -> None:
        """將目前編輯內容儲存為 JSON 檔案。"""
        script = self._build_script_dict()

        safe_name = re.sub(r'[^\w\u4e00-\u9fff\-]', '_', script["name"])
        initial_file = f"{safe_name}.json"

        # 確保 macros 目錄存在
        Path("macros").mkdir(exist_ok=True)

        path = filedialog.asksaveasfilename(
            title="儲存巨集腳本",
            defaultextension=".json",
            filetypes=[("JSON 腳本", "*.json"), ("所有檔案", "*.*")],
            initialdir="macros",
            initialfile=initial_file,
            parent=self.winfo_toplevel(),
        )
        if not path:
            return

        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(script, f, ensure_ascii=False, indent=2)
            messagebox.showinfo(
                "儲存成功",
                f"已儲存至：\n{path}",
                parent=self.winfo_toplevel(),
            )
        except Exception as e:
            messagebox.showerror("儲存失敗", str(e), parent=self.winfo_toplevel())

    def _preview_json(self) -> None:
        """在彈出視窗中顯示目前腳本的格式化 JSON。"""
        script = self._build_script_dict()
        formatted = json.dumps(script, ensure_ascii=False, indent=2)

        win = ctk.CTkToplevel(self.winfo_toplevel())
        win.title(f"JSON 預覽 — {script['name']}")
        win.geometry("560x520")
        win.grab_set()

        win.grid_columnconfigure(0, weight=1)
        win.grid_rowconfigure(0, weight=1)

        textbox = ctk.CTkTextbox(
            win, font=ctk.CTkFont(family="Consolas", size=12),
            wrap="none",
        )
        textbox.grid(row=0, column=0, sticky="nsew", padx=12, pady=(12, 4))
        textbox.insert("0.0", formatted)
        textbox.configure(state="disabled")

        footer = ctk.CTkFrame(win, fg_color="transparent")
        footer.grid(row=1, column=0, sticky="ew", padx=12, pady=(4, 12))

        ctk.CTkLabel(
            footer,
            text=f"{len(script['actions'])} 個動作  ·  共 {len(formatted)} 字元",
            font=ctk.CTkFont(size=11), text_color="gray55",
        ).pack(side="left")

        def _copy():
            win.clipboard_clear()
            win.clipboard_append(formatted)
            copy_btn.configure(text="✓ 已複製")
            win.after(1500, lambda: copy_btn.configure(text="複製"))

        copy_btn = ctk.CTkButton(footer, text="複製", width=70, height=28, command=_copy)
        copy_btn.pack(side="right", padx=(6, 0))

        ctk.CTkButton(
            footer, text="關閉", width=70, height=28,
            fg_color="transparent", border_width=1,
            command=win.destroy,
        ).pack(side="right")
