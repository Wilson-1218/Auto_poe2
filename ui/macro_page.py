"""
ui/macro_page.py
PySide6 Qt6 巨集中心 v2（方案 C）：
  - 雙軌並行時間軸編輯器（P1 / P2 / 雙人同時 / 目前主控 / 目前副手）
  - 實體手把即時錄製（可分軌疊錄 P1 與 P2！）
  - 四種觸發模式（單次 / 切換循環 / 按住連發 / 週期定時倒數）
  - 短巨集執行期間自動禮讓跟隨、播完自動恢復跟隨
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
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
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from automation.macro_engine import (
    ACTIVE_TRIGGER_CHOICES,
    TARGET_LABELS,
    TRIGGER_MODE_LABELS,
    VALID_TARGETS,
    VALID_TRIGGER_MODES,
    MacroAction,
    MacroEngine,
    MacroScript,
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

_MAX_MACRO_SLOTS = 5

_ACTION_LABELS: dict[str, str] = {
    "button_press": "按壓",
    "button_hold": "按住",
    "button_release": "放開",
    "joystick": "搖桿",
    "trigger": "板機",
    "wait": "等待",
}

_ACTION_COLORS: dict[str, str] = {
    "button_press": "#22C55E",
    "button_hold": "#38BDF8",
    "button_release": "#94A3B8",
    "joystick": "#A855F7",
    "trigger": "#F59E0B",
    "wait": "#64748B",
}

_SLOT_TARGET_CHOICES: list[tuple[str | None, str]] = [
    (None, "依腳本設定"),
    ("p1", "P1（控制器 1）"),
    ("p2", "P2（控制器 2）"),
    ("both", "P1 + P2 同時"),
    ("active", "目前主控"),
    ("companion", "目前副手（跟隨者）"),
]


class GlobalHotkeyRow(QWidget):
    """單條全局熱鍵設定列（鍵盤捕獲 + 清除 + 手把下拉）。"""

    def __init__(
        self,
        title: str,
        *,
        dispatcher: MainThreadDispatcher,
        on_changed: Callable[[str | None], None],
        on_capture_start: Callable[[], None],
        on_capture_end: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._dispatcher = dispatcher
        self._on_changed = on_changed
        self._on_capture_start = on_capture_start
        self._on_capture_end = on_capture_end
        self._spec: str | None = None
        self._session: KeyboardCaptureSession | None = None
        self._suppress = False

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(8)

        lbl = make_label(title, "muted")
        lbl.setFixedWidth(138)
        lay.addWidget(lbl)

        self._btn = QPushButton("點擊設定")
        self._btn.setMinimumWidth(104)
        self._btn.clicked.connect(self._start_capture)
        lay.addWidget(self._btn)

        self._clr = QPushButton("✕")
        self._clr.setFixedSize(30, 30)
        set_button_variant(self._clr, "icon")
        self._clr.clicked.connect(self._clear)
        lay.addWidget(self._clr)

        self._remark_lbl = make_label("", "gold")
        self._remark_lbl.setVisible(False)
        lay.addWidget(self._remark_lbl)

        lay.addWidget(make_label("手把：", "muted"))
        self._pad = QComboBox()
        for spec_val, disp in pad_hotkey_dropdown_items():
            self._pad.addItem(disp, spec_val)
        self._pad.currentIndexChanged.connect(self._on_pad_change)
        lay.addWidget(self._pad, 1)

    def set_value(self, spec: str | None) -> None:
        self._spec = normalize_hotkey_spec(spec) if spec else None
        self._refresh_ui()

    def set_remark(self, text: str | None) -> None:
        if text:
            self._remark_lbl.setText(f"🎮 {text}")
            self._remark_lbl.setVisible(True)
        else:
            self._remark_lbl.setText("")
            self._remark_lbl.setVisible(False)

    def _refresh_ui(self) -> None:
        set_button_variant(self._btn, "")
        if self._spec:
            self._btn.setText(f"[{format_hotkey_display(self._spec)}]")
            self._clr.setEnabled(True)
        else:
            self._btn.setText("點擊設定")
            self._clr.setEnabled(False)

        self._suppress = True
        try:
            matched = 0
            if self._spec and is_pad_hotkey(self._spec):
                for i in range(self._pad.count()):
                    if self._pad.itemData(i) == self._spec:
                        matched = i
                        break
            self._pad.setCurrentIndex(matched)
        finally:
            self._suppress = False

    def _start_capture(self) -> None:
        if self._session is not None and self._session.active:
            self._session.cancel()
            self._session = None
            self._refresh_ui()
            self._on_capture_end()
            return
        self._on_capture_start()
        set_button_variant(self._btn, "capture")
        self._btn.setText("請按任意鍵…")
        self._session = KeyboardCaptureSession(
            on_key=self._finish_capture,
            schedule=self._dispatcher.post,
        )
        self._session.start()

    def _finish_capture(self, key: str) -> None:
        self._session = None
        self._spec = normalize_hotkey_spec(key)
        self._refresh_ui()
        self._on_capture_end()
        self._on_changed(self._spec)

    def _clear(self) -> None:
        self._spec = None
        self._refresh_ui()
        self._on_changed(None)

    def _on_pad_change(self, _idx: int) -> None:
        if self._suppress:
            return
        spec = self._pad.currentData()
        if not spec:
            if self._spec and is_pad_hotkey(self._spec):
                self._clear()
            return
        self._spec = normalize_hotkey_spec(str(spec))
        self._refresh_ui()
        self._on_changed(self._spec)


class MacroSlotCard(QFrame):
    """單一巨集執行槽卡片 v2（支援目標覆寫、四種觸發模式、週期倒數與跟隨自動恢復）。"""

    def __init__(
        self,
        slot_index: int,
        *,
        dispatcher: MainThreadDispatcher,
        get_active_player: Callable[[], int],
        on_remove: Callable[[MacroSlotCard], None],
        on_capture_start: Callable[[], None],
        on_capture_end: Callable[[], None],
        controller_gate: Optional[ControllerGate],
        on_macro_cycle_start: Callable[[str, set[int]], None],
        on_macro_cycle_end: Callable[[str, set[int]], None],
        on_edit_script: Optional[Callable[[str], None]] = None,
        on_status_changed: Optional[Callable[[], None]] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("card", "true")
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
        self._on_status_changed = on_status_changed

        self._engine: Optional[MacroEngine] = None
        self._manager: Optional[GamepadManager] = None
        self._script_path: Optional[str] = None
        self._script: Optional[MacroScript] = None
        self._hotkey_str: Optional[str] = None
        self._hk_session: Optional[KeyboardCaptureSession] = None
        self._suppress_pad: bool = False
        self._countdown_sec: float = 0.0
        self._armed_waiting: bool = False
        self._remark_text: str = ""

        self.on_hotkey_changed: Optional[Callable[[str | None], None]] = None
        self.on_script_path_changed: Optional[Callable[[str | None], None]] = None
        self.on_target_changed: Optional[Callable[[str | None], None]] = None

        self._build_ui()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(8)

        # 列 1：編號 + 腳本名 + 觸發模式徽章 + 目標覆寫 + 載入 + 移除
        r1 = QHBoxLayout()
        self._badge = make_label(f"#{self._slot_index + 1}", "keycap")
        r1.addWidget(self._badge)

        self._name_lbl = make_label("尚未載入腳本…", "muted")
        self._name_lbl.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        r1.addWidget(self._name_lbl, 1)

        self._mode_badge = make_label("單次", "gold")
        r1.addWidget(self._mode_badge)

        load_btn = QPushButton("載入 JSON")
        load_btn.clicked.connect(self._on_load)
        r1.addWidget(load_btn)

        self._edit_btn = QPushButton("✏ 編輯")
        set_button_variant(self._edit_btn, "ghost")
        self._edit_btn.setToolTip("在雙軌時間軸編輯器開啟此腳本")
        self._edit_btn.setEnabled(False)
        self._edit_btn.clicked.connect(self._on_edit_clicked)
        r1.addWidget(self._edit_btn)

        r1.addWidget(make_label("目標：", "muted"))
        self._target_combo = QComboBox()
        self._target_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._target_combo.setMinimumContentsLength(8)
        for key, label in _SLOT_TARGET_CHOICES:
            self._target_combo.addItem(label, key)
        self._target_combo.currentIndexChanged.connect(self._on_target_changed)
        r1.addWidget(self._target_combo)

        rm_btn = QPushButton("✕")
        rm_btn.setFixedSize(30, 30)
        set_button_variant(rm_btn, "icon")
        rm_btn.clicked.connect(lambda: self._on_remove(self))
        r1.addWidget(rm_btn)
        lay.addLayout(r1)

        # 列 2：進度條 + 狀態／倒數
        r2 = QHBoxLayout()
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setTextVisible(False)
        r2.addWidget(self._progress, 1)

        self._status_lbl = make_label("● 停止", "mono")
        self._status_lbl.setMinimumWidth(140)
        self._status_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        r2.addWidget(self._status_lbl)
        lay.addLayout(r2)

        # 列 3：熱鍵設定 + 播放/暫停/停止
        r3 = QHBoxLayout()
        r3.addWidget(make_label("熱鍵：", "muted"))
        self._hk_btn = QPushButton("點擊設定")
        self._hk_btn.setMinimumWidth(92)
        self._hk_btn.clicked.connect(self._start_hk_capture)
        r3.addWidget(self._hk_btn)

        self._hk_clr = QPushButton("✕")
        self._hk_clr.setFixedSize(28, 28)
        set_button_variant(self._hk_clr, "icon")
        self._hk_clr.clicked.connect(self._clear_hotkey)
        r3.addWidget(self._hk_clr)

        self._remark_lbl = make_label("", "gold")
        self._remark_lbl.setVisible(False)
        r3.addWidget(self._remark_lbl)

        self._pad_combo = QComboBox()
        self._pad_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._pad_combo.setMinimumContentsLength(10)
        for spec_val, disp in pad_hotkey_dropdown_items():
            self._pad_combo.addItem(disp, spec_val)
        self._pad_combo.currentIndexChanged.connect(self._on_pad_changed)
        self._pad_combo.setMinimumWidth(140)
        r3.addWidget(self._pad_combo)

        r3.addStretch()

        self._play_btn = QPushButton("▶ 播放")
        set_button_variant(self._play_btn, "gold")
        self._play_btn.setEnabled(False)
        self._play_btn.clicked.connect(self._on_play)
        r3.addWidget(self._play_btn)

        self._pause_btn = QPushButton("⏸ 暫停")
        set_button_variant(self._pause_btn, "ghost")
        self._pause_btn.setEnabled(False)
        self._pause_btn.clicked.connect(self._on_pause)
        r3.addWidget(self._pause_btn)

        self._stop_btn = QPushButton("⏹ 停止")
        set_button_variant(self._stop_btn, "danger")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(lambda: self.stop(play_sound=True))
        r3.addWidget(self._stop_btn)
        lay.addLayout(r3)

    # ── 公開 API ──────────────────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self._engine is not None and self._engine.is_running

    @property
    def is_hold_mode(self) -> bool:
        return self._script is not None and self._script.trigger_mode == "hold"

    @property
    def script_path(self) -> str | None:
        return self._script_path

    @property
    def owner_id(self) -> str:
        return f"macro_{self._slot_index}"

    def get_target_override(self) -> str | None:
        return self._target_combo.currentData()

    def set_target_override(self, target: str | None) -> None:
        self._target_combo.blockSignals(True)
        try:
            for i in range(self._target_combo.count()):
                if self._target_combo.itemData(i) == target:
                    self._target_combo.setCurrentIndex(i)
                    return
            self._target_combo.setCurrentIndex(0)
        finally:
            self._target_combo.blockSignals(False)

    def summary_dict(self) -> dict:
        name = self._script.name if self._script else "尚未載入"
        eff_target = self.get_target_override() or (self._script.target if self._script else "p1")
        mode = self._script.trigger_mode if self._script else "once"
        return {
            "index": self._slot_index,
            "name": name,
            "hotkey": format_hotkey_display(self._hotkey_str) if self._hotkey_str else "無熱鍵",
            "remark": self._remark_text,
            "target": eff_target,
            "mode": mode,
            "countdown": self._countdown_sec,
            "armed": self._armed_waiting,
            "running": self.is_running,
            "has_script": self._script is not None,
        }

    def update_slot_number(self, new_index: int) -> None:
        self._slot_index = new_index
        self._badge.setText(f"#{new_index + 1}")

    def get_hotkey(self) -> str | None:
        return self._hotkey_str

    def set_hotkey_display(self, spec: str | None) -> None:
        self._hotkey_str = normalize_hotkey_spec(spec) if spec else None
        self._refresh_hk_ui()

    def set_remark(self, text: str | None) -> None:
        self._remark_text = (text or "").strip()
        if self._remark_text:
            self._remark_lbl.setText(f"🎮 {self._remark_text}")
            self._remark_lbl.setVisible(True)
        else:
            self._remark_lbl.setText("")
            self._remark_lbl.setVisible(False)

    def activate(self, manager: GamepadManager) -> None:
        self._manager = manager
        self._engine = MacroEngine(manager, get_active_player=self._get_active_player)
        self._engine.on_progress = lambda c, t: self._dispatcher.post(
            lambda cur=c, tot=t: self._on_progress(cur, tot)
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
        self._engine.on_cycle_start = lambda ctrls: self._dispatcher.post(
            lambda cs=set(ctrls): self._on_macro_cycle_start(self.owner_id, cs)
        )
        self._engine.on_cycle_end = lambda ctrls: self._dispatcher.post(
            lambda cs=set(ctrls): self._on_macro_cycle_end(self.owner_id, cs)
        )
        if self._script_path:
            try:
                self._engine.load_script(self._script_path)
                self._script = self._engine.script
            except Exception:
                pass
        self._refresh_ui()

    def deactivate(self) -> None:
        if self._engine and self._engine.is_running:
            self._engine.stop()
        self._countdown_sec = 0.0
        self._armed_waiting = False
        self._on_macro_cycle_end(self.owner_id, {0, 1})
        self._engine = None
        self._manager = None
        self._refresh_ui()

    def notify_active_input(self, button_name: str, *, pressed: bool = True) -> None:
        """執行緒安全轉發主控實體按鍵按下／放開狀態至引擎（供 on_active_input 0ms 喚醒）。"""
        eng = self._engine
        if eng is not None:
            eng.notify_active_input(button_name, pressed=pressed)

    def on_hotkey_press(self) -> None:
        """熱鍵按下：hold 模式啟動連發；其他模式切換播放／停止。"""
        if self._engine is None:
            return
        if self.is_hold_mode:
            if not self._engine.is_running:
                self._on_play(play_sound=False)
            return
        if self._engine.is_running:
            self.stop(play_sound=True)
        else:
            self._on_play(play_sound=True)

    def on_hotkey_release(self) -> None:
        """熱鍵放開：僅在 hold（按住連發）模式下立即停止。"""
        if self.is_hold_mode and self._engine is not None and self._engine.is_running:
            self.stop(play_sound=False)

    def toggle(self) -> None:
        self.on_hotkey_press()

    def stop(self, *, play_sound: bool = True) -> None:
        was_running = self.is_running
        if self._engine is not None:
            self._engine.stop()
        self._countdown_sec = 0.0
        self._armed_waiting = False
        self._on_macro_cycle_end(self.owner_id, {0, 1})
        if play_sound and was_running:
            play_macro_off()
        self._refresh_ui()
        self._notify()

    def load_path(self, path: str) -> None:
        p = Path(path)
        if not p.is_file():
            self._name_lbl.setText(f"⚠ 找不到：{p.name}")
            return
        self._script_path = str(p)
        if self._engine is None:
            self._preview_script(str(p))
        else:
            try:
                self._engine.load_script(str(p))
                self._script = self._engine.script
            except Exception:
                self._name_lbl.setText(f"⚠ 載入失敗：{p.name}")
                self._script_path = None
                return
        self._refresh_ui()

    # ── 內部動作 ──────────────────────────────────────────────────────

    def _on_edit_clicked(self) -> None:
        if self._script_path and self._on_edit_script is not None:
            self._on_edit_script(self._script_path)

    def _on_target_changed(self, _idx: int) -> None:
        if self.on_target_changed is not None:
            self.on_target_changed(self.get_target_override())
        self._notify()

    def _on_load(self) -> None:
        macros_dir = app_base_dir() / "macros"
        start_dir = str(macros_dir) if macros_dir.is_dir() else str(app_base_dir())
        path, _ = QFileDialog.getOpenFileName(
            self, "選擇巨集腳本", start_dir, "JSON 腳本 (*.json);;所有檔案 (*.*)"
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
            except Exception as exc:
                QMessageBox.critical(self, "腳本載入失敗", str(exc))
                return
            self._script_path = path
        self._refresh_ui()
        if self.on_script_path_changed is not None:
            self.on_script_path_changed(path)
        self._notify()

    def _preview_script(self, path: str) -> None:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            ctrl = int(data.get("controller", 0))
            target = str(data.get("target") or target_from_controller_index(ctrl))
            legacy_loop = bool(data.get("loop", False))
            mode = str(data.get("trigger_mode") or ("toggle_loop" if legacy_loop else "once"))
            actions = [
                MacroAction(
                    type=a.get("type", "wait"),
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
                for a in data.get("actions", [])
                if isinstance(a, dict)
            ]
            raw_trig = data.get("trigger_buttons")
            trig_btns = (
                [str(b) for b in raw_trig if str(b) in MACRO_VALID_BUTTONS]
                if isinstance(raw_trig, list)
                else []
            ) or ["RT"]
            raw_style = str(data.get("trigger_style") or "press").strip().lower()
            self._script = MacroScript(
                name=str(data.get("name", "未命名腳本")),
                controller=ctrl,
                target=target,
                loop=legacy_loop or mode == "toggle_loop",
                trigger_mode=mode,
                interval_sec=float(data.get("interval_sec", 0.0)),
                trigger_buttons=trig_btns,
                trigger_style="hold" if raw_style == "hold" else "press",
                actions=actions,
            )
        except Exception as exc:
            QMessageBox.critical(self, "腳本預覽失敗", str(exc))

    def _on_play(self, *, play_sound: bool = True) -> None:
        if self._engine is None or self._script is None:
            return
        if self._engine.is_running and self._engine.is_paused:
            self._engine.resume()
            self._refresh_ui()
            return
        try:
            self._engine.start(target_override=self.get_target_override())
            if play_sound:
                play_macro_on()
            self._refresh_ui()
            self._notify()
        except RuntimeError as exc:
            QMessageBox.critical(self, "啟動失敗", str(exc))

    def _on_pause(self) -> None:
        if self._engine is not None:
            self._engine.pause()
            self._refresh_ui()

    def _start_hk_capture(self) -> None:
        if self._hk_session is not None and self._hk_session.active:
            self._hk_session.cancel()
            self._hk_session = None
            self._refresh_hk_ui()
            self._on_capture_end()
            return
        self._on_capture_start()
        set_button_variant(self._hk_btn, "capture")
        self._hk_btn.setText("請按任意鍵…")
        self._hk_session = KeyboardCaptureSession(
            on_key=self._finish_hk_capture,
            schedule=self._dispatcher.post,
        )
        self._hk_session.start()

    def _finish_hk_capture(self, key: str) -> None:
        self._hk_session = None
        self._hotkey_str = normalize_hotkey_spec(key)
        self._refresh_hk_ui()
        self._on_capture_end()
        if self.on_hotkey_changed is not None:
            self.on_hotkey_changed(self._hotkey_str)
        self._notify()

    def _clear_hotkey(self) -> None:
        self._hotkey_str = None
        self._refresh_hk_ui()
        if self.on_hotkey_changed is not None:
            self.on_hotkey_changed(None)
        self._notify()

    def _on_pad_changed(self, _idx: int) -> None:
        if self._suppress_pad:
            return
        spec = self._pad_combo.currentData()
        if not spec:
            if self._hotkey_str and is_pad_hotkey(self._hotkey_str):
                self._clear_hotkey()
            return
        self._hotkey_str = normalize_hotkey_spec(str(spec))
        self._refresh_hk_ui()
        if self.on_hotkey_changed is not None:
            self.on_hotkey_changed(self._hotkey_str)
        self._notify()

    def _refresh_hk_ui(self) -> None:
        set_button_variant(self._hk_btn, "")
        if self._hotkey_str:
            self._hk_btn.setText(f"[{format_hotkey_display(self._hotkey_str)}]")
            self._hk_clr.setEnabled(True)
        else:
            self._hk_btn.setText("點擊設定")
            self._hk_clr.setEnabled(False)
        self._suppress_pad = True
        try:
            matched = 0
            if self._hotkey_str and is_pad_hotkey(self._hotkey_str):
                for i in range(self._pad_combo.count()):
                    if self._pad_combo.itemData(i) == self._hotkey_str:
                        matched = i
                        break
            self._pad_combo.setCurrentIndex(matched)
        finally:
            self._suppress_pad = False

    def _refresh_ui(self) -> None:
        has_script = self._script is not None
        sim_on = self._engine is not None
        self._edit_btn.setEnabled(bool(self._script_path and self._on_edit_script is not None))
        if has_script and self._script is not None:
            s = self._script
            ms = total_timeline_ms(s.actions)
            self._name_lbl.setText(f"{s.name}  ({len(s.actions)} 動作 · {ms}ms)")
            self._name_lbl.setStyleSheet("color: #F1F5F9; font-weight: 600;")
            mlbl = TRIGGER_MODE_LABELS.get(s.trigger_mode, s.trigger_mode)
            if s.trigger_mode == "interval":
                mlbl = f"定時 {s.interval_sec:.0f}s"
            elif s.trigger_mode == "on_active_input":
                btn_tag = "任意技" if len(s.trigger_buttons) > 2 else "/".join(s.trigger_buttons)
                verb = "按住" if s.trigger_style == "hold" else "按下"
                mlbl = f"⚔ {verb}{btn_tag} ({s.interval_sec:.0f}s)"
            self._mode_badge.setText(mlbl)
        else:
            self._name_lbl.setText("尚未載入腳本…")
            self._name_lbl.setStyleSheet("color: #8B96AD;")
            self._mode_badge.setText("—")

        if not sim_on or not has_script:
            self._status_lbl.setText("⚠ 模擬未啟動" if not sim_on else "● 停止")
            self._play_btn.setEnabled(False)
            self._pause_btn.setEnabled(False)
            self._stop_btn.setEnabled(False)
            self._progress.setValue(0)
            return

        assert self._engine is not None
        if self._engine.is_running:
            if self._engine.is_paused:
                self._status_lbl.setText("⏸ 暫停中")
                self._play_btn.setText("▶ 繼續")
                self._play_btn.setEnabled(True)
            else:
                if self._armed_waiting:
                    btn_tag = (
                        "任意技"
                        if self._script and len(self._script.trigger_buttons) > 2
                        else ("/".join(self._script.trigger_buttons) if self._script else "RT")
                    )
                    verb = (
                        "按住"
                        if self._script and self._script.trigger_style == "hold"
                        else "按"
                    )
                    self._status_lbl.setText(f"⚔ 待命(等{verb}{btn_tag})")
                elif self._countdown_sec > 0:
                    self._status_lbl.setText(f"⏱ 冷卻 {self._countdown_sec:.1f}s")
                else:
                    self._status_lbl.setText("▶ 執行中")
                self._play_btn.setText("▶ 播放")
                self._play_btn.setEnabled(False)
            self._pause_btn.setEnabled(True)
            self._stop_btn.setEnabled(True)
        else:
            self._status_lbl.setText("● 停止")
            self._play_btn.setText("▶ 播放")
            self._play_btn.setEnabled(True)
            self._pause_btn.setEnabled(False)
            self._stop_btn.setEnabled(False)
            self._progress.setValue(0)

    def _on_progress(self, cur: int, tot: int) -> None:
        self._countdown_sec = 0.0
        pct = int(round(((cur + 1) / max(1, tot)) * 100))
        self._progress.setValue(pct)
        self._status_lbl.setText(f"▶ {cur + 1}/{tot}")

    def _on_countdown(self, remaining_sec: float) -> None:
        self._countdown_sec = remaining_sec
        if self.is_running and remaining_sec > 0:
            self._status_lbl.setText(f"⏱ 冷卻 {remaining_sec:.1f}s")
            self._notify()

    def _on_armed(self, armed: bool) -> None:
        self._armed_waiting = bool(armed)
        if armed:
            self._countdown_sec = 0.0
        self._refresh_ui()
        self._notify()

    def _on_finished(self) -> None:
        self._countdown_sec = 0.0
        self._armed_waiting = False
        self._on_macro_cycle_end(self.owner_id, {0, 1})
        play_macro_off()
        self._progress.setValue(100)
        self._status_lbl.setText("✓ 完畢")
        self._play_btn.setText("▶ 播放")
        self._play_btn.setEnabled(True)
        self._pause_btn.setEnabled(False)
        self._stop_btn.setEnabled(False)
        self._notify()

    def _on_error(self, msg: str) -> None:
        self._countdown_sec = 0.0
        self._on_macro_cycle_end(self.owner_id, {0, 1})
        self._refresh_ui()
        QMessageBox.critical(self, "巨集執行錯誤", msg)
        self._notify()

    def _notify(self) -> None:
        if self._on_status_changed is not None:
            self._on_status_changed()


class MacroTimelineEditor(QWidget):
    """P1 / P2 雙軌並行時間軸編輯器 + 實體手把即時分軌錄製。"""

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
        self._selected_idx: int = -1
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # 1. 頂部腳本屬性 + 觸發模式 + 讀寫 JSON（雙列防擠壓）
        meta = make_card("true")
        meta_col = QVBoxLayout(meta)
        meta_col.setContentsMargins(12, 8, 12, 8)
        meta_col.setSpacing(6)

        m_row1 = QHBoxLayout()
        m_row1.setSpacing(8)
        m_row1.addWidget(make_label("名稱：", "muted"))
        self._name_edit = QLineEdit("新雙人協同巨集")
        m_row1.addWidget(self._name_edit, 1)

        open_btn = QPushButton("開啟")
        open_btn.clicked.connect(self._load_json)
        m_row1.addWidget(open_btn)

        tpl_btn = QPushButton("⚡ 載入範本")
        set_button_variant(tpl_btn, "ghost")
        tpl_menu = QMenu(tpl_btn)
        tpl_menu.addAction("副手 55 秒定時 Buff（週期定時）", lambda: self.apply_template("companion_buff_55s"))
        tpl_menu.addAction("主控按住 RT 副手自動補詛咒（每 8 秒）", lambda: self.apply_template("combat_hold_curse"))
        tpl_menu.addAction("雙人同步開大爆發（P1 + P2 並行）", lambda: self.apply_template("dual_burst"))
        tpl_menu.addAction("按住連發撿物／互動（A 鍵連點）", lambda: self.apply_template("hold_loot_a"))
        tpl_btn.setMenu(tpl_menu)
        m_row1.addWidget(tpl_btn)

        save_btn = QPushButton("💾 儲存")
        set_button_variant(save_btn, "gold")
        save_btn.clicked.connect(self._save_json)
        m_row1.addWidget(save_btn)
        meta_col.addLayout(m_row1)

        m_row2 = QHBoxLayout()
        m_row2.setSpacing(8)
        m_row2.addWidget(make_label("模式：", "muted"))
        self._mode_combo = QComboBox()
        for k in VALID_TRIGGER_MODES:
            self._mode_combo.addItem(TRIGGER_MODE_LABELS[k], k)
        self._mode_combo.currentIndexChanged.connect(self._sync_mode_fields)
        m_row2.addWidget(self._mode_combo)

        m_row2.addWidget(make_label("冷卻(s)：", "muted"))
        self._interval_spin = QDoubleSpinBox()
        self._interval_spin.setRange(0.0, 600.0)
        self._interval_spin.setSingleStep(1.0)
        self._interval_spin.setValue(55.0)
        m_row2.addWidget(self._interval_spin)

        m_row2.addWidget(make_label("觸發鍵：", "muted"))
        self._trig_btn_combo = QComboBox()
        for btns, style, label in ACTIVE_TRIGGER_CHOICES:
            self._trig_btn_combo.addItem(label, (list(btns), style))
        m_row2.addWidget(self._trig_btn_combo)

        m_row2.addWidget(make_label("預設軌：", "muted"))
        self._default_target_combo = QComboBox()
        for k in VALID_TARGETS:
            self._default_target_combo.addItem(TARGET_LABELS[k], k)
        self._default_target_combo.currentIndexChanged.connect(self._rebuild_views)
        m_row2.addWidget(self._default_target_combo, 1)
        meta_col.addLayout(m_row2)
        root.addWidget(meta)

        # 2. 實體手把即時錄製列（支援分軌疊錄 P1 / P2！）
        rec_card = make_card("true")
        rl = QHBoxLayout(rec_card)
        rl.setContentsMargins(12, 8, 12, 8)
        rl.setSpacing(8)

        self._rec_btn = QPushButton("🔴 開始錄製實體手把")
        set_button_variant(self._rec_btn, "danger")
        self._rec_btn.clicked.connect(self._toggle_record)
        rl.addWidget(self._rec_btn)

        rl.addWidget(make_label("錄製目標軌：", "muted"))
        self._rec_target_combo = QComboBox()
        for k in VALID_TARGETS:
            self._rec_target_combo.addItem(TARGET_LABELS[k], k)
        rl.addWidget(self._rec_target_combo)

        self._rec_merge_cb = QCheckBox("疊錄雙軌")
        self._rec_merge_cb.setToolTip("勾選後會將新錄製內容疊加至現有雙軌（可先錄 P1 再疊錄 P2）")
        self._rec_merge_cb.setChecked(True)
        rl.addWidget(self._rec_merge_cb)

        self._rec_mute_cb = QCheckBox("錄製時靜音遊戲")
        self._rec_mute_cb.setToolTip("勾選後錄製期間暫停把實體手把送往虛擬手把，避免在遊戲中誤放技能或喝水")
        self._rec_mute_cb.setChecked(False)
        rl.addWidget(self._rec_mute_cb)

        rl.addStretch()

        align_btn = QPushButton("對齊 0ms")
        set_button_variant(align_btn, "ghost")
        align_btn.clicked.connect(self._align_zero)
        rl.addWidget(align_btn)

        self._total_lbl = make_label("總時長：0 ms（0 動作）", "mono")
        rl.addWidget(self._total_lbl)
        root.addWidget(rec_card)

        # 3. 互動式 P1 / P2 雙軌並行時間軸畫布
        tl_card = make_card("true")
        tll = QVBoxLayout(tl_card)
        tll.setContentsMargins(10, 8, 10, 8)
        tll.setSpacing(4)
        tll.addWidget(
            make_label("✨ P1 / P2 雙軌並行時間軸（直接滑鼠左右拖曳色塊調整起始時間 start_ms）", "gold")
        )
        self._timeline = DualTrackTimelineWidget()
        self._timeline.action_selected.connect(self._on_timeline_selected)
        self._timeline.action_moved.connect(self._on_timeline_moved)
        tll.addWidget(self._timeline)
        root.addWidget(tl_card)

        # 4. 動作明細清單（支援拖曳排序與刪除）
        self._list = QListWidget()
        self._list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._list.setSpacing(2)
        self._list.model().rowsMoved.connect(self._on_rows_reordered)
        root.addWidget(self._list, 1)

        # 5. 底部手動新增動作列
        add_card = make_card("true")
        al = QHBoxLayout(add_card)
        al.setContentsMargins(12, 8, 12, 8)
        al.setSpacing(6)

        al.addWidget(make_label("起點(ms)：", "muted"))
        self._start_spin = QSpinBox()
        self._start_spin.setRange(0, 120000)
        self._start_spin.setSingleStep(50)
        al.addWidget(self._start_spin)

        al.addWidget(make_label("軌道：", "muted"))
        self._act_target_combo = QComboBox()
        self._act_target_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._act_target_combo.setMinimumContentsLength(10)
        for k in VALID_TARGETS:
            self._act_target_combo.addItem(TARGET_LABELS[k], k)
        al.addWidget(self._act_target_combo, 1)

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
        self._dur_spin.setValue(100)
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

    def _sync_mode_fields(self) -> None:
        mode = self._mode_combo.currentData()
        self._interval_spin.setEnabled(mode in ("interval", "on_active_input"))
        self._trig_btn_combo.setEnabled(mode == "on_active_input")

    def apply_template(self, template_id: str) -> None:
        """一鍵套用內建 POE2 雙人實戰巨集範本至雙軌時間軸編輯器。"""
        presets: dict[str, dict] = {
            "companion_buff_55s": {
                "name": "副手 55 秒定時 Buff",
                "target": "companion",
                "mode": "interval",
                "interval": 55.0,
                "trig": (["RT"], "hold"),
                "actions": [
                    MacroAction("button_press", button="Y", target="companion", start_ms=0, duration_ms=100),
                    MacroAction("button_press", button="RB", target="companion", start_ms=220, duration_ms=100),
                ],
            },
            "combat_hold_curse": {
                "name": "主控開打副手補詛咒 (8s)",
                "target": "companion",
                "mode": "on_active_input",
                "interval": 8.0,
                "trig": (["RT"], "hold"),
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
                "actions": [
                    MacroAction("button_press", button="A", target="active", start_ms=0, duration_ms=55),
                    MacroAction("wait", target="active", start_ms=55, duration_ms=65),
                ],
            },
        }
        tpl = presets.get(template_id)
        if not tpl:
            return
        self._current_path = None
        self._name_edit.setText(tpl["name"])
        for i in range(self._default_target_combo.count()):
            if self._default_target_combo.itemData(i) == tpl["target"]:
                self._default_target_combo.setCurrentIndex(i)
                break
        for i in range(self._mode_combo.count()):
            if self._mode_combo.itemData(i) == tpl["mode"]:
                self._mode_combo.setCurrentIndex(i)
                break
        self._interval_spin.setValue(float(tpl["interval"]))
        for i in range(self._trig_btn_combo.count()):
            if self._trig_btn_combo.itemData(i) == tpl["trig"]:
                self._trig_btn_combo.setCurrentIndex(i)
                break
        self._sync_mode_fields()
        self._actions = list(tpl["actions"])
        self._rebuild_views()

    def _sync_add_fields(self) -> None:
        t = str(self._type_combo.currentData())
        self._btn_combo.setEnabled(t in ("button_press", "button_hold", "button_release"))
        self._dur_spin.setEnabled(t in ("button_press", "joystick", "trigger", "wait"))

    def force_stop_recording_ui(self) -> None:
        if self._recording:
            self._recording = False
            self._rec_btn.setText("🔴 開始錄製實體手把")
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
            self._rec_btn.setText("⏹ 停止錄製（請按實體手把…）")
            set_button_variant(self._rec_btn, "capture")
        else:
            self._recording = False
            self._rec_btn.setText("🔴 開始錄製實體手把")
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

    def _on_timeline_moved(self, idx: int, new_start_ms: int) -> None:
        if 0 <= idx < len(self._actions):
            self._actions[idx].start_ms = max(0, int(new_start_ms))
            self._rebuild_views()

    def _on_rows_reordered(self, *_args) -> None:
        reordered: list[MacroAction] = []
        for i in range(self._list.count()):
            data = self._list.item(i).data(Qt.ItemDataRole.UserRole)
            if isinstance(data, MacroAction):
                reordered.append(data)
        self._actions = reordered
        self._rebuild_views()

    def _rebuild_views(self) -> None:
        def_target = str(self._default_target_combo.currentData() or "p1")
        self._timeline.set_timeline(
            self._actions,
            default_target=def_target,
            selected_index=self._selected_idx,
        )
        spans = compute_action_spans(self._actions)
        tot = total_timeline_ms(self._actions)
        self._total_lbl.setText(f"總時長：{tot} ms（{len(self._actions)} 動作）")

        self._list.clear()
        for idx, (act, (s_ms, _)) in enumerate(zip(self._actions, spans)):
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, act)
            item.setSizeHint(QSize(0, 38))
            self._list.addItem(item)
            self._list.setItemWidget(item, self._make_row(idx, act, s_ms, def_target))

    def _make_row(
        self, idx: int, act: MacroAction, start_ms: int, def_target: str
    ) -> QWidget:
        row = make_card("elev")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(10, 3, 10, 3)
        lay.setSpacing(8)

        grip = QLabel("⋮⋮")
        grip.setStyleSheet("color: #D8A956; font-family: Consolas; font-weight: 700;")
        lay.addWidget(grip)

        t_lbl = make_label(f"@{start_ms}ms", "mono")
        t_lbl.setFixedWidth(68)
        lay.addWidget(t_lbl)

        tgt = act.target or def_target
        tgt_role = (
            "p2_badge"
            if tgt in ("p2", "companion")
            else ("gold" if tgt == "both" else "p1_badge")
        )
        tgt_short = {
            "p1": "P1",
            "p2": "P2",
            "both": "P1+P2",
            "active": "主控",
            "companion": "副手",
        }.get(tgt, tgt)
        tgt_pill = make_label(tgt_short, tgt_role)
        tgt_pill.setFixedWidth(68)
        tgt_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(tgt_pill)

        col = _ACTION_COLORS.get(act.type, "#64748B")
        badge = QLabel(_ACTION_LABELS.get(act.type, act.type))
        badge.setFixedWidth(44)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(
            f"background: {col}; color: #0B0E14; border-radius: 4px; font-weight: 700; font-size: 11px;"
        )
        lay.addWidget(badge)

        detail = act.button or (
            f"{act.stick} ({act.x:.2f},{act.y:.2f})" if act.type == "joystick" else act.type
        )
        lay.addWidget(QLabel(detail), 1)
        lay.addWidget(make_label(f"{act.duration_ms}ms", "mono"))

        rm = QPushButton("✕")
        rm.setFixedSize(28, 28)
        set_button_variant(rm, "icon")
        rm.clicked.connect(lambda _c=False, i=idx: self._remove_action(i))
        lay.addWidget(rm)
        return row

    def _load_json(self) -> None:
        mdir = app_base_dir() / "macros"
        path, _ = QFileDialog.getOpenFileName(
            self, "開啟巨集 JSON", str(mdir if mdir.is_dir() else app_base_dir()), "JSON (*.json)"
        )
        if not path:
            return
        self.load_json_path(path)

    def load_json_path(self, path: str) -> None:
        """從指定檔案路徑載入腳本至雙軌時間軸編輯器。"""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self._current_path = Path(path)
            self._name_edit.setText(str(data.get("name", Path(path).stem)))
            ctrl = int(data.get("controller", 0))
            def_t = str(data.get("target") or target_from_controller_index(ctrl))
            for i in range(self._default_target_combo.count()):
                if self._default_target_combo.itemData(i) == def_t:
                    self._default_target_combo.setCurrentIndex(i)
            legacy_loop = bool(data.get("loop", False))
            mode = str(data.get("trigger_mode") or ("toggle_loop" if legacy_loop else "once"))
            for i in range(self._mode_combo.count()):
                if self._mode_combo.itemData(i) == mode:
                    self._mode_combo.setCurrentIndex(i)
            self._interval_spin.setValue(max(0.0, float(data.get("interval_sec", 55.0))))
            raw_tb = data.get("trigger_buttons")
            raw_style = str(data.get("trigger_style") or "press").strip().lower()
            norm_style = "hold" if raw_style == "hold" else "press"
            if isinstance(raw_tb, list) and raw_tb:
                norm_tb = [str(b) for b in raw_tb]
                for i in range(self._trig_btn_combo.count()):
                    item_data = self._trig_btn_combo.itemData(i)
                    if item_data == (norm_tb, norm_style):
                        self._trig_btn_combo.setCurrentIndex(i)
                        break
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
            # 將無 start_ms 的舊腳本自動展開為絕對時間軸以便拖曳編輯
            spans = compute_action_spans(parsed)
            for act, (s_ms, _) in zip(parsed, spans):
                if act.start_ms is None:
                    act.start_ms = s_ms
            self._actions = parsed
            self._rebuild_views()
        except Exception as exc:
            QMessageBox.critical(self, "開啟失敗", str(exc))

    def _save_json(self) -> None:
        mdir = app_base_dir() / "macros"
        mdir.mkdir(parents=True, exist_ok=True)
        default_name = (
            str(self._current_path) if self._current_path else str(mdir / "coop_macro.json")
        )
        path, _ = QFileDialog.getSaveFileName(self, "儲存巨集 JSON", default_name, "JSON (*.json)")
        if not path:
            return
        mode = str(self._mode_combo.currentData() or "once")
        def_target = str(self._default_target_combo.currentData() or "p1")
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
            "name": self._name_edit.text().strip() or "未命名腳本",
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
            "actions": serialized,
        }
        try:
            Path(path).write_text(
                json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            self._current_path = Path(path)
            if self._on_script_saved is not None:
                self._on_script_saved(str(Path(path).resolve()))
            QMessageBox.information(self, "已儲存", f"雙軌協同巨集已儲存至：\n{path}")
        except Exception as exc:
            QMessageBox.critical(self, "儲存失敗", str(exc))


class MacroCenterPage(QWidget):
    """巨集中心 v2（全局熱鍵 + 多槽巨集 + P1/P2 雙軌編輯器與手把錄製）。"""

    def __init__(
        self,
        *,
        dispatcher: MainThreadDispatcher,
        on_global_hotkey_changed: Callable[[str, str | None], None],
        on_add_slot: Callable[[], None],
        on_start_record: Callable[[str, bool], bool],
        on_stop_record: Callable[[], list[MacroAction]],
        on_script_saved: Optional[Callable[[str], None]] = None,
        on_capture_start: Callable[[], None],
        on_capture_end: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 14)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label("巨集中心 v2（雙軌協同）", "h1"))
        tcol.addWidget(
            make_label(
                "P1/P2 雙軌並行 · 單次／循環／按住連發／週期倒數 · 手把錄製 · 播完自動恢復跟隨",
                "muted",
            )
        )
        hdr.addLayout(tcol)
        hdr.addStretch()

        seg = QWidget()
        seg.setProperty("segwrap", "true")
        sl = QHBoxLayout(seg)
        sl.setContentsMargins(4, 4, 4, 4)
        sl.setSpacing(4)
        self._sub_slots_btn = QPushButton("執行槽位")
        self._sub_slots_btn.setProperty("seg", "true")
        self._sub_slots_btn.clicked.connect(lambda: self._select_sub(0))
        sl.addWidget(self._sub_slots_btn)

        self._sub_editor_btn = QPushButton("✨ 雙軌時間軸編輯器")
        self._sub_editor_btn.setProperty("seg", "true")
        self._sub_editor_btn.clicked.connect(lambda: self._select_sub(1))
        sl.addWidget(self._sub_editor_btn)
        hdr.addWidget(seg)
        root.addLayout(hdr)

        self._stack = QStackedWidget()
        root.addWidget(self._stack, 1)

        # Sub 0: 執行槽位 + 2 條全局熱鍵（移除雙槽同步）
        slots_page = QWidget()
        spl = QVBoxLayout(slots_page)
        spl.setContentsMargins(0, 0, 0, 0)
        spl.setSpacing(10)

        hk_card = make_card("true")
        hkl = QVBoxLayout(hk_card)
        hkl.setContentsMargins(14, 10, 14, 10)
        hkl.setSpacing(4)
        hkl.addWidget(make_label("全局控制熱鍵", "h2"))

        self.row_global_stop = GlobalHotkeyRow(
            "全局停止巨集：",
            dispatcher=dispatcher,
            on_changed=lambda v: on_global_hotkey_changed("global_stop", v),
            on_capture_start=on_capture_start,
            on_capture_end=on_capture_end,
        )
        self.row_phys_route = GlobalHotkeyRow(
            "切換主控 (P1↔P2)：",
            dispatcher=dispatcher,
            on_changed=lambda v: on_global_hotkey_changed("physical_route_toggle", v),
            on_capture_start=on_capture_start,
            on_capture_end=on_capture_end,
        )
        self.row_companion_interact = GlobalHotkeyRow(
            "副手單鍵互動 (A)：",
            dispatcher=dispatcher,
            on_changed=lambda v: on_global_hotkey_changed("companion_interact", v),
            on_capture_start=on_capture_start,
            on_capture_end=on_capture_end,
        )
        hkl.addWidget(self.row_global_stop)
        hkl.addWidget(self.row_phys_route)
        hkl.addWidget(self.row_companion_interact)
        spl.addWidget(hk_card)

        bar = QHBoxLayout()
        self.slot_count_lbl = make_label("0 / 5 個槽位", "mono")
        bar.addWidget(self.slot_count_lbl)
        bar.addStretch()
        self.add_slot_btn = QPushButton("+ 新增巨集槽位")
        set_button_variant(self.add_slot_btn, "gold")
        self.add_slot_btn.clicked.connect(on_add_slot)
        bar.addWidget(self.add_slot_btn)
        spl.addLayout(bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        self.slots_layout = QVBoxLayout(body)
        self.slots_layout.setContentsMargins(0, 0, 4, 0)
        self.slots_layout.setSpacing(8)
        self.slots_layout.addStretch()
        scroll.setWidget(body)
        spl.addWidget(scroll, 1)

        self._stack.addWidget(slots_page)

        # Sub 1: P1 / P2 雙軌編輯器 + 實體手把錄製
        self.editor = MacroTimelineEditor(
            on_start_record=on_start_record,
            on_stop_record=on_stop_record,
            on_script_saved=on_script_saved,
        )
        self._stack.addWidget(self.editor)

        self._select_sub(0)

    def open_script_in_editor(self, path: str) -> None:
        """從槽位一鍵跳轉至雙軌時間軸編輯器並載入該腳本。"""
        self.editor.load_json_path(path)
        self._select_sub(1)

    def _select_sub(self, idx: int) -> None:
        self._stack.setCurrentIndex(idx)
        self._sub_slots_btn.setProperty("active", "true" if idx == 0 else "false")
        self._sub_editor_btn.setProperty("active", "true" if idx == 1 else "false")
        repolish(self._sub_slots_btn)
        repolish(self._sub_editor_btn)
