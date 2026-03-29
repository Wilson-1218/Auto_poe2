"""
主視窗 (AppWindow) - Phase 4：實體手把映射 + HidHide 裝置屏蔽

架構：
  AppWindow (CTk)
  ├── 側邊欄 (CTkFrame)
  │     ├── 啟動/停止模擬按鈕
  │     └── HidHide 裝置屏蔽區塊（開關 + 管理按鈕）
  └── 內容區 (CTkTabview) - 控制器 1 / 控制器 2
        └── ControllerTab
              ├── "鍵盤映射" 子分頁   (keyboard binding 清單 + 新增)
              └── "實體手把映射" 子分頁 (physical binding 清單 + 新增)

執行緒安全：
  - keyboard.hook() 和 PhysicalGamepadListener._run() 皆在各自的背景執行緒。
  - 所有跨執行緒 UI 更新透過 widget.after(0, fn) 排程至主執行緒。
"""

from __future__ import annotations

from tkinter import messagebox
from typing import Callable

import customtkinter as ctk
import keyboard
import re

from core.constants import (
    BUTTON_NAME_TO_CONST,
    BUTTON_NAMES,
    PHYSICAL_BUTTON_CODES,
    PHYSICAL_BUTTON_DISPLAY,
)
from core.gamepad_manager import GamepadManager
from core.hidhide_manager import HidHideManager
from core.mapper import ButtonBinding, InputMapper
from core.physical_gamepad import XINPUT_AVAILABLE, PhysicalGamepadListener
from core.profile_manager import ProfileManager

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

CONTROLLER_COUNT = 2
WINDOW_WIDTH = 980
WINDOW_HEIGHT = 660
SIDEBAR_WIDTH = 230


# ──────────────────────────────────────────────────────────────────────────────
# HidHide 裝置管理視窗
# ──────────────────────────────────────────────────────────────────────────────


class DeviceManagerWindow(ctk.CTkToplevel):
    """
    HidHide 裝置管理視窗。

    改進重點（相較原版）：
      - 裝置清單改用 Windows Registry 直接枚舉，不再呼叫 --dev-gaming
        （原 CLI 指令在 HidHide 1.5.x 某些環境下會掛死）
      - 自動區分 [實體] / [虛擬 ViGEm] 裝置，並以顏色區隔
      - Nintendo Switch（VID=057E）顯示建議提示
      - 顯示目前 HidHide 黑名單狀態（已隱藏 = 紅底標記）
      - 「一鍵隱藏 Switch」快捷按鈕
    """

    _PHYS_COLOR  = ("#1a5c38", "#1a4d30")   # 實體 → 深綠
    _VIRT_COLOR  = ("gray75", "gray22")      # 虛擬 → 灰
    _HIDDEN_BADGE_COLOR = ("#cc3333", "#992222")

    def __init__(self, parent: ctk.CTk, hidhide: HidHideManager) -> None:
        super().__init__(parent)
        self._hidhide = hidhide
        self.title("HidHide 裝置管理")
        self.geometry("700x500")
        self.resizable(True, True)
        self.grab_set()
        self._blacklist: list[str] = []
        self._build_ui()

    # ── UI 建構 ────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # ── 標題列 ─────────────────────────────────────────────────
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 4))
        header.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header, text="遊戲裝置清單",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, padx=(0, 12), sticky="w")

        # 提示
        ctk.CTkLabel(
            header,
            text="綠色 = 實體手把（需隱藏）｜灰色 = 虛擬 ViGEm（毋需隱藏）",
            font=ctk.CTkFont(size=11),
            text_color="gray55",
        ).grid(row=0, column=1, sticky="w")

        # 右側按鈕組
        btn_row = ctk.CTkFrame(header, fg_color="transparent")
        btn_row.grid(row=0, column=2, sticky="e")

        self._auto_btn = ctk.CTkButton(
            btn_row, text="一鍵隱藏 Switch", width=120,
            fg_color=("#1a6644", "#134d33"),
            hover_color=("#22884e", "#1a6644"),
            command=self._auto_hide_switch,
        )
        self._auto_btn.pack(side="left", padx=4)

        ctk.CTkButton(
            btn_row, text="重新整理", width=80,
            command=self._refresh,
        ).pack(side="left", padx=4)

        # ── 裝置捲動清單 ────────────────────────────────────────────
        self._list_frame = ctk.CTkScrollableFrame(self, label_text="")
        self._list_frame.grid(row=1, column=0, sticky="nsew", padx=12, pady=4)
        self._list_frame.grid_columnconfigure(0, weight=1)

        # ── 底部說明 + 關閉 ─────────────────────────────────────────
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", padx=16, pady=(4, 14))
        footer.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            footer,
            text="⚠ 隱藏/取消隱藏 需以管理員身份執行，否則操作會失敗",
            font=ctk.CTkFont(size=11),
            text_color=("#cc8800", "#bb7700"),
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            footer, text="關閉", width=80,
            command=self.destroy,
        ).grid(row=0, column=1, padx=(8, 0))

        self._refresh()

    # ── 資料層 ─────────────────────────────────────────────────────────

    def _refresh(self) -> None:
        """重新枚舉裝置並刷新清單。"""
        for w in self._list_frame.winfo_children():
            w.destroy()

        # 查詢目前黑名單（需管理員，若失敗則空列表）
        self._blacklist = self._hidhide.get_blacklisted_devices()

        devices = self._hidhide.get_gaming_devices()

        if not devices:
            ctk.CTkLabel(
                self._list_frame,
                text="未找到任何遊戲控制器 HID 裝置。\n請確認手把已連接。",
                text_color="gray60",
                justify="center",
            ).pack(pady=20)
            return

        # 排序：實體優先，再依廠商排列
        physical = [d for d in devices if not d["is_virtual"]]
        virtual  = [d for d in devices if d["is_virtual"]]

        # 去重虛擬裝置：每個 IG_XX 只保留一條（歷史殘留記錄太多）
        seen_ig: set[str] = set()
        deduped_virtual: list[dict] = []
        for dev in virtual:
            iid = dev["instance_id"]
            m = re.search(r"IG_([0-9A-Fa-f]+)", iid, re.IGNORECASE)
            ig_key = m.group(0).upper() if m else iid
            if ig_key not in seen_ig:
                seen_ig.add(ig_key)
                deduped_virtual.append(dev)

        if physical:
            ctk.CTkLabel(
                self._list_frame,
                text=f"── 實體手把（{len(physical)} 個）──",
                font=ctk.CTkFont(size=12, weight="bold"),
                text_color=("#1a8a50", "#22bb66"),
            ).pack(anchor="w", padx=8, pady=(8, 2))
            for dev in physical:
                self._render_device_row(dev)

        if deduped_virtual:
            ctk.CTkLabel(
                self._list_frame,
                text=f"── 虛擬手把 ViGEm（{len(deduped_virtual)} 個，通常無需隱藏）──",
                font=ctk.CTkFont(size=11),
                text_color="gray55",
            ).pack(anchor="w", padx=8, pady=(12, 2))
            for dev in deduped_virtual:
                self._render_device_row(dev)

    def _render_device_row(self, dev: dict) -> None:
        name     = dev.get("name", "Unknown Device")
        iid      = dev.get("instance_id", "")
        vendor   = dev.get("vendor", "")
        is_virt  = dev.get("is_virtual", False)
        is_switch = dev.get("vendor") == "Nintendo"
        is_hidden = any(iid.lower() == h.lower() for h in self._blacklist)

        bg = self._VIRT_COLOR if is_virt else self._PHYS_COLOR
        row = ctk.CTkFrame(self._list_frame, fg_color=bg, corner_radius=8)
        row.pack(fill="x", padx=4, pady=3)
        row.grid_columnconfigure(0, weight=1)

        # 裝置名稱列
        name_row = ctk.CTkFrame(row, fg_color="transparent")
        name_row.grid(row=0, column=0, padx=10, pady=(7, 1), sticky="w")

        # 廠商 badge
        if vendor:
            ctk.CTkLabel(
                name_row,
                text=f" {vendor} ",
                font=ctk.CTkFont(size=10, weight="bold"),
                fg_color=("gray60", "gray40"),
                corner_radius=4,
                text_color="white",
            ).pack(side="left", padx=(0, 6))

        # 虛擬/實體 badge
        kind_text  = "虛擬 ViGEm" if is_virt else "實體手把"
        kind_color = ("gray55", "gray40") if is_virt else ("#1a6644", "#134d33")
        ctk.CTkLabel(
            name_row, text=f" {kind_text} ",
            font=ctk.CTkFont(size=10),
            fg_color=kind_color, corner_radius=4, text_color="white",
        ).pack(side="left", padx=(0, 6))

        if is_switch:
            ctk.CTkLabel(
                name_row, text=" 🎮 Switch ",
                font=ctk.CTkFont(size=10, weight="bold"),
                fg_color=("#cc0000", "#991111"), corner_radius=4, text_color="white",
            ).pack(side="left", padx=(0, 6))

        if is_hidden:
            ctk.CTkLabel(
                name_row, text=" ● 已隱藏 ",
                font=ctk.CTkFont(size=10, weight="bold"),
                fg_color=self._HIDDEN_BADGE_COLOR, corner_radius=4, text_color="white",
            ).pack(side="left", padx=(0, 6))

        ctk.CTkLabel(
            name_row, text=name,
            font=ctk.CTkFont(size=12, weight="bold"), anchor="w",
        ).pack(side="left")

        # Instance ID（小字）
        ctk.CTkLabel(
            row, text=iid,
            font=ctk.CTkFont(size=10), text_color="gray60", anchor="w",
        ).grid(row=1, column=0, padx=10, pady=(0, 6), sticky="w")

        # 操作按鈕
        btn_frame = ctk.CTkFrame(row, fg_color="transparent")
        btn_frame.grid(row=0, column=1, rowspan=2, padx=10, pady=6)

        ctk.CTkButton(
            btn_frame, text="隱藏", width=60, height=28,
            fg_color=("#882222", "#661111"),
            hover_color=("#AA2222", "#881818"),
            command=lambda i=iid: self._hide(i),
        ).pack(side="left", padx=2)

        ctk.CTkButton(
            btn_frame, text="取消隱藏", width=80, height=28,
            fg_color="transparent", border_width=1,
            command=lambda i=iid: self._unhide(i),
        ).pack(side="left", padx=2)

    # ── 操作 ────────────────────────────────────────────────────────────

    def _auto_hide_switch(self) -> None:
        """
        自動找出所有 Nintendo（VID=057E）實體裝置並一次隱藏。
        若找不到 Switch，顯示提示訊息。
        """
        devices = self._hidhide.get_gaming_devices()
        switch_devs = [
            d for d in devices
            if d.get("vendor") == "Nintendo" and not d.get("is_virtual")
        ]
        if not switch_devs:
            messagebox.showinfo(
                "找不到 Switch",
                "未在裝置清單中找到 Nintendo（VID=057E）手把。\n"
                "請確認：\n"
                "  1. Switch Pro Controller 已透過 USB 連接\n"
                "  2. 若使用藍牙，也應出現在清單中\n"
                "  3. 若透過 Steam 啟動，Steam 可能已做轉換",
                parent=self,
            )
            return

        ok_count = 0
        for dev in switch_devs:
            if self._hidhide.hide_device(dev["instance_id"]):
                ok_count += 1

        if ok_count:
            messagebox.showinfo(
                "一鍵隱藏 Switch",
                f"已隱藏 {ok_count} 個 Nintendo 裝置。\n"
                "若遊戲仍收到雙重輸入，請重新連接手把或重啟遊戲。",
                parent=self,
            )
        else:
            messagebox.showerror(
                "隱藏失敗",
                "操作失敗，請確認以管理員身份執行程式。",
                parent=self,
            )
        self._refresh()

    def _hide(self, instance_id: str) -> None:
        ok = self._hidhide.hide_device(instance_id)
        msg = "已成功加入隱藏清單。" if ok else "操作失敗，請確認以管理員身份執行。"
        messagebox.showinfo("隱藏裝置", msg, parent=self)
        self._refresh()

    def _unhide(self, instance_id: str) -> None:
        ok = self._hidhide.unhide_device(instance_id)
        msg = "已取消隱藏。" if ok else "操作失敗，請確認以管理員身份執行。"
        messagebox.showinfo("取消隱藏", msg, parent=self)
        self._refresh()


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
    ) -> None:
        super().__init__(parent, fg_color="transparent")

        self.controller_index = controller_index
        self._profiles = profile_manager
        self._on_bindings_changed = on_bindings_changed
        self._on_capture_start = on_capture_start
        self._on_capture_end = on_capture_end

        self._capture_in_progress = False
        self._captured_key: str | None = None
        self._capture_hook: Callable | None = None
        self._hook_fired = [False]

        self._build_ui()

    # ── UI 建構 ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # 頂部 Slot 標籤（啟動模擬後顯示 XInput Slot 編號）
        self._slot_label = ctk.CTkLabel(
            self,
            text=f"控制器 {self.controller_index + 1}",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="gray55",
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
            label_font=ctk.CTkFont(size=12, weight="bold"),
        )
        self._kb_list.grid(row=0, column=0, sticky="nsew", padx=8, pady=(8, 4))

        add_card = ctk.CTkFrame(parent, corner_radius=10)
        add_card.grid(row=1, column=0, sticky="ew", padx=8, pady=(4, 8))
        add_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            add_card, text="新增 / 修改鍵盤綁定",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=14, pady=(10, 6))

        ctk.CTkLabel(add_card, text="鍵盤按鍵：").grid(
            row=1, column=0, padx=(14, 6), pady=6, sticky="w"
        )
        self._capture_btn = ctk.CTkButton(
            add_card, text="點擊後按任意鍵", width=185, height=34,
            command=self._start_capture,
        )
        self._capture_btn.grid(row=1, column=1, padx=6, pady=6, sticky="w")
        self._cap_default_fg = self._capture_btn.cget("fg_color")
        self._cap_default_hover = self._capture_btn.cget("hover_color")

        ctk.CTkLabel(add_card, text="手把按鍵：").grid(
            row=2, column=0, padx=(14, 6), pady=6, sticky="w"
        )
        self._kb_btn_combo = ctk.CTkComboBox(
            add_card, values=BUTTON_NAMES, width=185, height=34
        )
        self._kb_btn_combo.set("A")
        self._kb_btn_combo.grid(row=2, column=1, padx=6, pady=6, sticky="w")

        ctk.CTkButton(
            add_card, text="新增", width=80, height=76,
            command=self._add_kb_binding,
        ).grid(row=1, column=2, rowspan=2, padx=(6, 14), pady=6)

        self._refresh_kb_bindings()

    # ── 實體手把映射子分頁 ────────────────────────────────────────────

    def _build_physical_tab(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=1)

        # 可用性提示
        if not XINPUT_AVAILABLE:
            ctk.CTkLabel(
                parent,
                text="⚠  無法載入 XInput DLL\n（需要 Windows + DirectX Runtime）",
                font=ctk.CTkFont(size=12),
                text_color=("#BB8800", "#FFCC44"),
                justify="center",
            ).pack(expand=True)
            return

        self._phys_list = ctk.CTkScrollableFrame(
            parent, label_text="  目前實體手把映射",
            label_font=ctk.CTkFont(size=12, weight="bold"),
        )
        self._phys_list.grid(row=0, column=0, sticky="nsew", padx=8, pady=(8, 4))

        add_card = ctk.CTkFrame(parent, corner_radius=10)
        add_card.grid(row=1, column=0, sticky="ew", padx=8, pady=(4, 8))
        add_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            add_card, text="新增 / 修改實體手把映射",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=14, pady=(10, 6))

        ctk.CTkLabel(add_card, text="實體按鍵：").grid(
            row=1, column=0, padx=(14, 6), pady=6, sticky="w"
        )
        self._phys_src_combo = ctk.CTkComboBox(
            add_card, values=PHYSICAL_BUTTON_CODES, width=185, height=34
        )
        self._phys_src_combo.set(PHYSICAL_BUTTON_CODES[0])
        self._phys_src_combo.grid(row=1, column=1, padx=6, pady=6, sticky="w")

        ctk.CTkLabel(add_card, text="虛擬按鍵：").grid(
            row=2, column=0, padx=(14, 6), pady=6, sticky="w"
        )
        self._phys_btn_combo = ctk.CTkComboBox(
            add_card, values=BUTTON_NAMES, width=185, height=34
        )
        self._phys_btn_combo.set("A")
        self._phys_btn_combo.grid(row=2, column=1, padx=6, pady=6, sticky="w")

        ctk.CTkButton(
            add_card, text="新增", width=80, height=76,
            command=self._add_phys_binding,
        ).grid(row=1, column=2, rowspan=2, padx=(6, 14), pady=6)

        self._refresh_phys_bindings()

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
                text_color="gray60", font=ctk.CTkFont(size=12),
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
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color=("gray78", "gray30"), corner_radius=6,
            width=90, anchor="center",
        ).pack(side="left", padx=(8, 4), pady=7)

        ctk.CTkLabel(
            row, text="→", text_color="gray60", font=ctk.CTkFont(size=14)
        ).pack(side="left", padx=4)

        ctk.CTkLabel(
            row, text=f"  {dst_text}  ",
            font=ctk.CTkFont(size=13),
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
            font=ctk.CTkFont(size=12, weight="bold"),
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
                text_color="gray60", font=ctk.CTkFont(size=12),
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
        if not selected or selected not in BUTTON_NAME_TO_CONST:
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
# AppWindow
# ──────────────────────────────────────────────────────────────────────────────


class AppWindow(ctk.CTk):
    """
    應用程式主視窗（Phase 4）。

    整合：
      - GamepadManager     (虛擬 Xbox 360 手把，延遲初始化)
      - InputMapper        (鍵盤 + 實體手把映射)
      - PhysicalGamepadListener (實體手把事件監聽)
      - HidHideManager     (裝置屏蔽，HidHide CLI 封裝)
      - ProfileManager     (設定讀寫 config/profiles.json)
    """

    def __init__(self) -> None:
        super().__init__()
        self.title("Virtual Gamepad Simulator")
        self.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        self.minsize(740, 540)

        self._manager: GamepadManager | None = None
        self._mapper: InputMapper | None = None
        self._physical_listener: PhysicalGamepadListener | None = None
        self._is_running: bool = False

        self._profiles = ProfileManager()
        self._profiles.load()

        self._hidhide = HidHideManager()

        # 在 ViGEm 初始化前先掃描實體手把槽位（ViGEm 會佔用低編號槽位）
        self._physical_slots_pre_vgem: list[int] = (
            PhysicalGamepadListener.scan_connected_controllers()
            if XINPUT_AVAILABLE else []
        )

        self._build_layout()
        self._rescan_physical()
        self._apply_saved_hidhide_state()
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
        frame.grid_rowconfigure(10, weight=1)

        # 標題
        ctk.CTkLabel(
            frame, text="Virtual Gamepad",
            font=ctk.CTkFont(size=16, weight="bold"), anchor="w",
        ).grid(row=0, column=0, padx=16, pady=(22, 2), sticky="w")
        ctk.CTkLabel(
            frame, text="Simulator  ·  Phase 4",
            font=ctk.CTkFont(size=10), text_color="gray55", anchor="w",
        ).grid(row=1, column=0, padx=16, pady=(0, 10), sticky="w")

        ctk.CTkFrame(frame, height=1, fg_color="gray30").grid(
            row=2, column=0, sticky="ew", padx=14, pady=4
        )

        # 模擬狀態
        status_row = ctk.CTkFrame(frame, fg_color="transparent")
        status_row.grid(row=3, column=0, padx=14, pady=(12, 4), sticky="w")
        ctk.CTkLabel(status_row, text="狀態 ").pack(side="left")
        self._status_dot = ctk.CTkLabel(
            status_row, text="●", font=ctk.CTkFont(size=15),
            text_color=("#CC2222", "#FF4444"),
        )
        self._status_dot.pack(side="left")
        self._status_label = ctk.CTkLabel(
            status_row, text=" 已停止",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("#CC2222", "#FF4444"),
        )
        self._status_label.pack(side="left")

        # 啟動/停止按鈕
        self._start_btn = ctk.CTkButton(
            frame, text="▶  啟動模擬",
            font=ctk.CTkFont(size=14, weight="bold"),
            height=52, corner_radius=10,
            command=self._toggle_simulation,
        )
        self._start_btn.grid(row=4, column=0, padx=14, pady=(6, 2), sticky="ew")
        self._btn_default_fg = self._start_btn.cget("fg_color")
        self._btn_default_hover = self._start_btn.cget("hover_color")

        ctk.CTkLabel(
            frame, text="管理 2 個虛擬 Xbox 360 手把",
            font=ctk.CTkFont(size=10), text_color="gray55",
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
            font=ctk.CTkFont(size=12, weight="bold"), anchor="w",
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            phys_row, text="重新偵測", width=72, height=24,
            font=ctk.CTkFont(size=10),
            command=self._do_rescan,
        ).grid(row=0, column=1, sticky="e")

        self._phys_status_label = ctk.CTkLabel(
            frame, text="正在偵測…",
            font=ctk.CTkFont(size=10), text_color="gray55", anchor="w",
        )
        self._phys_status_label.grid(row=8, column=0, padx=14, pady=(0, 6), sticky="w")

        # ── HidHide 區塊 ─────────────────────────────────────────────
        ctk.CTkFrame(frame, height=1, fg_color="gray30").grid(
            row=9, column=0, sticky="ew", padx=14, pady=4
        )

        ctk.CTkLabel(
            frame, text="裝置屏蔽 (HidHide)",
            font=ctk.CTkFont(size=12, weight="bold"), anchor="w",
        ).grid(row=10, column=0, padx=14, pady=(8, 4), sticky="w")

        # HidHide 狀態標籤
        hh_status_text = (
            "✓ HidHide 已就緒" if self._hidhide.available
            else "✗ HidHide 未安裝"
        )
        hh_status_color = (
            ("#1E8C38", "#33CC55") if self._hidhide.available
            else ("#888888", "#AAAAAA")
        )
        ctk.CTkLabel(
            frame, text=hh_status_text,
            font=ctk.CTkFont(size=10), text_color=hh_status_color,
        ).grid(row=11, column=0, padx=14, pady=(0, 6), sticky="w")

        # 開關
        hh_switch_row = ctk.CTkFrame(frame, fg_color="transparent")
        hh_switch_row.grid(row=12, column=0, padx=14, pady=2, sticky="w")
        ctk.CTkLabel(
            hh_switch_row, text="啟用屏蔽", font=ctk.CTkFont(size=12)
        ).pack(side="left", padx=(0, 8))
        self._hidhide_var = ctk.StringVar(value="off")
        self._hidhide_switch = ctk.CTkSwitch(
            hh_switch_row,
            text="",
            variable=self._hidhide_var,
            onvalue="on", offvalue="off",
            command=self._toggle_hidhide,
            state="normal" if self._hidhide.available else "disabled",
        )
        self._hidhide_switch.pack(side="left")

        # 管理裝置按鈕
        ctk.CTkButton(
            frame, text="管理隱藏裝置…", height=32,
            fg_color="transparent", border_width=1,
            state="normal" if self._hidhide.available else "disabled",
            command=self._open_device_manager,
        ).grid(row=13, column=0, padx=14, pady=(4, 8), sticky="ew")

        # 注意事項
        warn = ctk.CTkFrame(frame, fg_color=("gray82", "gray20"), corner_radius=8)
        warn.grid(row=14, column=0, padx=12, pady=(4, 12), sticky="ew")
        ctk.CTkLabel(
            warn,
            text="⚠  需要 ViGEm Bus Driver\n    以及系統管理員權限",
            font=ctk.CTkFont(size=10), text_color=("gray40", "gray58"),
            justify="left",
        ).pack(padx=10, pady=8, anchor="w")

        return frame

    def _build_content(self) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, corner_radius=12)
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)

        tab_view = ctk.CTkTabview(frame, corner_radius=8)
        tab_view.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)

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
            on_button_event=self._mapper._on_physical_event,
            on_analog_event=self._mapper._on_physical_analog,
            gamepad_index=phys_slot,
        )
        self._mapper.set_physical_listener(self._physical_listener)

        self._reload_all_bindings()
        self._mapper.start()
        self._is_running = True
        self._update_virtual_slot_labels()
        self._update_status_ui()

    def _stop_simulation(self) -> None:
        for tab in self._controller_tabs:
            if tab._capture_in_progress:
                tab.force_cancel_capture()

        if self._mapper:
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

    def _reload_all_bindings(self) -> None:
        """從 ProfileManager 整合所有鍵盤和實體手把映射，同步至 InputMapper。"""
        if self._mapper is None:
            return

        # 鍵盤映射
        kb_bindings: dict[str, ButtonBinding] = {}
        for ci in range(CONTROLLER_COUNT):
            for b in self._profiles.get_bindings(ci):
                key = b["key"]
                btn = b["button"]
                if btn in BUTTON_NAME_TO_CONST:
                    kb_bindings[key] = ButtonBinding(
                        controller_index=ci,
                        button=BUTTON_NAME_TO_CONST[btn],
                    )
        self._mapper.reload_bindings(kb_bindings)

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
            green = ("#1E9E40", "#33DD66")
            self._status_dot.configure(text_color=green)
            self._status_label.configure(text=" 執行中", text_color=green)
            self._start_btn.configure(
                text="⏹  停止模擬",
                fg_color=("#992222", "#771A1A"),
                hover_color=("#BB2A2A", "#992020"),
            )
        else:
            red = ("#CC2222", "#FF4444")
            self._status_dot.configure(text_color=red)
            self._status_label.configure(text=" 已停止", text_color=red)
            self._start_btn.configure(
                text="▶  啟動模擬",
                fg_color=self._btn_default_fg,
                hover_color=self._btn_default_hover,
            )

    # ── HidHide 控制 ──────────────────────────────────────────────────

    def _apply_saved_hidhide_state(self) -> None:
        """啟動時根據 profiles.json 中儲存的設定，自動開關 HidHide。"""
        settings = self._profiles.get_hidhide_settings()
        if settings.get("cloaking_on_start") and self._hidhide.available:
            ok = self._hidhide.setup()
            if ok:
                self._hidhide_var.set("on")
                self._hidhide_switch.select()

    def _toggle_hidhide(self) -> None:
        if self._hidhide_var.get() == "on":
            ok = self._hidhide.setup()
            if not ok:
                messagebox.showerror(
                    "HidHide 錯誤",
                    "啟用 Cloaking 失敗。\n請確認以系統管理員身份執行，並確認 HidHide 已正確安裝。",
                    parent=self,
                )
                self._hidhide_var.set("off")
                self._hidhide_switch.deselect()
        else:
            self._hidhide.cleanup()

        # 儲存偏好設定
        settings = self._profiles.get_hidhide_settings()
        settings["cloaking_on_start"] = (self._hidhide_var.get() == "on")
        self._profiles.set_hidhide_settings(settings)

    def _open_device_manager(self) -> None:
        DeviceManagerWindow(self, self._hidhide)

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
        self._stop_simulation()
        self._hidhide.cleanup()
        self.destroy()
