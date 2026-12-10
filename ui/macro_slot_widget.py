"""單一巨集執行槽位 UI 元件。"""
from __future__ import annotations

from typing import Callable

import customtkinter as ctk
from tkinter import filedialog, messagebox

from automation.macro_engine import MacroAction, MacroEngine, MacroScript
from core.constants import PHYSICAL_BUTTON_DISPLAY, PHYSICAL_DISPLAY_TO_CODE
from core.controller_gate import ControllerGate
from core.feedback_sound import play_macro_off, play_macro_on
from core.gamepad_manager import GamepadManager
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
        controller_gate: ControllerGate | None = None,
        pause_follow_for_controller: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(parent, corner_radius=10, fg_color=("gray88", "gray20"))
        self._slot_index = slot_index
        self._controller_count = controller_count
        self._on_remove = on_remove
        self._on_hotkey_capture_start = on_hotkey_capture_start
        self._on_hotkey_capture_end = on_hotkey_capture_end
        self._controller_gate = controller_gate
        self._pause_follow_for_controller = pause_follow_for_controller
        self._claimed_controller: int | None = None

        self._engine: MacroEngine | None = None
        self._manager: GamepadManager | None = None
        self._script_path: str | None = None   # 已選取的腳本路徑（跨模擬啟停保留）
        self._script: MacroScript | None = None

        # 熱鍵捕獲狀態
        self._hotkey_str: str | None = None
        self._hk_capture_session: KeyboardCaptureSession | None = None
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

        self._slot_badge = ctk.CTkLabel(
            header,
            text=f" #{self._slot_index + 1} ",
            font=FONT_MONO,
            fg_color=("gray55", "gray38"),
            corner_radius=4,
            text_color="white",
        )
        self._slot_badge.grid(row=0, column=0, padx=(0, 8))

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
            hk_row, text="（模擬啟動後）",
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
        if hasattr(self, "_slot_badge"):
            self._slot_badge.configure(text=f" #{self._slot_index + 1} ")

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
            was_running = self._engine.is_running
            self._engine.stop()
            if was_running:
                play_macro_off()
            self._refresh_ui()
        else:
            self._on_play()

    # ── 熱鍵捕獲 ─────────────────────────────────────────────────────────

    def _start_hk_capture(self) -> None:
        session = self._hk_capture_session
        if session is not None and session.active:
            return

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

        self._hk_capture_session = KeyboardCaptureSession(
            on_key=self._finalize_hk_capture,
            schedule=lambda fn: self.after(0, fn),
        )
        self._hk_capture_session.start()

    def _finalize_hk_capture(self, key: str) -> None:
        self._hotkey_str = key.lower().strip()
        self._update_hk_ui()

        if self._on_hotkey_capture_end:
            self._on_hotkey_capture_end()
        if self.on_hotkey_changed:
            self.on_hotkey_changed(self._hotkey_str)

    def _cancel_hk_capture(self) -> None:
        if self._hk_capture_session is not None:
            self._hk_capture_session.cancel()
            self._hk_capture_session = None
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
        if self._controller_gate is not None:
            self._controller_gate.claim(
                ctrl_override,
                "macro",
                f"macro_{self._slot_index}",
                on_evict=lambda: self.after(0, self._on_stop),
            )
            self._claimed_controller = ctrl_override
            if self._pause_follow_for_controller is not None:
                self._pause_follow_for_controller(ctrl_override)
        try:
            self._engine.start(controller_override=ctrl_override)
            play_macro_on()
            self._refresh_ui()
        except RuntimeError as e:
            if self._controller_gate is not None and self._claimed_controller is not None:
                self._controller_gate.release(
                    self._claimed_controller, "macro", f"macro_{self._slot_index}"
                )
                self._claimed_controller = None
            messagebox.showerror("啟動失敗", str(e), parent=self.winfo_toplevel())

    def _on_pause(self) -> None:
        if self._engine:
            self._engine.pause()
            self._refresh_ui()

    def _on_stop(self, *, play_sound: bool = True) -> None:
        if self._engine:
            was_running = self._engine.is_running
            self._engine.stop()
            if play_sound and was_running:
                play_macro_off()
            if self._controller_gate is not None and self._claimed_controller is not None:
                self._controller_gate.release(
                    self._claimed_controller, "macro", f"macro_{self._slot_index}"
                )
                self._claimed_controller = None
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
        play_macro_off()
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
