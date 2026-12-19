"""
ui/macro_page.py
PySide6 Qt6 巨集中心 v3（清爽 2 欄巨集槽總管 ＋ 獨立彈出式雙軌時間軸工作台）：
  - 頂部 1 列精簡全局熱鍵摘要條 ＋ 「⌨ 設定全域熱鍵」彈窗（告別下拉選單截字）
  - 主畫面：寬敞 2 欄巨集槽卡片牆（最多 8 槽），每張卡清楚呈現燈號、觸發模式、跟隨協同策略、熱鍵、手把組合鍵與「✎ 編輯」
  - 彈出式雙軌時間軸工作台（MacroEditorDialog）：
      • 點任一槽位「✎ 編輯」或頂部「🎹 開啟編輯器」即彈出 1080×740 寬敞工作視窗
      • 支援屬性、5 種觸發模式、獨立「跟隨協同策略」、實體手把分軌疊錄、時間軸拖曳與步驟行內編輯
      • 「💾 儲存並熱套用」：存檔瞬間自動熱更新對應槽位，不中斷自動跟隨執行緒！
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from automation.macro_engine import (
    ACTIVE_TRIGGER_CHOICES,
    FOLLOW_POLICY_LABELS,
    FOLLOW_POLICY_SHORT,
    TARGET_LABELS,
    TRIGGER_MODE_LABELS,
    VALID_FOLLOW_POLICIES,
    VALID_TARGETS,
    VALID_TRIGGER_MODES,
    MacroAction,
    MacroEngine,
    compute_action_spans,
    target_from_controller_index,
    total_timeline_ms,
)
from core.constants import MACRO_VALID_BUTTONS
from core.controller_gate import ControllerGate
from core.feedback_sound import play_macro_off, play_macro_on
from core.gamepad_manager import GamepadManager
from core.hotkey_capture import KeyboardCaptureSession
from core.hotkey_spec import (
    format_hotkey_display,
    is_pad_hotkey,
    normalize_hotkey_spec,
    pad_hotkey_dropdown_items,
)
from core.paths import app_base_dir
from ui.dual_track_timeline import DualTrackTimelineWidget
from ui.qt_utils import (
    MainThreadDispatcher,
    make_card,
    make_label,
    repolish,
    set_button_variant,
)

_MAX_MACRO_SLOTS = 8
_MACRO_TOGGLE_COOLDOWN_SEC = 0.35  # 巨集開關短冷卻（避免長按連發或背鍵微抖動造成連續開關）

_ACTION_LABELS: dict[str, str] = {
    "button_press": "按壓",
    "button_hold": "按住",
    "button_release": "放開",
    "joystick": "搖桿",
    "trigger": "板機",
    "wait": "等待",
}

_SLOT_TARGET_CHOICES: list[tuple[str | None, str]] = [
    (None, "依腳本"),
    ("p1", "P1"),
    ("p2", "P2"),
    ("both", "P1+P2"),
    ("active", "主控"),
    ("companion", "副手"),
]

_TARGET_SHORT_MAP: dict[str, str] = {
    "p1": "P1",
    "p2": "P2",
    "both": "P1+P2",
    "active": "主控",
    "companion": "副手",
}


class GlobalHotkeyRow(QWidget):
    """全局熱鍵設定列（置於全域熱鍵設定彈窗內，完整寬度絕不截字）。"""

    def __init__(
        self,
        title: str,
        *,
        dispatcher: MainThreadDispatcher,
        on_changed: Callable[[str | None], None],
        on_capture_start: Callable[[], None],
        on_capture_end: Callable[[], None],
        on_display_updated: Callable[[], None] | None = None,
        hint: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._dispatcher = dispatcher
        self._on_changed = on_changed
        self._on_capture_start = on_capture_start
        self._on_capture_end = on_capture_end
        self._on_display_updated = on_display_updated
        self._spec: str | None = None
        self._remark_text: str = ""
        self._session: KeyboardCaptureSession | None = None
        self._suppress = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 4, 0, 4)
        outer.setSpacing(6)

        lay = QHBoxLayout()
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        lbl = make_label(title, "h2")
        lbl.setFixedWidth(104)
        lay.addWidget(lbl)

        self._btn = QPushButton("未設")
        self._btn.setMinimumWidth(96)
        self._btn.setMinimumHeight(32)
        self._btn.setToolTip(f"點擊後按下鍵盤按鍵設定「{title}」熱鍵")
        self._btn.clicked.connect(self._start_capture)
        lay.addWidget(self._btn)

        self._clr = QPushButton("✕")
        self._clr.setFixedSize(30, 30)
        self._clr.setToolTip(f"清除「{title}」熱鍵")
        set_button_variant(self._clr, "icon")
        self._clr.clicked.connect(self._clear)
        lay.addWidget(self._clr)

        self._pad = QComboBox()
        self._pad.setMinimumWidth(200)
        self._pad.setMinimumHeight(32)
        self._pad.setToolTip(f"也可直接從手把按鈕綁定「{title}」")
        for spec_val, disp in pad_hotkey_dropdown_items():
            self._pad.addItem(disp, spec_val)
        self._pad.currentIndexChanged.connect(self._on_pad_changed)
        lay.addWidget(self._pad, 1)
        outer.addLayout(lay)

        sub = QHBoxLayout()
        sub.setContentsMargins(112, 0, 0, 0)
        sub.setSpacing(8)
        if hint:
            hint_lbl = make_label(hint, "muted")
            hint_lbl.setMinimumHeight(18)
            sub.addWidget(hint_lbl)
        self._remark_lbl = make_label("", "gold")
        self._remark_lbl.setMinimumHeight(18)
        self._remark_lbl.setVisible(False)
        sub.addWidget(self._remark_lbl)
        sub.addStretch()
        outer.addLayout(sub)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def get_value(self) -> str | None:
        return self._spec

    def get_remark(self) -> str:
        return self._remark_text

    def set_remark(self, text: str | None) -> None:
        self._remark_text = str(text).strip() if text else ""
        if self._remark_text:
            self._remark_lbl.setText(f"🎮 {self._remark_text}")
            self._remark_lbl.setVisible(True)
        else:
            self._remark_lbl.setText("")
            self._remark_lbl.setVisible(False)
        if self._on_display_updated is not None:
            self._on_display_updated()

    def set_value(self, spec: str | None) -> None:
        self._spec = normalize_hotkey_spec(spec) if spec else None
        self._refresh()

    def _refresh(self) -> None:
        self._suppress = True
        try:
            if self._spec:
                self._btn.setText(f"[{format_hotkey_display(self._spec)}]")
                self._clr.setEnabled(True)
            else:
                self._btn.setText("未設")
                self._clr.setEnabled(False)
            set_button_variant(self._btn, "")
            target = self._spec if (self._spec and is_pad_hotkey(self._spec)) else ""
            idx = self._pad.findData(target)
            self._pad.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self._suppress = False
        if self._on_display_updated is not None:
            self._on_display_updated()

    def _start_capture(self) -> None:
        if self._session is not None and self._session.active:
            return
        self._on_capture_start()
        self._btn.setText("請按鍵…")
        set_button_variant(self._btn, "capture")
        self._session = KeyboardCaptureSession(
            on_key=self._finish_capture,
            schedule=self._dispatcher.post,
        )
        self._session.start()

    def _finish_capture(self, key_str: str) -> None:
        self._on_capture_end()
        norm = normalize_hotkey_spec(key_str)
        self._spec = norm if norm else None
        self._refresh()
        self._on_changed(self._spec)

    def _clear(self) -> None:
        self._spec = None
        self._refresh()
        self._on_changed(None)

    def _on_pad_changed(self, idx: int) -> None:
        if self._suppress:
            return
        val = self._pad.itemData(idx)
        self._spec = normalize_hotkey_spec(val) if val else None
        self._refresh()
        self._on_changed(self._spec)


class MacroSlotCard(QFrame):
    """巨集槽位戰術卡（2 欄寬敞版）：顯示燈號、模式、跟隨協同策略、熱鍵與「✎ 編輯」彈窗入口。"""

    def __init__(
        self,
        slot_index: int,
        *,
        dispatcher: MainThreadDispatcher,
        get_active_player: Callable[[], int],
        on_remove: Callable[[MacroSlotCard], None],
        on_capture_start: Callable[[], None],
        on_capture_end: Callable[[], None],
        controller_gate: ControllerGate | None = None,
        on_macro_cycle_start: Callable[[str, set[int], bool], None] | None = None,
        on_macro_cycle_end: Callable[[str, set[int]], None] | None = None,
        on_edit_script: Callable[[str], None] | None = None,
        on_select_slot: Callable[[MacroSlotCard], None] | None = None,
        on_open_editor: Callable[[MacroSlotCard], None] | None = None,
        on_status_changed: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._slot_index = slot_index
        self._dispatcher = dispatcher
        self._get_active_player = get_active_player
        self._on_remove = on_remove
        self._on_capture_start = on_capture_start
        self._on_capture_end = on_capture_end
        self._controller_gate = controller_gate
        self._on_macro_cycle_start = on_macro_cycle_start
        self._on_macro_cycle_end = on_macro_cycle_end
        self._on_edit_script = on_edit_script
        self._on_select_slot = on_select_slot
        self._on_open_editor = on_open_editor
        self._on_status_changed = on_status_changed

        self._engine: MacroEngine | None = None
        self._script_path: str | None = None
        self._script_name: str = ""
        self._trigger_mode: str = "once"
        self._interval_sec: float = 0.0
        self._script_target: str = "p1"
        self._script_trig_btns: list[str] = ["RT"]
        self._script_trig_style: str = "press"
        self._follow_policy: str = "auto_yield"
        self._script_has_joystick: bool = False
        self._target_override: str | None = None
        self._hotkey_str: str | None = None
        self._hk_session: KeyboardCaptureSession | None = None
        self._suppress_ui = False
        self._selected = False
        self._countdown_rem: float = 0.0
        self._armed_waiting: bool = False
        self._last_status_dot: str = "idle"
        self._last_toggle_ts: float = 0.0
        self._toggle_cooldown_sec: float = _MACRO_TOGGLE_COOLDOWN_SEC

        self.on_hotkey_changed: Callable[[str | None], None] | None = None
        self.on_script_path_changed: Callable[[str | None], None] | None = None
        self.on_target_changed: Callable[[str | None], None] | None = None

        self.setProperty("card", "elev")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._build_ui()
        self._apply_selection_style()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._on_select_slot is not None:
            self._on_select_slot(self)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._open_editor_popup()
        super().mouseDoubleClickEvent(event)

    def _open_editor_popup(self) -> None:
        if self._on_open_editor is not None:
            self._on_open_editor(self)
        elif self._on_select_slot is not None:
            self._on_select_slot(self)

    def set_selected(self, selected: bool) -> None:
        if self._selected == selected:
            return
        self._selected = selected
        self._apply_selection_style()

    def _apply_selection_style(self) -> None:
        if self._selected:
            self.setStyleSheet(
                "MacroSlotCard { background-color: #1F2430; border: 1px solid #D8A956; border-radius: 10px; }"
            )
        else:
            self.setStyleSheet(
                "MacroSlotCard { background-color: #181D27; border: 1px solid #262D3B; border-radius: 10px; }"
                "MacroSlotCard:hover { border-color: #3E485E; }"
            )

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(9)

        # Row 1: 狀態燈 + 編號名稱 + ✎ 編輯 + 播放/暫停/停止 + 刪除
        r1 = QHBoxLayout()
        r1.setSpacing(6)

        self._dot_lbl = QLabel("●")
        self._dot_lbl.setStyleSheet("color: #475569; font-size: 13px;")
        r1.addWidget(self._dot_lbl)

        self._title_lbl = make_label(f"#{self._slot_index + 1} 未載入腳本", "h2")
        self._title_lbl.setMinimumWidth(110)
        r1.addWidget(self._title_lbl, 1)

        edit_btn = QPushButton("✎ 編輯")
        set_button_variant(edit_btn, "ghost")
        edit_btn.setToolTip("開啟彈出式「雙軌時間軸工作台」編輯此巨集（雙擊卡片亦可開啟）")
        edit_btn.clicked.connect(self._open_editor_popup)
        r1.addWidget(edit_btn)

        self._play_btn = QPushButton("▶")
        self._play_btn.setFixedSize(30, 28)
        set_button_variant(self._play_btn, "success")
        self._play_btn.setStyleSheet("padding: 0px; font-size: 12px;")
        self._play_btn.setToolTip("啟動／執行此巨集槽")
        self._play_btn.setEnabled(False)
        self._play_btn.clicked.connect(self._on_play)
        r1.addWidget(self._play_btn)

        self._pause_btn = QPushButton("⏸")
        self._pause_btn.setFixedSize(30, 28)
        set_button_variant(self._pause_btn, "icon")
        self._pause_btn.setToolTip("暫停／繼續執行")
        self._pause_btn.setEnabled(False)
        self._pause_btn.clicked.connect(self._on_pause)
        r1.addWidget(self._pause_btn)

        self._stop_btn = QPushButton("⏹")
        self._stop_btn.setFixedSize(30, 28)
        set_button_variant(self._stop_btn, "danger")
        self._stop_btn.setStyleSheet("padding: 0px; font-size: 12px;")
        self._stop_btn.setToolTip("停止此巨集槽")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(lambda: self.stop(play_sound=True))
        r1.addWidget(self._stop_btn)

        del_btn = QPushButton("✕")
        del_btn.setFixedSize(28, 28)
        del_btn.setToolTip("移除此巨集槽")
        set_button_variant(del_btn, "icon")
        del_btn.clicked.connect(lambda: self._on_remove(self))
        r1.addWidget(del_btn)
        root.addLayout(r1)

        # Row 2: 狀態徽章（目標軌 / 觸發模式 / 跟隨協同 / 狀態文字 / 外鍵備忘）
        r2 = QHBoxLayout()
        r2.setSpacing(7)
        self._target_badge = make_label("P1", "p1_badge")
        r2.addWidget(self._target_badge)

        self._mode_badge = make_label("單次", "keycap")
        r2.addWidget(self._mode_badge)

        self._policy_badge = make_label("⚡ 智慧協同", "muted")
        self._policy_badge.setToolTip("巨集與自動跟隨的協同策略（絕不砍掉自動跟隨執行緒）")
        r2.addWidget(self._policy_badge)

        self._status_lbl = make_label("待命", "muted")
        r2.addWidget(self._status_lbl, 1)

        self._remark_lbl = make_label("", "gold")
        self._remark_lbl.setVisible(False)
        r2.addWidget(self._remark_lbl)
        root.addLayout(r2)

        # Row 3: 寬敞熱鍵設定 + 手把組合鍵 + 目標覆寫 + 載入檔案（絕不截字）
        r3 = QHBoxLayout()
        r3.setSpacing(6)

        self._hk_btn = QPushButton("熱鍵")
        self._hk_btn.setMinimumWidth(74)
        self._hk_btn.setToolTip("點擊設定鍵盤觸發熱鍵")
        self._hk_btn.clicked.connect(self._start_hk_capture)
        r3.addWidget(self._hk_btn)

        self._hk_clr = QPushButton("✕")
        self._hk_clr.setFixedSize(26, 26)
        self._hk_clr.setToolTip("清除熱鍵")
        set_button_variant(self._hk_clr, "icon")
        self._hk_clr.clicked.connect(self._clear_hk)
        r3.addWidget(self._hk_clr)

        self._pad_combo = QComboBox()
        self._pad_combo.setMinimumWidth(148)
        self._pad_combo.setToolTip("也可直接從實體手把按鈕觸發")
        for spec_val, disp in pad_hotkey_dropdown_items():
            self._pad_combo.addItem(disp, spec_val)
        self._pad_combo.currentIndexChanged.connect(self._on_pad_hk_changed)
        r3.addWidget(self._pad_combo, 1)

        self._target_combo = QComboBox()
        self._target_combo.setMinimumWidth(90)
        self._target_combo.setToolTip("覆寫執行對象（選「依腳本」則跟隨腳本本身設定）")
        for val, lbl in _SLOT_TARGET_CHOICES:
            self._target_combo.addItem(lbl, val)
        self._target_combo.currentIndexChanged.connect(self._on_target_combo_changed)
        r3.addWidget(self._target_combo)

        load_btn = QPushButton("📂 載入")
        set_button_variant(load_btn, "ghost")
        load_btn.setToolTip("為此槽位選擇既有 JSON 腳本檔案")
        load_btn.clicked.connect(self._pick_script)
        r3.addWidget(load_btn)
        root.addLayout(r3)

        # Row 4: 迷你進度條
        self._prog = QProgressBar()
        self._prog.setTextVisible(False)
        self._prog.setFixedHeight(4)
        self._prog.setRange(0, 100)
        self._prog.setValue(0)
        root.addWidget(self._prog)

    # ── 公開屬性與介面（相容 AppWindow）──────────────────────────────────

    @property
    def slot_index(self) -> int:
        return self._slot_index

    @property
    def is_running(self) -> bool:
        return self._engine is not None and self._engine.is_running

    @property
    def script_path(self) -> str | None:
        return self._script_path

    @property
    def is_hold_mode(self) -> bool:
        return self._trigger_mode == "hold"

    def should_yield_follow(self) -> bool:
        if self._engine is not None:
            return self._engine.should_yield_follow()
        if self._follow_policy == "coexist":
            return False
        if self._follow_policy == "always_yield":
            return True
        return self._script_has_joystick

    def update_slot_number(self, new_index: int) -> None:
        self._slot_index = new_index
        self._refresh_header_and_badges()

    def set_remark(self, text: str | None) -> None:
        if text:
            self._remark_lbl.setText(f"🎮 {text}")
            self._remark_lbl.setVisible(True)
        else:
            self._remark_lbl.setText("")
            self._remark_lbl.setVisible(False)

    def get_hotkey(self) -> str | None:
        return self._hotkey_str

    def set_hotkey_display(self, key_str: str | None) -> None:
        self._hotkey_str = normalize_hotkey_spec(key_str) if key_str else None
        self._refresh_hk_ui()

    def get_target_override(self) -> str | None:
        return self._target_override

    def set_target_override(self, target: str | None) -> None:
        self._target_override = target if target in VALID_TARGETS else None
        self._suppress_ui = True
        try:
            idx = self._target_combo.findData(self._target_override)
            self._target_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self._suppress_ui = False
        self._refresh_header_and_badges()

    def activate(self, manager: GamepadManager) -> None:
        self._engine = MacroEngine(manager, get_active_player=self._get_active_player)
        self._engine.on_progress = lambda cur, tot: self._dispatcher.post(
            lambda c=cur, t=tot: self._on_progress(c, t)
        )
        self._engine.on_finished = lambda: self._dispatcher.post(self._on_finished)
        self._engine.on_error = lambda msg: self._dispatcher.post(
            lambda m=msg: self._on_error(m)
        )
        self._engine.on_countdown = lambda sec: self._dispatcher.post(
            lambda s=sec: self._on_countdown(s)
        )
        self._engine.on_armed = lambda armed: self._dispatcher.post(
            lambda a=armed: self._on_armed(a)
        )
        owner = f"slot_{self._slot_index}"
        self._engine.on_cycle_start = lambda ctrls, oid=owner: self._dispatcher.post(
            lambda c=set(ctrls), o=oid, y=self.should_yield_follow(): (
                self._on_macro_cycle_start(o, c, y) if self._on_macro_cycle_start else None
            )
        )
        self._engine.on_cycle_end = lambda ctrls, oid=owner: self._dispatcher.post(
            lambda c=set(ctrls), o=oid: (
                self._on_macro_cycle_end(o, c) if self._on_macro_cycle_end else None
            )
        )
        if self._script_path:
            self._load_into_engine(self._script_path)
        self._refresh_play_btns()

    def deactivate(self) -> None:
        if self._hk_session is not None:
            self._hk_session.cancel()
            self._hk_session = None
        if self._engine is not None:
            self._engine.stop()
            self._engine = None
        self._countdown_rem = 0.0
        self._armed_waiting = False
        self._prog.setValue(0)
        self._set_dot("idle")
        self._status_lbl.setText("待命")
        self._refresh_play_btns()

    def load_path(self, path: str) -> None:
        p = Path(path)
        if not p.is_file():
            return
        self._script_path = str(p.resolve())
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            self._script_name = str(raw.get("name") or p.stem)
            ctrl = int(raw.get("controller", 0))
            self._script_target = str(raw.get("target") or target_from_controller_index(ctrl))
            legacy_loop = bool(raw.get("loop", False))
            self._trigger_mode = str(raw.get("trigger_mode") or ("toggle_loop" if legacy_loop else "once"))
            self._interval_sec = float(raw.get("interval_sec", 0.0))
            tb = raw.get("trigger_buttons")
            self._script_trig_btns = [str(b) for b in tb] if isinstance(tb, list) and tb else ["RT"]
            self._script_trig_style = "hold" if str(raw.get("trigger_style", "")).lower() == "hold" else "press"
            pol = str(raw.get("follow_policy") or "auto_yield").lower()
            self._follow_policy = pol if pol in VALID_FOLLOW_POLICIES else "auto_yield"
            acts = raw.get("actions") or []
            self._script_has_joystick = any(
                isinstance(a, dict) and a.get("type") == "joystick" for a in acts
            )
        except Exception:
            self._script_name = p.stem

        if self._engine is not None:
            if self._engine.is_running:
                self._engine.stop()
            self._load_into_engine(self._script_path)

        self._refresh_header_and_badges()
        self._refresh_play_btns()

    def _load_into_engine(self, path: str) -> None:
        if self._engine is None:
            return
        try:
            script = self._engine.load_script(path)
            self._script_name = script.name
            self._script_target = script.target
            self._trigger_mode = script.trigger_mode
            self._interval_sec = script.interval_sec
            self._script_trig_btns = list(script.trigger_buttons)
            self._script_trig_style = script.trigger_style
            self._follow_policy = script.follow_policy
            self._script_has_joystick = script.has_joystick_action()
        except Exception as exc:
            self._status_lbl.setText(f"載入失敗：{exc}")

    def on_hotkey_press(self) -> None:
        if self._engine is None or not self._script_path:
            return
        if self._trigger_mode == "hold":
            if not self._engine.is_running:
                self._on_play()
            return
        now = time.monotonic()
        if (now - self._last_toggle_ts) < self._toggle_cooldown_sec:
            return
        self._last_toggle_ts = now
        if self._engine.is_running:
            self.stop(play_sound=True)
        else:
            self._on_play()

    def on_hotkey_release(self) -> None:
        if self._trigger_mode == "hold" and self._engine is not None and self._engine.is_running:
            self.stop(play_sound=False)

    def notify_active_input(self, button: str, *, pressed: bool = True) -> None:
        if self._engine is not None and self._engine.is_running:
            self._engine.notify_active_input(button, pressed=pressed)

    def stop(self, *, play_sound: bool = False) -> None:
        was = self.is_running
        if self._engine is not None and self._engine.is_running:
            self._engine.stop()
        self._countdown_rem = 0.0
        self._armed_waiting = False
        self._prog.setValue(0)
        self._set_dot("idle")
        self._status_lbl.setText("已停止" if was else "待命")
        self._refresh_play_btns()
        if was and play_sound:
            play_macro_off()
        self._notify()

    def summary_dict(self) -> dict:
        eff_target = self._target_override or self._script_target
        return {
            "index": self._slot_index,
            "name": self._script_name or f"槽位 #{self._slot_index + 1}",
            "has_script": bool(self._script_path),
            "running": self.is_running,
            "paused": bool(self._engine and self._engine.is_paused),
            "armed": self._armed_waiting,
            "countdown": self._countdown_rem,
            "hotkey": format_hotkey_display(self._hotkey_str) if self._hotkey_str else "未設",
            "target": eff_target,
            "mode": self._trigger_mode,
        }

    # ── 內部互動與狀態刷新 ────────────────────────────────────────────

    def _set_dot(self, state: str) -> None:
        if state == self._last_status_dot:
            return
        self._last_status_dot = state
        color = {
            "running": "#4ADE80",
            "armed": "#FBBF24",
            "paused": "#C084FC",
            "error": "#F87171",
        }.get(state, "#475569")
        self._dot_lbl.setStyleSheet(f"color: {color}; font-size: 13px;")

    def _refresh_header_and_badges(self) -> None:
        name = self._script_name or "未載入腳本"
        self._title_lbl.setText(f"#{self._slot_index + 1} {name}")
        eff_t = self._target_override or self._script_target
        role = "p2_badge" if eff_t in ("p2", "companion") else ("gold" if eff_t == "both" else "p1_badge")
        self._target_badge.setText(_TARGET_SHORT_MAP.get(eff_t, eff_t))
        if self._target_badge.property("role") != role:
            self._target_badge.setProperty("role", role)
            repolish(self._target_badge)

        if self._trigger_mode == "on_active_input":
            verb = "按住" if self._script_trig_style == "hold" else "按下"
            key_s = self._script_trig_btns[0] if len(self._script_trig_btns) == 1 else "任意鍵"
            m_txt = f"⚔ {verb}{key_s}"
        elif self._trigger_mode == "interval":
            m_txt = f"⏱ {self._interval_sec:g}s"
        else:
            m_txt = {
                "once": "單次",
                "toggle_loop": "↻ 循環",
                "hold": "按住連發",
            }.get(self._trigger_mode, self._trigger_mode)
        self._mode_badge.setText(m_txt)

        if not self.should_yield_follow():
            self._policy_badge.setText("🟢 邊走邊放")
            self._policy_badge.setStyleSheet("color: #4ADE80; font-size: 11px;")
        else:
            self._policy_badge.setText(FOLLOW_POLICY_SHORT.get(self._follow_policy, "⏸ 禮讓"))
            self._policy_badge.setStyleSheet("color: #F3D18E; font-size: 11px;")

    def _refresh_play_btns(self) -> None:
        ready = self._engine is not None and bool(self._script_path)
        running = self.is_running
        self._play_btn.setEnabled(ready and not running)
        self._pause_btn.setEnabled(running)
        self._stop_btn.setEnabled(running)

    def _refresh_hk_ui(self) -> None:
        self._suppress_ui = True
        try:
            if self._hotkey_str:
                self._hk_btn.setText(f"[{format_hotkey_display(self._hotkey_str)}]")
                self._hk_clr.setEnabled(True)
            else:
                self._hk_btn.setText("熱鍵")
                self._hk_clr.setEnabled(False)
            set_button_variant(self._hk_btn, "")
            target = self._hotkey_str if (self._hotkey_str and is_pad_hotkey(self._hotkey_str)) else ""
            idx = self._pad_combo.findData(target)
            self._pad_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self._suppress_ui = False

    def _start_hk_capture(self) -> None:
        if self._hk_session is not None and self._hk_session.active:
            return
        self._on_capture_start()
        self._hk_btn.setText("按鍵…")
        set_button_variant(self._hk_btn, "capture")
        self._hk_session = KeyboardCaptureSession(
            on_key=self._finish_hk_capture,
            schedule=self._dispatcher.post,
        )
        self._hk_session.start()

    def _finish_hk_capture(self, key_str: str) -> None:
        self._on_capture_end()
        norm = normalize_hotkey_spec(key_str)
        self._hotkey_str = norm if norm else None
        self._refresh_hk_ui()
        if self.on_hotkey_changed is not None:
            self.on_hotkey_changed(self._hotkey_str)

    def _clear_hk(self) -> None:
        self._hotkey_str = None
        self._refresh_hk_ui()
        if self.on_hotkey_changed is not None:
            self.on_hotkey_changed(None)

    def _on_pad_hk_changed(self, idx: int) -> None:
        if self._suppress_ui:
            return
        val = self._pad_combo.itemData(idx)
        self._hotkey_str = normalize_hotkey_spec(val) if val else None
        self._refresh_hk_ui()
        if self.on_hotkey_changed is not None:
            self.on_hotkey_changed(self._hotkey_str)

    def _on_target_combo_changed(self, idx: int) -> None:
        if self._suppress_ui:
            return
        val = self._target_combo.itemData(idx)
        self._target_override = str(val) if val else None
        self._refresh_header_and_badges()
        if self.on_target_changed is not None:
            self.on_target_changed(self._target_override)

    def _pick_script(self) -> None:
        mdir = app_base_dir() / "macros"
        path, _ = QFileDialog.getOpenFileName(
            self, "選擇巨集腳本 JSON", str(mdir if mdir.is_dir() else app_base_dir()), "JSON (*.json)"
        )
        if not path:
            return
        self.load_path(path)
        if self.on_script_path_changed is not None:
            self.on_script_path_changed(self._script_path)
        if self._on_select_slot is not None:
            self._on_select_slot(self)

    def _on_play(self) -> None:
        if self._engine is None or not self._script_path:
            return
        try:
            self._engine.start(target_override=self._target_override)
            self._set_dot("running")
            self._status_lbl.setText("執行中")
            self._refresh_play_btns()
            play_macro_on()
            self._notify()
        except Exception as exc:
            self._on_error(str(exc))

    def _on_pause(self) -> None:
        if self._engine is None or not self._engine.is_running:
            return
        if self._engine.is_paused:
            self._engine.resume()
            self._set_dot("running")
            self._status_lbl.setText("執行中")
        else:
            self._engine.pause()
            self._set_dot("paused")
            self._status_lbl.setText("已暫停")
        self._notify()

    def _on_progress(self, cur: int, tot: int) -> None:
        if tot > 0:
            self._prog.setValue(int(min(100, round(cur / tot * 100))))

    def _on_countdown(self, rem: float) -> None:
        self._countdown_rem = max(0.0, float(rem))
        if rem > 0.0:
            self._status_lbl.setText(f"冷卻 {rem:.1f}s")
            if self._interval_sec > 0:
                pct = int(max(0, min(100, round((1.0 - rem / self._interval_sec) * 100))))
                self._prog.setValue(pct)
        else:
            self._status_lbl.setText("施放中")
        self._notify()

    def _on_armed(self, armed: bool) -> None:
        self._armed_waiting = bool(armed)
        if armed:
            self._set_dot("armed")
            self._status_lbl.setText("⚔ 待命觸發")
            self._prog.setValue(100)
        elif self.is_running:
            self._set_dot("running")
            self._status_lbl.setText("施放中")
        self._notify()

    def _on_finished(self) -> None:
        self._countdown_rem = 0.0
        self._armed_waiting = False
        self._prog.setValue(0)
        self._set_dot("idle")
        self._status_lbl.setText("待命")
        self._refresh_play_btns()
        self._notify()

    def _on_error(self, msg: str) -> None:
        self._set_dot("error")
        self._status_lbl.setText(f"錯誤：{msg}")
        self._refresh_play_btns()
        self._notify()

    def _notify(self) -> None:
        if self._on_status_changed is not None:
            self._on_status_changed()


class MacroTimelineEditor(QWidget):
    """右欄雙軌時間軸工作台：屬性／觸發／跟隨協同策略 + 手把疊錄 + 互動雙軌畫布 + 行內動作表。"""

    def __init__(
        self,
        *,
        on_start_record: Callable[[str, bool], bool],
        on_stop_record: Callable[[], list[MacroAction]],
        on_script_saved: Optional[Callable[[str], None]] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_start_record = on_start_record
        self._on_stop_record = on_stop_record
        self._on_script_saved = on_script_saved
        self._recording: bool = False
        self._actions: list[MacroAction] = []
        self._current_path: Path | None = None
        self._bound_slot_idx: int | None = None
        self._selected_idx: int = -1
        self._row_start_spins: list[QSpinBox] = []
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # 1. 工作台頂部列（目前綁定槽位 + 匯入 / 範本 / 另存 / 直接熱套用儲存）
        meta = make_card("true")
        mc = QVBoxLayout(meta)
        mc.setContentsMargins(12, 10, 12, 10)
        mc.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self._header_lbl = make_label("✎ 雙軌工作台：可從主頁點「✎ 編輯」載入槽位，或直接建立新腳本", "h2")
        hdr.addWidget(self._header_lbl, 1)

        open_btn = QPushButton("📂 匯入")
        set_button_variant(open_btn, "ghost")
        open_btn.setToolTip("從磁碟開啟既有 JSON 巨集腳本至工作台")
        open_btn.clicked.connect(self._load_json)
        hdr.addWidget(open_btn)

        tpl_btn = QPushButton("⚡ 套用範本")
        set_button_variant(tpl_btn, "ghost")
        tpl_menu = QMenu(tpl_btn)
        tpl_menu.addAction("副手 55 秒定時 Buff（邊走邊放）", lambda: self.apply_template("companion_buff_55s"))
        tpl_menu.addAction("主控按住 X 副手同步攻擊（邊走邊放）", lambda: self.apply_template("combat_hold_x"))
        tpl_menu.addAction("主控按住 RT 副手補詛咒（每 8 秒）", lambda: self.apply_template("combat_hold_curse"))
        tpl_menu.addAction("雙人同步開大爆發（P1 + P2 並行）", lambda: self.apply_template("dual_burst"))
        tpl_menu.addAction("按住連發撿物／互動（A 鍵連點）", lambda: self.apply_template("hold_loot_a"))
        tpl_btn.setMenu(tpl_menu)
        hdr.addWidget(tpl_btn)

        save_as_btn = QPushButton("另存新檔")
        set_button_variant(save_as_btn, "ghost")
        save_as_btn.setToolTip("將目前時間軸另存為新的 JSON 腳本檔")
        save_as_btn.clicked.connect(lambda: self._save_json(save_as=True))
        hdr.addWidget(save_as_btn)

        save_btn = QPushButton("💾 儲存並熱套用")
        set_button_variant(save_btn, "gold")
        save_btn.setToolTip("直接存檔並立即熱更新左側對應巨集槽（免切頁、免重選檔案）")
        save_btn.clicked.connect(lambda: self._save_json(save_as=False))
        hdr.addWidget(save_btn)
        mc.addLayout(hdr)

        # Row A: 名稱 + 觸發模式 + 觸發鍵 + 冷卻
        r_a = QHBoxLayout()
        r_a.setSpacing(6)
        r_a.addWidget(make_label("名稱：", "muted"))
        self._name_edit = QLineEdit("新雙人協同巨集")
        self._name_edit.setMinimumWidth(130)
        r_a.addWidget(self._name_edit, 1)

        r_a.addWidget(make_label("模式：", "muted"))
        self._mode_combo = QComboBox()
        for k in VALID_TRIGGER_MODES:
            self._mode_combo.addItem(TRIGGER_MODE_LABELS[k], k)
        self._mode_combo.currentIndexChanged.connect(self._sync_mode_fields)
        r_a.addWidget(self._mode_combo)

        r_a.addWidget(make_label("連動鍵：", "muted"))
        self._trig_btn_combo = QComboBox()
        for btns, style, label in ACTIVE_TRIGGER_CHOICES:
            self._trig_btn_combo.addItem(label, (list(btns), style))
        r_a.addWidget(self._trig_btn_combo)

        r_a.addWidget(make_label("冷卻：", "muted"))
        self._interval_spin = QDoubleSpinBox()
        self._interval_spin.setRange(0.0, 600.0)
        self._interval_spin.setSingleStep(1.0)
        self._interval_spin.setSuffix(" s")
        self._interval_spin.setValue(0.0)
        self._interval_spin.setMaximumWidth(86)
        r_a.addWidget(self._interval_spin)
        mc.addLayout(r_a)

        # Row B: 預設軌 + 跟隨協同策略（保護自動跟隨執行緒！）
        r_b = QHBoxLayout()
        r_b.setSpacing(6)
        r_b.addWidget(make_label("預設軌：", "muted"))
        self._default_target_combo = QComboBox()
        for k in VALID_TARGETS:
            self._default_target_combo.addItem(TARGET_LABELS[k], k)
        self._default_target_combo.currentIndexChanged.connect(self._refresh_timeline_only)
        r_b.addWidget(self._default_target_combo)

        r_b.addWidget(make_label("🛡 自動跟隨協同：", "muted"))
        self._policy_combo = QComboBox()
        for pk in VALID_FOLLOW_POLICIES:
            self._policy_combo.addItem(FOLLOW_POLICY_LABELS[pk], pk)
        self._policy_combo.setToolTip(
            "控制此巨集與自動跟隨的互動方式（全程絕不停止自動跟隨執行緒）：\n"
            "• 智慧協同：純按鍵巨集可邊走邊放；含搖桿移動動作才零延遲暫停左搖桿\n"
            "• 邊走邊放：絕不暫停跟隨，副手邊跟隨邊放技能\n"
            "• 執行期間暫停左搖桿：播巨集時短暫歸零跟隨搖桿，結束下一幀即刻恢復"
        )
        r_b.addWidget(self._policy_combo, 1)
        mc.addLayout(r_b)
        root.addWidget(meta)

        # 2. 實體手把即時錄製與對齊列
        rec_card = make_card("true")
        rl = QHBoxLayout(rec_card)
        rl.setContentsMargins(12, 7, 12, 7)
        rl.setSpacing(6)

        self._rec_btn = QPushButton("🔴 錄製實體手把")
        set_button_variant(self._rec_btn, "danger")
        self._rec_btn.setToolTip("按下後直接操作實體手把即可錄製動作時間軸（需先啟動模擬）")
        self._rec_btn.clicked.connect(self._toggle_record)
        rl.addWidget(self._rec_btn)

        self._rec_target_combo = QComboBox()
        for k in VALID_TARGETS:
            self._rec_target_combo.addItem(f"錄至 {_TARGET_SHORT_MAP[k]}", k)
        rl.addWidget(self._rec_target_combo)

        self._rec_merge_cb = QCheckBox("疊錄雙軌")
        self._rec_merge_cb.setToolTip("勾選後新錄製動作會疊加到現有時間軸（可先錄 P1 再疊錄 P2）")
        self._rec_merge_cb.setChecked(True)
        rl.addWidget(self._rec_merge_cb)

        self._rec_mute_cb = QCheckBox("錄製靜音")
        self._rec_mute_cb.setToolTip("錄製期間暫停將實體手把送往遊戲，避免誤放技能")
        self._rec_mute_cb.setChecked(False)
        rl.addWidget(self._rec_mute_cb)

        rl.addStretch()

        align_btn = QPushButton("對齊 0ms")
        set_button_variant(align_btn, "ghost")
        align_btn.setToolTip("將所有動作整體平移，使最早動作從 0ms 開始")
        align_btn.clicked.connect(self._align_zero)
        rl.addWidget(align_btn)

        sort_btn = QPushButton("時間排序")
        set_button_variant(sort_btn, "ghost")
        sort_btn.setToolTip("依起始時間 (start_ms) 由小到大重新排列動作列")
        sort_btn.clicked.connect(self._sort_by_start)
        rl.addWidget(sort_btn)

        self._total_lbl = make_label("總時長：0 ms（0 動作）", "mono")
        rl.addWidget(self._total_lbl)
        root.addWidget(rec_card)

        # 3. 互動式 P1 / P2 雙軌並行時間軸畫布
        tl_card = make_card("true")
        tll = QVBoxLayout(tl_card)
        tll.setContentsMargins(10, 7, 10, 7)
        tll.setSpacing(4)
        tll.addWidget(
            make_label("✨ P1 / P2 雙軌並行時間軸（直接拖曳色塊調整起點 start_ms，下方列表即時修改按鍵與時長）", "gold")
        )
        self._timeline = DualTrackTimelineWidget()
        self._timeline.action_selected.connect(self._on_timeline_selected)
        self._timeline.action_moved.connect(self._on_timeline_moved)
        tll.addWidget(self._timeline)
        root.addWidget(tl_card)

        # 4. 行內即時編輯動作列表（支援拖曳排序、修改起點／軌道／動作／按鍵／時長、複製步驟、刪除）
        self._list = QListWidget()
        self._list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._list.setSpacing(3)
        self._list.currentRowChanged.connect(self._on_list_row_selected)
        self._list.model().rowsMoved.connect(self._on_rows_reordered)
        root.addWidget(self._list, 1)

        # 5. 底部快速新增列
        add_card = make_card("true")
        al = QHBoxLayout(add_card)
        al.setContentsMargins(10, 7, 10, 7)
        al.setSpacing(6)

        al.addWidget(make_label("起點：", "muted"))
        self._start_spin = QSpinBox()
        self._start_spin.setRange(0, 120000)
        self._start_spin.setSingleStep(50)
        self._start_spin.setSuffix("ms")
        self._start_spin.setMaximumWidth(96)
        al.addWidget(self._start_spin)

        self._act_target_combo = QComboBox()
        for k in VALID_TARGETS:
            self._act_target_combo.addItem(_TARGET_SHORT_MAP[k], k)
        al.addWidget(self._act_target_combo)

        self._type_combo = QComboBox()
        for k, v in _ACTION_LABELS.items():
            self._type_combo.addItem(v, k)
        self._type_combo.currentIndexChanged.connect(self._sync_add_fields)
        al.addWidget(self._type_combo)

        self._btn_combo = QComboBox()
        self._btn_combo.addItems(sorted(MACRO_VALID_BUTTONS))
        al.addWidget(self._btn_combo)

        al.addWidget(make_label("時長：", "muted"))
        self._dur_spin = QSpinBox()
        self._dur_spin.setRange(0, 60000)
        self._dur_spin.setSingleStep(50)
        self._dur_spin.setSuffix("ms")
        self._dur_spin.setValue(100)
        self._dur_spin.setMaximumWidth(94)
        al.addWidget(self._dur_spin)

        add_btn = QPushButton("+ 加入軌道")
        set_button_variant(add_btn, "gold")
        add_btn.clicked.connect(self._add_action)
        al.addWidget(add_btn)

        clr_btn = QPushButton("清空")
        set_button_variant(clr_btn, "ghost")
        clr_btn.clicked.connect(self._clear_actions)
        al.addWidget(clr_btn)
        root.addWidget(add_card)

        self._sync_mode_fields()
        self._sync_add_fields()

    def bind_slot(self, slot_idx: int, slot_label: str, path: str | None) -> None:
        """左側點擊巨集槽時，將該槽綁定至右側工作台並載入腳本。"""
        self._bound_slot_idx = slot_idx
        if path and Path(path).is_file():
            self.load_json_path(path)
            self._header_lbl.setText(f"✎ 編輯中：#{slot_idx + 1} {self._name_edit.text().strip()}")
        else:
            self._current_path = None
            self._name_edit.setText(f"巨集_{slot_idx + 1}")
            self._actions = []
            self._selected_idx = -1
            self._start_spin.setValue(0)
            self._set_combo_data(self._policy_combo, "auto_yield")
            self._header_lbl.setText(f"✎ 新增中：#{slot_idx + 1} {slot_label}（存檔後自動綁定此槽）")
            self._rebuild_views()

    @staticmethod
    def _set_combo_data(combo: QComboBox, value: object) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == value:
                combo.setCurrentIndex(i)
                return

    def _sync_mode_fields(self) -> None:
        mode = self._mode_combo.currentData()
        self._interval_spin.setEnabled(mode in ("interval", "on_active_input"))
        self._trig_btn_combo.setEnabled(mode == "on_active_input")

    def _sync_add_fields(self) -> None:
        t = str(self._type_combo.currentData())
        self._btn_combo.setEnabled(t in ("button_press", "button_hold", "button_release"))
        self._dur_spin.setEnabled(t in ("button_press", "joystick", "trigger", "wait"))

    def apply_template(self, template_id: str) -> None:
        presets: dict[str, dict] = {
            "companion_buff_55s": {
                "name": "副手 55 秒定時 Buff",
                "target": "companion",
                "mode": "interval",
                "interval": 55.0,
                "trig": (["RT"], "hold"),
                "policy": "coexist",
                "actions": [
                    MacroAction("button_press", button="Y", target="companion", start_ms=0, duration_ms=100),
                    MacroAction("button_press", button="RB", target="companion", start_ms=220, duration_ms=100),
                ],
            },
            "combat_hold_x": {
                "name": "atk follow",
                "target": "companion",
                "mode": "on_active_input",
                "interval": 0.0,
                "trig": (["X"], "hold"),
                "policy": "coexist",
                "actions": [
                    MacroAction("button_press", button="X", target="companion", start_ms=0, duration_ms=100),
                    MacroAction("wait", target="companion", start_ms=100, duration_ms=200),
                ],
            },
            "combat_hold_curse": {
                "name": "主控開打副手補詛咒 (8s)",
                "target": "companion",
                "mode": "on_active_input",
                "interval": 8.0,
                "trig": (["RT"], "hold"),
                "policy": "coexist",
                "actions": [
                    MacroAction("button_press", button="LT", target="companion", start_ms=0, duration_ms=260),
                    MacroAction("button_press", button="X", target="companion", start_ms=60, duration_ms=120),
                ],
            },
            "dual_burst": {
                "name": "雙人同步爆發連招 (P1+P2)",
                "target": "p1",
                "mode": "once",
                "interval": 0.0,
                "trig": (["RT"], "press"),
                "policy": "auto_yield",
                "actions": [
                    MacroAction("button_press", button="LT", target="p1", start_ms=0, duration_ms=360),
                    MacroAction("button_press", button="X", target="p1", start_ms=80, duration_ms=120),
                    MacroAction("button_press", button="Y", target="p2", start_ms=100, duration_ms=150),
                    MacroAction("button_press", button="RB", target="p2", start_ms=280, duration_ms=120),
                    MacroAction("button_press", button="A", target="both", start_ms=440, duration_ms=140),
                ],
            },
            "hold_loot_a": {
                "name": "按住連發撿物 (A)",
                "target": "active",
                "mode": "hold",
                "interval": 0.0,
                "trig": (["RT"], "press"),
                "policy": "coexist",
                "actions": [
                    MacroAction("button_press", button="A", target="active", start_ms=0, duration_ms=55),
                    MacroAction("wait", target="active", start_ms=55, duration_ms=65),
                ],
            },
        }
        tpl = presets.get(template_id)
        if not tpl:
            return
        self._name_edit.setText(tpl["name"])
        self._set_combo_data(self._default_target_combo, tpl["target"])
        self._set_combo_data(self._mode_combo, tpl["mode"])
        self._interval_spin.setValue(float(tpl["interval"]))
        self._set_combo_data(self._trig_btn_combo, tpl["trig"])
        self._set_combo_data(self._policy_combo, tpl["policy"])
        self._sync_mode_fields()
        self._actions = list(tpl["actions"])
        self._rebuild_views()

    def force_stop_recording_ui(self) -> None:
        if self._recording:
            self._recording = False
            self._rec_btn.setText("🔴 錄製實體手把")
            set_button_variant(self._rec_btn, "danger")

    def _toggle_record(self) -> None:
        if not self._recording:
            target = str(self._rec_target_combo.currentData() or "p1")
            mute_game = self._rec_mute_cb.isChecked()
            if not self._on_start_record(target, mute_game):
                QMessageBox.information(
                    self,
                    "請先啟動模擬",
                    "請先點擊左側「▶ 啟動模擬」連線實體手把，再開始錄製。",
                )
                return
            self._recording = True
            self._rec_btn.setText("⏹ 停止錄製（請按手把…）")
            set_button_variant(self._rec_btn, "capture")
        else:
            self._recording = False
            self._rec_btn.setText("🔴 錄製實體手把")
            set_button_variant(self._rec_btn, "danger")
            recorded = self._on_stop_record()
            if not recorded:
                return
            if self._rec_merge_cb.isChecked():
                self._actions.extend(recorded)
                self._actions.sort(key=lambda a: (a.start_ms or 0, a.duration_ms))
            else:
                self._actions = recorded
            self._rebuild_views()

    def _align_zero(self) -> None:
        if not self._actions:
            return
        spans = compute_action_spans(self._actions)
        min_s = min(s for s, _ in spans)
        if min_s <= 0:
            return
        for act, (s, _) in zip(self._actions, spans):
            act.start_ms = max(0, s - min_s)
        self._rebuild_views()

    def _sort_by_start(self) -> None:
        if not self._actions:
            return
        spans = compute_action_spans(self._actions)
        for act, (s, _) in zip(self._actions, spans):
            if act.start_ms is None:
                act.start_ms = s
        self._actions.sort(key=lambda a: (a.start_ms or 0, a.duration_ms))
        self._rebuild_views()

    def _add_action(self) -> None:
        t = str(self._type_combo.currentData())
        s_ms = int(self._start_spin.value())
        dur = int(self._dur_spin.value())
        act = MacroAction(
            type=t,
            button=self._btn_combo.currentText() if t in ("button_press", "button_hold", "button_release") else None,
            stick="left",
            value=255 if t == "trigger" else 0,
            duration_ms=dur,
            target=str(self._act_target_combo.currentData() or "p1"),
            start_ms=s_ms,
        )
        self._actions.append(act)
        self._actions.sort(key=lambda a: (a.start_ms if a.start_ms is not None else 0))
        self._start_spin.setValue(s_ms + max(dur, 100))
        self._rebuild_views()

    def _duplicate_action(self, idx: int) -> None:
        if not (0 <= idx < len(self._actions)):
            return
        src = self._actions[idx]
        spans = compute_action_spans(self._actions)
        end_ms = spans[idx][1]
        dup = MacroAction(
            type=src.type,
            button=src.button,
            stick=src.stick,
            x=src.x,
            y=src.y,
            value=src.value,
            duration_ms=src.duration_ms,
            controller=src.controller,
            target=src.target,
            start_ms=end_ms,
        )
        self._actions.insert(idx + 1, dup)
        self._selected_idx = idx + 1
        self._rebuild_views()

    def _remove_action(self, idx: int) -> None:
        if 0 <= idx < len(self._actions):
            self._actions.pop(idx)
            self._selected_idx = -1
            self._rebuild_views()

    def _clear_actions(self) -> None:
        self._actions.clear()
        self._selected_idx = -1
        self._start_spin.setValue(0)
        self._rebuild_views()

    def _on_timeline_selected(self, idx: int) -> None:
        self._selected_idx = idx
        if 0 <= idx < self._list.count():
            self._list.setCurrentRow(idx)

    def _on_list_row_selected(self, row: int) -> None:
        if row != self._selected_idx and 0 <= row < len(self._actions):
            self._selected_idx = row
            self._refresh_timeline_only()

    def _on_timeline_moved(self, idx: int, new_start_ms: int) -> None:
        if not (0 <= idx < len(self._actions)):
            return
        clamped = max(0, int(new_start_ms))
        if self._actions[idx].start_ms == clamped:
            return
        self._actions[idx].start_ms = clamped
        # 拖曳期間絕不整表重建 QListWidget，改為原地更新時間軸與對應 SpinBox（零卡頓）
        self._refresh_timeline_only()
        spans = compute_action_spans(self._actions)
        for i, (sp, (s_ms, _)) in enumerate(zip(self._row_start_spins, spans)):
            if sp.value() != s_ms:
                sp.blockSignals(True)
                try:
                    sp.setValue(max(0, int(s_ms)))
                finally:
                    sp.blockSignals(False)
            if i == idx and self._list.currentRow() != idx:
                self._list.blockSignals(True)
                try:
                    self._list.setCurrentRow(idx)
                finally:
                    self._list.blockSignals(False)

    def _on_rows_reordered(self, *_args) -> None:
        reordered: list[MacroAction] = []
        for i in range(self._list.count()):
            data = self._list.item(i).data(Qt.ItemDataRole.UserRole)
            if isinstance(data, MacroAction):
                reordered.append(data)
        self._actions = reordered
        self._rebuild_views()

    def _refresh_timeline_only(self) -> None:
        def_target = str(self._default_target_combo.currentData() or "p1")
        self._timeline.set_timeline(
            self._actions,
            default_target=def_target,
            selected_index=self._selected_idx,
        )
        tot = total_timeline_ms(self._actions)
        self._total_lbl.setText(f"總時長：{tot} ms（{len(self._actions)} 動作）")

    def _rebuild_views(self) -> None:
        def_target = str(self._default_target_combo.currentData() or "p1")
        self._refresh_timeline_only()
        spans = compute_action_spans(self._actions)

        self._list.blockSignals(True)
        try:
            self._list.clear()
            self._row_start_spins = []
            for idx, (act, (s_ms, _)) in enumerate(zip(self._actions, spans)):
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, act)
                item.setSizeHint(QSize(0, 44))
                self._list.addItem(item)
                row_w, start_sp = self._make_row(idx, act, s_ms, def_target)
                self._row_start_spins.append(start_sp)
                self._list.setItemWidget(item, row_w)
            if 0 <= self._selected_idx < self._list.count():
                self._list.setCurrentRow(self._selected_idx)
        finally:
            self._list.blockSignals(False)

    def _make_row(
        self, idx: int, act: MacroAction, start_ms: int, def_target: str
    ) -> tuple[QWidget, QSpinBox]:
        row = make_card("elev")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(6)

        grip = QLabel("⋮⋮")
        grip.setToolTip("拖曳調整順序")
        grip.setStyleSheet("color: #D8A956; font-family: Consolas; font-weight: 700;")
        lay.addWidget(grip)

        start_sp = QSpinBox()
        start_sp.setRange(0, 120000)
        start_sp.setSingleStep(50)
        start_sp.setPrefix("@")
        start_sp.setSuffix("ms")
        start_sp.setValue(max(0, int(start_ms)))
        start_sp.setFixedWidth(104)
        start_sp.setToolTip("修改起始時間 (ms)，上方雙軌即時連動")

        def _on_start_changed(val: int, a: MacroAction = act, i: int = idx) -> None:
            a.start_ms = max(0, int(val))
            self._selected_idx = i
            self._refresh_timeline_only()

        start_sp.valueChanged.connect(_on_start_changed)
        lay.addWidget(start_sp)

        tgt = act.target or def_target
        tgt_cb = QComboBox()
        for tk in VALID_TARGETS:
            tgt_cb.addItem(_TARGET_SHORT_MAP[tk], tk)
        self._set_combo_data(tgt_cb, tgt)
        tgt_cb.setFixedWidth(78)
        tgt_cb.setToolTip("切換執行軌道")

        def _on_tgt_changed(_i: int, cb: QComboBox = tgt_cb, a: MacroAction = act, i: int = idx) -> None:
            a.target = str(cb.currentData() or def_target)
            self._selected_idx = i
            self._refresh_timeline_only()

        tgt_cb.currentIndexChanged.connect(_on_tgt_changed)
        lay.addWidget(tgt_cb)

        type_cb = QComboBox()
        for ak, albl in _ACTION_LABELS.items():
            type_cb.addItem(albl, ak)
        self._set_combo_data(type_cb, act.type)
        type_cb.setFixedWidth(78)
        type_cb.setToolTip("切換動作類型")
        lay.addWidget(type_cb)

        btn_cb = QComboBox()
        btn_cb.addItems(sorted(MACRO_VALID_BUTTONS))
        if act.button and act.button in MACRO_VALID_BUTTONS:
            btn_cb.setCurrentText(act.button)
        btn_cb.setMinimumWidth(112)
        btn_cb.setToolTip("直接更換按鍵")

        detail_lbl = make_label(
            f"{act.stick} ({act.x:.2f},{act.y:.2f})" if act.type == "joystick" else act.type,
            "muted",
        )
        is_btn_type = act.type in ("button_press", "button_hold", "button_release")
        btn_cb.setVisible(is_btn_type)
        detail_lbl.setVisible(not is_btn_type)
        lay.addWidget(btn_cb)
        lay.addWidget(detail_lbl)
        lay.addStretch(1)

        dur_sp = QSpinBox()
        dur_sp.setRange(0, 60000)
        dur_sp.setSingleStep(50)
        dur_sp.setSuffix("ms")
        dur_sp.setValue(max(0, int(act.duration_ms)))
        dur_sp.setFixedWidth(100)
        dur_sp.setToolTip("修改持續／等待時間 (ms)")
        dur_sp.setEnabled(act.type in ("button_press", "joystick", "trigger", "wait"))

        def _on_btn_changed(txt: str, a: MacroAction = act, i: int = idx) -> None:
            if a.type in ("button_press", "button_hold", "button_release"):
                a.button = txt
                self._selected_idx = i
                self._refresh_timeline_only()

        def _on_dur_changed(val: int, a: MacroAction = act, i: int = idx) -> None:
            a.duration_ms = max(0, int(val))
            self._selected_idx = i
            self._refresh_timeline_only()

        def _on_type_changed(
            _i: int,
            cb: QComboBox = type_cb,
            bcb: QComboBox = btn_cb,
            dlbl: QLabel = detail_lbl,
            dsp: QSpinBox = dur_sp,
            a: MacroAction = act,
            i: int = idx,
        ) -> None:
            new_t = str(cb.currentData() or "button_press")
            a.type = new_t
            now_btn = new_t in ("button_press", "button_hold", "button_release")
            bcb.setVisible(now_btn)
            dlbl.setVisible(not now_btn)
            if now_btn:
                if not a.button or a.button not in MACRO_VALID_BUTTONS:
                    a.button = bcb.currentText()
                else:
                    bcb.setCurrentText(a.button)
            else:
                a.button = None
                dlbl.setText(
                    f"{a.stick} ({a.x:.2f},{a.y:.2f})" if new_t == "joystick" else new_t
                )
            dsp.setEnabled(new_t in ("button_press", "joystick", "trigger", "wait"))
            self._selected_idx = i
            self._refresh_timeline_only()

        btn_cb.currentTextChanged.connect(_on_btn_changed)
        dur_sp.valueChanged.connect(_on_dur_changed)
        type_cb.currentIndexChanged.connect(_on_type_changed)
        lay.addWidget(dur_sp)

        dup_btn = QPushButton("📋")
        dup_btn.setFixedSize(26, 26)
        dup_btn.setToolTip("複製此步驟接在後方")
        set_button_variant(dup_btn, "icon")
        dup_btn.clicked.connect(lambda _c=False, i=idx: self._duplicate_action(i))
        lay.addWidget(dup_btn)

        rm = QPushButton("✕")
        rm.setFixedSize(26, 26)
        rm.setToolTip("刪除此步驟")
        set_button_variant(rm, "icon")
        rm.clicked.connect(lambda _c=False, i=idx: self._remove_action(i))
        lay.addWidget(rm)
        return row, start_sp

    def _load_json(self) -> None:
        mdir = app_base_dir() / "macros"
        path, _ = QFileDialog.getOpenFileName(
            self, "開啟巨集 JSON", str(mdir if mdir.is_dir() else app_base_dir()), "JSON (*.json)"
        )
        if not path:
            return
        self.load_json_path(path)

    def load_json_path(self, path: str) -> None:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self._current_path = Path(path)
            self._name_edit.setText(str(data.get("name", Path(path).stem)))
            ctrl = int(data.get("controller", 0))
            def_t = str(data.get("target") or target_from_controller_index(ctrl))
            self._set_combo_data(self._default_target_combo, def_t)

            legacy_loop = bool(data.get("loop", False))
            mode = str(data.get("trigger_mode") or ("toggle_loop" if legacy_loop else "once"))
            self._set_combo_data(self._mode_combo, mode)
            self._interval_spin.setValue(max(0.0, float(data.get("interval_sec", 0.0))))

            raw_tb = data.get("trigger_buttons")
            raw_style = str(data.get("trigger_style") or "press").strip().lower()
            norm_style = "hold" if raw_style == "hold" else "press"
            if isinstance(raw_tb, list) and raw_tb:
                self._set_combo_data(self._trig_btn_combo, ([str(b) for b in raw_tb], norm_style))

            raw_pol = str(data.get("follow_policy") or "auto_yield").strip().lower()
            self._set_combo_data(
                self._policy_combo, raw_pol if raw_pol in VALID_FOLLOW_POLICIES else "auto_yield"
            )
            self._sync_mode_fields()

            raw_acts = [a for a in data.get("actions", []) if isinstance(a, dict)]
            parsed = [
                MacroAction(
                    type=str(a.get("type", "wait")),
                    button=a.get("button"),
                    stick=str(a.get("stick", "left")),
                    x=float(a.get("x", 0.0)),
                    y=float(a.get("y", 0.0)),
                    value=int(a.get("value", 0)),
                    duration_ms=int(a.get("duration_ms", 0)),
                    controller=a.get("controller"),
                    target=a.get("target"),
                    start_ms=a.get("start_ms"),
                )
                for a in raw_acts
            ]
            spans = compute_action_spans(parsed)
            for act, (s_ms, _) in zip(parsed, spans):
                if act.start_ms is None:
                    act.start_ms = s_ms
            self._actions = parsed
            prefix = f"#{self._bound_slot_idx + 1} " if self._bound_slot_idx is not None else ""
            self._header_lbl.setText(f"✎ 編輯中：{prefix}{self._name_edit.text().strip()}")
            self._rebuild_views()
        except Exception as exc:
            QMessageBox.critical(self, "開啟失敗", str(exc))

    def _save_json(self, *, save_as: bool = False) -> None:
        mdir = app_base_dir() / "macros"
        mdir.mkdir(parents=True, exist_ok=True)
        raw_name = self._name_edit.text().strip() or "coop_macro"
        safe_stem = re.sub(r'[\\/:*?"<>|]+', "_", raw_name).strip() or "coop_macro"

        if not save_as and self._current_path is not None:
            path = str(self._current_path)
        else:
            default_name = (
                str(self._current_path) if self._current_path else str(mdir / f"{safe_stem}.json")
            )
            path, _ = QFileDialog.getSaveFileName(self, "儲存巨集 JSON", default_name, "JSON (*.json)")
            if not path:
                return

        mode = str(self._mode_combo.currentData() or "once")
        def_target = str(self._default_target_combo.currentData() or "p1")
        policy = str(self._policy_combo.currentData() or "auto_yield")
        serialized = []
        for a in self._actions:
            d: dict = {"type": a.type, "duration_ms": a.duration_ms}
            if a.start_ms is not None:
                d["start_ms"] = a.start_ms
            if a.target:
                d["target"] = a.target
            if a.button:
                d["button"] = a.button
            if a.type == "joystick":
                d["stick"] = a.stick
                d["x"] = a.x
                d["y"] = a.y
            elif a.type == "trigger":
                d["stick"] = a.stick
                d["value"] = a.value
            serialized.append(d)

        trig_data = self._trig_btn_combo.currentData()
        trig_btns = list(trig_data[0]) if isinstance(trig_data, tuple) else ["RT"]
        trig_style = str(trig_data[1]) if isinstance(trig_data, tuple) else "press"
        payload = {
            "name": raw_name,
            "controller": 1 if def_target == "p2" else 0,
            "target": def_target,
            "loop": mode == "toggle_loop",
            "trigger_mode": mode,
            "interval_sec": (
                float(self._interval_spin.value())
                if mode in ("interval", "on_active_input")
                else 0.0
            ),
            "trigger_buttons": trig_btns if mode == "on_active_input" else ["RT"],
            "trigger_style": trig_style if mode == "on_active_input" else "press",
            "follow_policy": policy,
            "actions": serialized,
        }
        try:
            Path(path).write_text(
                json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            self._current_path = Path(path)
            prefix = f"#{self._bound_slot_idx + 1} " if self._bound_slot_idx is not None else ""
            self._header_lbl.setText(f"✓ 已熱套用：{prefix}{raw_name}")
            if self._on_script_saved is not None:
                self._on_script_saved(str(Path(path).resolve()))
        except Exception as exc:
            QMessageBox.critical(self, "儲存失敗", str(exc))


class GlobalHotkeysDialog(QDialog):
    """獨立彈出式全域熱鍵設定視窗（寬敞垂直排版，下拉選單與手把備忘完全不截字）。"""

    def __init__(
        self,
        rows: list[GlobalHotkeyRow],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("⌨ 全域熱鍵設定 — Auto_POE2")
        self.setMinimumSize(640, 390)
        self.resize(680, 410)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        root.addWidget(make_label("⌨ 全域控制熱鍵", "h1"))
        root.addWidget(
            make_label(
                "支援鍵盤按鍵或實體手把組合鍵；修改後立即生效並自動儲存至目前配置檔。",
                "muted",
            )
        )

        card = make_card("true")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(16)
        for row in rows:
            cl.addWidget(row)
        root.addWidget(card)
        root.addStretch()

        btns = QHBoxLayout()
        btns.addStretch()
        ok_btn = QPushButton("✓ 完成")
        set_button_variant(ok_btn, "gold")
        ok_btn.setMinimumWidth(96)
        ok_btn.setMinimumHeight(34)
        ok_btn.clicked.connect(self.accept)
        btns.addWidget(ok_btn)
        root.addLayout(btns)
        self.adjustSize()


class MacroEditorDialog(QDialog):
    """獨立彈出式雙軌時間軸工作台視窗（寬敞不擁擠，存檔立即熱套用至主頁巨集槽）。"""

    def __init__(
        self,
        editor: MacroTimelineEditor,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._editor = editor
        self.setWindowTitle("🎹 雙軌巨集時間軸工作台 — Auto_POE2")
        self.setMinimumSize(920, 620)
        self.resize(1080, 740)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(10)
        root.addWidget(editor, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addWidget(
            make_label(
                "提示：按「💾 儲存並熱套用」立即生效至對應巨集槽；關閉此視窗不影響運行中的巨集與自動跟隨。",
                "muted",
            )
        )
        foot.addStretch()
        close_btn = QPushButton("關閉工作台")
        set_button_variant(close_btn, "ghost")
        close_btn.clicked.connect(self.close)
        foot.addWidget(close_btn)
        root.addLayout(foot)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._editor._recording:
            self._editor._toggle_record()
        super().closeEvent(event)


class MacroCenterPage(QWidget):
    """巨集中心 v3（清爽 2 欄巨集槽總管 ＋ 彈出式雙軌時間軸工作台＆全域熱鍵彈窗）。"""

    def __init__(
        self,
        *,
        dispatcher: MainThreadDispatcher,
        on_global_hotkey_changed: Callable[[str, str | None], None],
        on_add_slot: Callable[[], None],
        on_start_record: Callable[[str, bool], bool],
        on_stop_record: Callable[[], list[MacroAction]],
        on_script_saved: Optional[Callable[[str], None]] = None,
        on_stop_all_macros: Optional[Callable[[], None]] = None,
        on_capture_start: Callable[[], None],
        on_capture_end: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._selected_slot: Optional[MacroSlotCard] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        # ── 頂部：標題 + 主要操作按鈕 ──
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label("巨集中心 v3", "h1"))
        tcol.addWidget(
            make_label(
                "清爽 2 欄槽位總管 · 點卡片「✎ 編輯」彈出寬敞雙軌工作台並熱套用，絕不中斷自動跟隨",
                "muted",
            )
        )
        hdr.addLayout(tcol, 1)

        self.add_slot_btn = QPushButton("＋ 新增巨集")
        set_button_variant(self.add_slot_btn, "gold")
        self.add_slot_btn.setToolTip(f"新增一個巨集槽位（最多 {_MAX_MACRO_SLOTS} 槽）")
        self.add_slot_btn.clicked.connect(on_add_slot)
        hdr.addWidget(self.add_slot_btn)

        open_ed_btn = QPushButton("🎹 開啟編輯器")
        set_button_variant(open_ed_btn, "ghost")
        open_ed_btn.setToolTip("彈出「雙軌時間軸工作台」視窗建立或修改巨集腳本")
        open_ed_btn.clicked.connect(self.open_editor_window)
        hdr.addWidget(open_ed_btn)

        if on_stop_all_macros is not None:
            stop_all_btn = QPushButton("⏹ 急停全部")
            set_button_variant(stop_all_btn, "danger")
            stop_all_btn.setToolTip("立即停止所有運行中巨集並清理巨集禮讓旗標（熱鍵 F12）")
            stop_all_btn.clicked.connect(on_stop_all_macros)
            hdr.addWidget(stop_all_btn)
        root.addLayout(hdr)

        # ── 全域熱鍵：彈窗承載 3 列完整元件，主頁只留 1 列清爽摘要條 ──
        self.row_global_stop = GlobalHotkeyRow(
            "急停全部",
            dispatcher=dispatcher,
            on_changed=lambda v: on_global_hotkey_changed("global_stop", v),
            on_capture_start=on_capture_start,
            on_capture_end=on_capture_end,
            on_display_updated=self._refresh_global_hk_summary,
            hint="立即停止所有運行中巨集與自動化動作",
        )
        self.row_phys_route = GlobalHotkeyRow(
            "切換主控",
            dispatcher=dispatcher,
            on_changed=lambda v: on_global_hotkey_changed("physical_route_toggle", v),
            on_capture_start=on_capture_start,
            on_capture_end=on_capture_end,
            on_display_updated=self._refresh_global_hk_summary,
            hint="實體手把主控權 P1 ↔ P2 切換，同步反轉自動跟隨方向",
        )
        self.row_companion_interact = GlobalHotkeyRow(
            "副手互動(A)",
            dispatcher=dispatcher,
            on_changed=lambda v: on_global_hotkey_changed("companion_interact", v),
            on_capture_start=on_capture_start,
            on_capture_end=on_capture_end,
            on_display_updated=self._refresh_global_hk_summary,
            hint="免切主控讓副手按 A 進傳送門／撿物／開門",
        )
        self._hotkeys_dialog = GlobalHotkeysDialog(
            [self.row_global_stop, self.row_phys_route, self.row_companion_interact],
            parent=self,
        )

        hk_strip = make_card("true")
        hsl = QHBoxLayout(hk_strip)
        hsl.setContentsMargins(14, 9, 14, 9)
        hsl.setSpacing(12)

        hsl.addWidget(make_label("⌨ 全域熱鍵", "h2"))
        self._hk_summary_stop = make_label("急停：未設", "keycap")
        self._hk_summary_route = make_label("切換主控：未設", "keycap")
        self._hk_summary_interact = make_label("副手互動：未設", "keycap")
        hsl.addWidget(self._hk_summary_stop)
        hsl.addWidget(self._hk_summary_route)
        hsl.addWidget(self._hk_summary_interact)
        hsl.addStretch()

        self.slot_count_lbl = make_label(f"0 / {_MAX_MACRO_SLOTS} 槽", "muted")
        hsl.addWidget(self.slot_count_lbl)

        hk_cfg_btn = QPushButton("⚙ 設定全域熱鍵")
        set_button_variant(hk_cfg_btn, "ghost")
        hk_cfg_btn.setToolTip("開啟全域熱鍵設定彈窗（設定鍵盤或手把組合鍵）")
        hk_cfg_btn.clicked.connect(self._open_hotkeys_dialog)
        hsl.addWidget(hk_cfg_btn)
        root.addWidget(hk_strip)

        # ── 中央主體：寬敞 2 欄巨集槽位卡片網格 ──
        slot_scroll = QScrollArea()
        slot_scroll.setWidgetResizable(True)
        slot_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        slot_scroll.setFrameShape(QFrame.Shape.NoFrame)

        slot_body = QWidget()
        body_vbox = QVBoxLayout(slot_body)
        body_vbox.setContentsMargins(2, 2, 6, 8)
        body_vbox.setSpacing(12)

        self.slots_grid = QGridLayout()
        self.slots_grid.setContentsMargins(0, 0, 0, 0)
        self.slots_grid.setHorizontalSpacing(14)
        self.slots_grid.setVerticalSpacing(14)
        self.slots_grid.setColumnStretch(0, 1)
        self.slots_grid.setColumnStretch(1, 1)
        body_vbox.addLayout(self.slots_grid)

        self._empty_hint = make_label(
            "尚未建立任何巨集槽位 — 點擊右上「＋ 新增巨集」開始建立，或點「🎹 開啟編輯器」錄製新腳本。",
            "muted",
        )
        self._empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_hint.setContentsMargins(20, 48, 20, 48)
        body_vbox.addWidget(self._empty_hint)
        body_vbox.addStretch(1)

        slot_scroll.setWidget(slot_body)
        root.addWidget(slot_scroll, 1)

        # ── 獨立彈出式雙軌時間軸工作台 ──
        self.editor = MacroTimelineEditor(
            on_start_record=on_start_record,
            on_stop_record=on_stop_record,
            on_script_saved=on_script_saved,
        )
        self._editor_dialog = MacroEditorDialog(self.editor, parent=self)
        self._refresh_global_hk_summary()

    def _refresh_global_hk_summary(self) -> None:
        def _fmt(prefix: str, row: GlobalHotkeyRow) -> str:
            val = row.get_value()
            key_txt = format_hotkey_display(val) if val else "未設"
            rem = row.get_remark()
            return f"{prefix} [{key_txt}] · 🎮{rem}" if rem else f"{prefix} [{key_txt}]"

        self._hk_summary_stop.setText(_fmt("急停", self.row_global_stop))
        self._hk_summary_route.setText(_fmt("主控", self.row_phys_route))
        self._hk_summary_interact.setText(_fmt("互動A", self.row_companion_interact))

    def _open_hotkeys_dialog(self) -> None:
        self._hotkeys_dialog.show()
        self._hotkeys_dialog.raise_()
        self._hotkeys_dialog.activateWindow()

    def rebuild_slot_grid(self, slots: list[MacroSlotCard]) -> None:
        """以乾淨 2 欄網格重新排列所有巨集槽卡片。"""
        while self.slots_grid.count():
            item = self.slots_grid.takeAt(0)
            if item is not None and item.widget() is not None:
                item.widget().setParent(None)
        for idx, card in enumerate(slots):
            self.slots_grid.addWidget(card, idx // 2, idx % 2)
            card.show()
        self._empty_hint.setVisible(len(slots) == 0)

    @property
    def selected_slot(self) -> Optional[MacroSlotCard]:
        return self._selected_slot

    def clear_selected_slot(self) -> None:
        """刪除最後一個槽位或切換流派重建槽位時清除選中指標，避免懸空 C++ 物件參考。"""
        self._selected_slot = None

    def select_slot_in_studio(
        self, slot: MacroSlotCard, all_slots: list[MacroSlotCard]
    ) -> None:
        self._selected_slot = slot
        for s in all_slots:
            s.set_selected(s is slot)
        label = Path(slot.script_path).stem if slot.script_path else "新巨集"
        self.editor.bind_slot(slot.slot_index, label, slot.script_path)
        self._editor_dialog.setWindowTitle(
            f"🎹 編輯巨集：#{slot.slot_index + 1} {label} — Auto_POE2"
        )

    def open_editor_for_slot(
        self, slot: MacroSlotCard, all_slots: list[MacroSlotCard]
    ) -> None:
        """綁定指定槽位並彈出雙軌時間軸編輯器視窗。"""
        self.select_slot_in_studio(slot, all_slots)
        self.open_editor_window()

    def open_editor_window(self) -> None:
        """開啟或喚起到前景的雙軌時間軸編輯器彈窗。"""
        self._editor_dialog.show()
        self._editor_dialog.raise_()
        self._editor_dialog.activateWindow()

    def open_script_in_editor(self, path: str) -> None:
        self.editor.load_json_path(path)
        self.open_editor_window()
