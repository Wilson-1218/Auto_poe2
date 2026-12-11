"""
ui/survival_page.py
PySide6 Qt6 副手智慧保命監控頁面（1080p 原版球體像素偵測 → 自動喝水／護盾保命／補魔）。
"""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from automation.survival_monitor import (
    SURVIVAL_MODE_LABELS,
    SURVIVAL_TARGET_LABELS,
    SurvivalMonitor,
    SurvivalSnapshot,
)
from core.constants import MACRO_VALID_BUTTONS
from core.gamepad_manager import GamepadManager
from core.profile_manager import ProfileManager
from ui.qt_utils import (
    MainThreadDispatcher,
    make_card,
    make_label,
    set_button_variant,
)
from vision.shared_follow_vision import SharedFollowVision
from vision.vital_globe_detector import PlayerVitals

_FLASK_BUTTON_CHOICES: list[str] = [
    "D-PAD LEFT",
    "D-PAD RIGHT",
    "D-PAD UP",
    "D-PAD DOWN",
    "B",
    "A",
    "X",
    "Y",
    "LB",
    "RB",
    "LT",
    "RT",
]


def _bar_style(fill_hex: str) -> str:
    return (
        "QProgressBar { background: #141820; border: 1px solid #252B37; border-radius: 5px; height: 14px; }"
        f"QProgressBar::chunk {{ background: {fill_hex}; border-radius: 4px; }}"
    )


class _PlayerVitalsCard(QWidget):
    """單一角色（P1 / P2）的即時生命／護盾／魔力監控卡片。"""

    def __init__(
        self,
        *,
        card_kind: str,
        badge_text: str,
        badge_role: str,
        title: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        card = make_card(card_kind)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.addWidget(make_label(badge_text, badge_role))
        hdr.addWidget(make_label(title, "h2"))
        hdr.addStretch()
        self._state_lbl = make_label("待命", "muted")
        hdr.addWidget(self._state_lbl)
        lay.addLayout(hdr)

        self._life_bar, self._life_val = self._make_meter(lay, "生命 HP", "#DC2626")
        self._es_bar, self._es_val = self._make_meter(lay, "護盾 ES", "#38BDF8")
        self._mana_bar, self._mana_val = self._make_meter(lay, "魔力 MP", "#2563EB")

    @staticmethod
    def _make_meter(
        parent_lay: QVBoxLayout, label: str, color: str
    ) -> tuple[QProgressBar, QLabel]:
        row = QHBoxLayout()
        lbl = make_label(label, "muted")
        lbl.setFixedWidth(58)
        row.addWidget(lbl)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setTextVisible(False)
        bar.setStyleSheet(_bar_style(color))
        row.addWidget(bar, 1)
        val = make_label("—", "mono")
        val.setFixedWidth(52)
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(val)
        parent_lay.addLayout(row)
        return bar, val

    def update_vitals(self, v: PlayerVitals, *, monitored: bool) -> None:
        if not v.hud_visible:
            self._state_lbl.setText("未偵測到遊戲球體（靜默）")
            self._state_lbl.setStyleSheet("color: #64748B; font-size: 12px;")
            self._life_bar.setValue(0)
            self._es_bar.setValue(0)
            self._mana_bar.setValue(0)
            self._life_val.setText("—")
            self._es_val.setText("—")
            self._mana_val.setText("—")
            return

        role_txt = "🛡 監控中" if monitored else "僅顯示"
        ci_txt = " · CI 純盾" if v.is_ci_globe else ""
        self._state_lbl.setText(f"{role_txt}{ci_txt}")
        self._state_lbl.setStyleSheet(
            "color: #4ADE80; font-weight: 700; font-size: 12px;"
            if monitored
            else "color: #8B96AD; font-size: 12px;"
        )
        self._life_bar.setValue(int(round(v.life_pct)))
        self._es_bar.setValue(int(round(v.es_pct)))
        self._mana_bar.setValue(int(round(v.mana_pct)))
        self._life_val.setText("CI" if v.is_ci_globe else f"{v.life_pct:.0f}%")
        self._es_val.setText(f"{v.es_pct:.0f}%" if v.has_es else "0%")
        self._mana_val.setText(f"{v.mana_pct:.0f}%")

    def reset_idle(self) -> None:
        self._state_lbl.setText("待命")
        self._state_lbl.setStyleSheet("color: #8B96AD; font-size: 12px;")
        for bar, lbl in (
            (self._life_bar, self._life_val),
            (self._es_bar, self._es_val),
            (self._mana_bar, self._mana_val),
        ):
            bar.setValue(0)
            lbl.setText("—")


class SurvivalPage(QWidget):
    """副手智慧保命監控主頁（零改檔 1080p 球體偵測 + 自動喝水／補魔）。"""

    def __init__(
        self,
        *,
        profile_manager: ProfileManager,
        get_manager: Callable[[], Optional[GamepadManager]],
        get_active_player: Callable[[], int],
        dispatcher: MainThreadDispatcher,
        on_status_changed: Optional[Callable[[], None]] = None,
        on_app_settings_changed: Optional[Callable[[], None]] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._profiles = profile_manager
        self._get_manager = get_manager
        self._get_active_player = get_active_player
        self._dispatcher = dispatcher
        self._on_status_changed = on_status_changed
        self._on_app_settings_changed = on_app_settings_changed

        self._monitor: Optional[SurvivalMonitor] = None
        self._shared_vision: Optional[SharedFollowVision] = None
        self._last_snapshot: Optional[SurvivalSnapshot] = None
        self._loading: bool = False

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(300)
        self._save_timer.timeout.connect(lambda: self._save_settings(persist=True))

        self._build_ui()
        self.reload_ui_from_profile()

    # ── 公開 API ──────────────────────────────────────────────────────

    @property
    def is_monitoring(self) -> bool:
        return self._monitor is not None and self._monitor.is_running

    @property
    def last_snapshot(self) -> Optional[SurvivalSnapshot]:
        return self._last_snapshot

    def summary_for_hud(self) -> tuple[str, bool]:
        if not self.is_monitoring:
            return ("", False)
        snap = self._last_snapshot
        if snap is None:
            return ("保命 ON", False)
        # 顯示主要監控對象（預設為副手）
        pi = snap.monitored_players[0] if snap.monitored_players else 1
        v = snap.p1 if pi == 0 else snap.p2
        if not v.hud_visible:
            return ("保命 待命", False)
        tag = f"P{pi + 1}"
        if v.is_ci_globe or self._mode_combo.currentData() == "es":
            return (f"🛡{tag} ES {v.es_pct:.0f}%", snap.alert_active)
        return (f"🛡{tag} HP {v.life_pct:.0f}%", snap.alert_active)

    def set_shared_vision(self, shared: Optional[SharedFollowVision]) -> None:
        self._shared_vision = shared
        if self._monitor is not None:
            self._monitor.shared_vision = shared

    def set_external_pause(self, paused: bool) -> None:
        if self._monitor is not None:
            self._monitor.set_external_pause(paused)

    def set_capture_target(
        self, capture_target: str, *, game_window_keyword: str | None = None
    ) -> None:
        if self._monitor is not None:
            self._monitor.capture_target = str(capture_target or "auto")
            if game_window_keyword is not None:
                self._monitor.game_window_keyword = str(
                    game_window_keyword or "Path of Exile"
                )
            self._monitor._last_rect_resolve_at = 0.0

    def on_simulation_start(self) -> None:
        mgr = self._get_manager()
        if mgr is None:
            return
        self._monitor = SurvivalMonitor(
            mgr, get_active_player=self._get_active_player
        )
        self._apply_to_monitor(self._monitor)
        self._monitor.shared_vision = self._shared_vision
        self._monitor.on_update = lambda snap: self._dispatcher.post(
            lambda s=snap: self._on_snapshot(s)
        )
        self._toggle_btn.setEnabled(True)
        if self._auto_start_cb.isChecked():
            self._monitor.start()
        self._refresh_toggle_btn()
        self._notify()

    def on_simulation_stop(self) -> None:
        if self._monitor is not None:
            self._monitor.stop(join=True)
            self._monitor = None
        self._last_snapshot = None
        self._p1_card.reset_idle()
        self._p2_card.reset_idle()
        self._toggle_btn.setEnabled(False)
        self._refresh_toggle_btn()
        self._notify()

    def toggle_monitoring(self) -> None:
        if self._monitor is None:
            return
        if self._monitor.is_running:
            self._monitor.stop(join=True)
            self._last_snapshot = None
            self._p1_card.reset_idle()
            self._p2_card.reset_idle()
        else:
            self._apply_to_monitor(self._monitor)
            self._monitor.start()
        self._refresh_toggle_btn()
        self._notify()

    def flush_pending_save(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._save_settings(persist=True)

    # ── UI 建構 ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        body = QWidget()
        scroll.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(20, 18, 20, 20)
        root.setSpacing(14)

        # 標題與主開關
        hdr = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label("智慧保命監控（自動喝水／護盾）", "h1"))
        tcol.addWidget(
            make_label(
                "全解析度原版 POE2 左下／右下血盾球像素監控（720p–4K / 21:9）· 支援 CI 純盾流 · 過場自動靜默",
                "muted",
            )
        )
        hdr.addLayout(tcol)
        hdr.addStretch()

        self._auto_start_cb = QCheckBox("啟動模擬時自動開啟")
        self._auto_start_cb.setToolTip("勾選後每次按左側「啟動模擬」時會自動開啟血量／護盾保命監控")
        self._auto_start_cb.toggled.connect(lambda _: self._on_ui_changed())
        hdr.addWidget(self._auto_start_cb)

        self._toggle_btn = QPushButton("▶ 啟動保命監控")
        set_button_variant(self._toggle_btn, "success")
        self._toggle_btn.setEnabled(False)
        self._toggle_btn.setMinimumWidth(148)
        self._toggle_btn.clicked.connect(self.toggle_monitoring)
        hdr.addWidget(self._toggle_btn)
        root.addLayout(hdr)

        # P1 / P2 即時血盾魔力監控卡
        vitals_row = QHBoxLayout()
        vitals_row.setSpacing(12)
        self._p1_card = _PlayerVitalsCard(
            card_kind="p1", badge_text="P1", badge_role="p1_badge", title="左下球體（控制器 1）"
        )
        self._p2_card = _PlayerVitalsCard(
            card_kind="p2", badge_text="P2", badge_role="p2_badge", title="右下球體（控制器 2）"
        )
        vitals_row.addWidget(self._p1_card, 1)
        vitals_row.addWidget(self._p2_card, 1)
        root.addLayout(vitals_row)

        # 規則設定雙欄
        rules_grid = QGridLayout()
        rules_grid.setSpacing(12)

        # 左卡：生命／護盾保命規則
        life_card = make_card("true")
        ll = QVBoxLayout(life_card)
        ll.setContentsMargins(16, 14, 16, 14)
        ll.setSpacing(10)
        ll.addWidget(make_label("🧪 生命／護盾保命規則", "h2"))

        r_tgt = QHBoxLayout()
        r_tgt.addWidget(make_label("監控對象：", "muted"))
        self._target_combo = QComboBox()
        for k, v in SURVIVAL_TARGET_LABELS.items():
            self._target_combo.addItem(v, k)
        self._target_combo.currentIndexChanged.connect(lambda _: self._on_ui_changed())
        r_tgt.addWidget(self._target_combo, 1)
        ll.addLayout(r_tgt)

        r_mode = QHBoxLayout()
        r_mode.addWidget(make_label("判斷依據：", "muted"))
        self._mode_combo = QComboBox()
        for k, v in SURVIVAL_MODE_LABELS.items():
            self._mode_combo.addItem(v, k)
        self._mode_combo.currentIndexChanged.connect(lambda _: self._on_ui_changed())
        r_mode.addWidget(self._mode_combo, 1)
        ll.addLayout(r_mode)

        self._sliders: dict[str, tuple[QSlider, QLabel, Callable[[int], str]]] = {}
        self._add_slider(ll, "life_th", "生命低於此門檻喝水", 15, 90, 55, lambda v: f"{v} %")
        self._add_slider(ll, "es_th", "護盾低於此門檻觸發", 15, 90, 45, lambda v: f"{v} %")
        self._add_slider(ll, "life_cd", "保命動作冷卻時間", 5, 150, 35, lambda v: f"{v/10:.1f} s")
        self._add_slider(ll, "confirm", "防誤觸連續確認幀", 1, 5, 2, lambda v: f"{v} 幀")

        r_btn = QHBoxLayout()
        r_btn.addWidget(make_label("觸發虛擬按鍵：", "muted"))
        self._flask_btn_combo = QComboBox()
        btn_list = list(_FLASK_BUTTON_CHOICES) + [
            b for b in sorted(MACRO_VALID_BUTTONS) if b not in _FLASK_BUTTON_CHOICES
        ]
        self._flask_btn_combo.addItems(btn_list)
        self._flask_btn_combo.currentTextChanged.connect(lambda _: self._on_ui_changed())
        r_btn.addWidget(self._flask_btn_combo, 1)
        ll.addLayout(r_btn)
        ll.addStretch()
        rules_grid.addWidget(life_card, 0, 0)

        # 右卡：選配魔力藥水 + 觸發統計
        mana_card = make_card("true")
        ml = QVBoxLayout(mana_card)
        ml.setContentsMargins(16, 14, 16, 14)
        ml.setSpacing(10)
        ml.addWidget(make_label("💧 魔力藥水（選配）與觸發紀錄", "h2"))

        self._mana_cb = QCheckBox("啟用魔力過低自動補魔")
        self._mana_cb.setToolTip("持續監測魔力球比例，低於門檻自動按指定魔力藥水鍵")
        self._mana_cb.toggled.connect(lambda _: self._on_ui_changed())
        ml.addWidget(self._mana_cb)

        self._add_slider(ml, "mana_th", "魔力低於此門檻補魔", 10, 75, 30, lambda v: f"{v} %")
        self._add_slider(ml, "mana_cd", "補魔冷卻時間", 10, 150, 40, lambda v: f"{v/10:.1f} s")

        r_mbtn = QHBoxLayout()
        r_mbtn.addWidget(make_label("補魔虛擬按鍵：", "muted"))
        self._mana_btn_combo = QComboBox()
        self._mana_btn_combo.addItems(btn_list)
        self._mana_btn_combo.currentTextChanged.connect(lambda _: self._on_ui_changed())
        r_mbtn.addWidget(self._mana_btn_combo, 1)
        ml.addLayout(r_mbtn)

        stat_box = make_card("elev")
        stl = QVBoxLayout(stat_box)
        stl.setContentsMargins(12, 10, 12, 10)
        stl.setSpacing(4)
        self._count_lbl = make_label("保命觸發：0 次 · 補魔觸發：0 次", "mono")
        stl.addWidget(self._count_lbl)
        self._event_lbl = make_label("最近事件：尚無觸發紀錄", "muted")
        self._event_lbl.setWordWrap(True)
        stl.addWidget(self._event_lbl)
        ml.addWidget(stat_box)
        ml.addStretch()
        rules_grid.addWidget(mana_card, 0, 1)

        rules_grid.setColumnStretch(0, 1)
        rules_grid.setColumnStretch(1, 1)
        root.addLayout(rules_grid)

        # 底部全寬卡：雙人同步閃避（Co-op Dodge）
        dodge_card = make_card("true")
        dl = QVBoxLayout(dodge_card)
        dl.setContentsMargins(16, 12, 16, 12)
        dl.setSpacing(8)
        dhdr = QHBoxLayout()
        dhdr.addWidget(make_label("🤸 雙人同步閃避（Co-op Dodge Mirroring）", "h2"))
        dhdr.addStretch()
        self._dodge_cb = QCheckBox("啟用同步閃避（主控按翻滾鍵時，副手依主控搖桿方向同步翻滾躲王招）")
        self._dodge_cb.setToolTip(
            "主控按下翻滾鍵時，自動擷取主控當下左搖桿方向並將副手朝同方向翻滾（期間短暫禮讓自動跟隨，完成後自動恢復）"
        )
        self._dodge_cb.toggled.connect(lambda _: self._on_dodge_changed())
        dhdr.addWidget(self._dodge_cb)
        dl.addLayout(dhdr)

        drow = QHBoxLayout()
        drow.setSpacing(10)
        dodge_btns = ["B", "A", "X", "Y", "LB", "RB", "LT", "RT"]
        drow.addWidget(make_label("主控翻滾鍵：", "muted"))
        self._dodge_trig_combo = QComboBox()
        self._dodge_trig_combo.addItems(dodge_btns)
        self._dodge_trig_combo.currentTextChanged.connect(lambda _: self._on_dodge_changed())
        drow.addWidget(self._dodge_trig_combo)

        drow.addWidget(make_label("副手閃避鍵：", "muted"))
        self._dodge_comp_combo = QComboBox()
        self._dodge_comp_combo.addItems(dodge_btns)
        self._dodge_comp_combo.currentTextChanged.connect(lambda _: self._on_dodge_changed())
        drow.addWidget(self._dodge_comp_combo)

        drow.addWidget(make_label("延遲：", "muted"))
        self._dodge_delay_sl = QSlider(Qt.Orientation.Horizontal)
        self._dodge_delay_sl.setRange(0, 200)
        self._dodge_delay_sl.setValue(40)
        self._dodge_delay_lbl = make_label("40ms", "mono")
        self._dodge_delay_sl.valueChanged.connect(self._on_dodge_slider)
        drow.addWidget(self._dodge_delay_sl, 1)
        drow.addWidget(self._dodge_delay_lbl)

        drow.addWidget(make_label("冷卻：", "muted"))
        self._dodge_cd_sl = QSlider(Qt.Orientation.Horizontal)
        self._dodge_cd_sl.setRange(3, 30)
        self._dodge_cd_sl.setValue(8)
        self._dodge_cd_lbl = make_label("0.8s", "mono")
        self._dodge_cd_sl.valueChanged.connect(self._on_dodge_slider)
        drow.addWidget(self._dodge_cd_sl, 1)
        drow.addWidget(self._dodge_cd_lbl)
        dl.addLayout(drow)
        root.addWidget(dodge_card)
        root.addStretch()

    def _add_slider(
        self,
        parent_lay: QVBoxLayout,
        key: str,
        label: str,
        lo: int,
        hi: int,
        val: int,
        fmt: Callable[[int], str],
    ) -> None:
        row = QHBoxLayout()
        lbl = make_label(label, "muted")
        lbl.setFixedWidth(134)
        row.addWidget(lbl)
        sl = QSlider(Qt.Orientation.Horizontal)
        sl.setRange(lo, hi)
        sl.setValue(val)
        val_lbl = make_label(fmt(val), "mono")
        val_lbl.setFixedWidth(56)
        val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        sl.valueChanged.connect(lambda v, k=key: self._on_slider_val(k, v))
        row.addWidget(sl, 1)
        row.addWidget(val_lbl)
        parent_lay.addLayout(row)
        self._sliders[key] = (sl, val_lbl, fmt)

    def _on_slider_val(self, key: str, value: int) -> None:
        _, lbl, fmt = self._sliders[key]
        lbl.setText(fmt(value))
        if not self._loading:
            self._save_settings(persist=False)
            self._save_timer.start()

    # ── 設定讀寫與套用 ────────────────────────────────────────────────

    def reload_ui_from_profile(self) -> None:
        self._loading = True
        try:
            cfg = self._profiles.get_survival_settings()
            self._auto_start_cb.setChecked(bool(cfg.get("auto_start", False)))
            self._set_combo_by_data(self._target_combo, str(cfg.get("target_mode", "companion")))
            self._set_combo_by_data(self._mode_combo, str(cfg.get("monitor_mode", "life")))
            self._sliders["life_th"][0].setValue(int(round(float(cfg.get("life_threshold_pct", 55.0)))))
            self._sliders["es_th"][0].setValue(int(round(float(cfg.get("es_threshold_pct", 45.0)))))
            self._sliders["life_cd"][0].setValue(int(round(float(cfg.get("flask_cooldown_sec", 3.5)) * 10)))
            self._sliders["confirm"][0].setValue(int(cfg.get("confirm_frames", 2)))
            self._flask_btn_combo.setCurrentText(str(cfg.get("flask_button", "D-PAD LEFT")))

            self._mana_cb.setChecked(bool(cfg.get("mana_enabled", False)))
            self._sliders["mana_th"][0].setValue(int(round(float(cfg.get("mana_threshold_pct", 30.0)))))
            self._sliders["mana_cd"][0].setValue(int(round(float(cfg.get("mana_cooldown_sec", 4.0)) * 10)))
            self._mana_btn_combo.setCurrentText(str(cfg.get("mana_button", "D-PAD RIGHT")))

            acfg = self._profiles.get_app_settings()
            self._dodge_cb.setChecked(bool(acfg.get("coop_dodge_enabled", False)))
            self._dodge_trig_combo.setCurrentText(str(acfg.get("coop_dodge_trigger_button", "B")))
            self._dodge_comp_combo.setCurrentText(str(acfg.get("coop_dodge_companion_button", "B")))
            self._dodge_delay_sl.setValue(int(acfg.get("coop_dodge_delay_ms", 40)))
            self._dodge_cd_sl.setValue(int(round(float(acfg.get("coop_dodge_cooldown_sec", 0.8)) * 10)))
            self._dodge_delay_lbl.setText(f"{self._dodge_delay_sl.value()}ms")
            self._dodge_cd_lbl.setText(f"{self._dodge_cd_sl.value() / 10:.1f}s")
        finally:
            self._loading = False

    def _on_dodge_slider(self) -> None:
        self._dodge_delay_lbl.setText(f"{self._dodge_delay_sl.value()}ms")
        self._dodge_cd_lbl.setText(f"{self._dodge_cd_sl.value() / 10:.1f}s")
        if not self._loading:
            self._on_dodge_changed(persist=False)
            self._save_timer.start()

    def _on_dodge_changed(self, *, persist: bool = True) -> None:
        if self._loading:
            return
        acfg = dict(self._profiles.get_app_settings())
        acfg.update(
            {
                "coop_dodge_enabled": self._dodge_cb.isChecked(),
                "coop_dodge_trigger_button": self._dodge_trig_combo.currentText(),
                "coop_dodge_companion_button": self._dodge_comp_combo.currentText(),
                "coop_dodge_delay_ms": int(self._dodge_delay_sl.value()),
                "coop_dodge_cooldown_sec": round(self._dodge_cd_sl.value() / 10.0, 2),
            }
        )
        self._profiles.set_app_settings(acfg, persist=persist)
        if self._on_app_settings_changed is not None:
            self._on_app_settings_changed()

    @staticmethod
    def _set_combo_by_data(combo: QComboBox, value: str) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == value:
                combo.setCurrentIndex(i)
                return

    def _collect_settings(self) -> dict:
        return {
            "auto_start": self._auto_start_cb.isChecked(),
            "target_mode": str(self._target_combo.currentData() or "companion"),
            "monitor_mode": str(self._mode_combo.currentData() or "life"),
            "life_threshold_pct": float(self._sliders["life_th"][0].value()),
            "es_threshold_pct": float(self._sliders["es_th"][0].value()),
            "flask_button": self._flask_btn_combo.currentText(),
            "flask_cooldown_sec": round(self._sliders["life_cd"][0].value() / 10.0, 2),
            "confirm_frames": int(self._sliders["confirm"][0].value()),
            "mana_enabled": self._mana_cb.isChecked(),
            "mana_threshold_pct": float(self._sliders["mana_th"][0].value()),
            "mana_button": self._mana_btn_combo.currentText(),
            "mana_cooldown_sec": round(self._sliders["mana_cd"][0].value() / 10.0, 2),
            "update_fps": 6.0,
        }

    def _on_ui_changed(self) -> None:
        if not self._loading:
            self._save_settings(persist=True)

    def _save_settings(self, *, persist: bool = True) -> None:
        cfg = self._collect_settings()
        self._profiles.set_survival_settings(cfg, persist=persist)
        if self._monitor is not None:
            self._apply_to_monitor(self._monitor)
        self._notify()

    def _apply_to_monitor(self, mon: SurvivalMonitor) -> None:
        cfg = self._collect_settings()
        mon.target_mode = str(cfg["target_mode"])
        mon.monitor_mode = str(cfg["monitor_mode"])
        mon.life_threshold_pct = float(cfg["life_threshold_pct"])
        mon.es_threshold_pct = float(cfg["es_threshold_pct"])
        mon.flask_button = str(cfg["flask_button"])
        mon.flask_cooldown_sec = float(cfg["flask_cooldown_sec"])
        mon.confirm_frames = int(cfg["confirm_frames"])
        mon.mana_enabled = bool(cfg["mana_enabled"])
        mon.mana_threshold_pct = float(cfg["mana_threshold_pct"])
        mon.mana_button = str(cfg["mana_button"])
        mon.mana_cooldown_sec = float(cfg["mana_cooldown_sec"])
        mon.update_fps = float(cfg["update_fps"])
        app_cfg = self._profiles.get_app_settings()
        mon.capture_target = str(app_cfg.get("capture_monitor", "auto") or "auto")
        mon.game_window_keyword = str(
            app_cfg.get("game_window_keyword", "Path of Exile") or "Path of Exile"
        )
        mon._last_rect_resolve_at = 0.0

    def _refresh_toggle_btn(self) -> None:
        if self._monitor is None:
            self._toggle_btn.setText("▶ 啟動保命監控")
            self._toggle_btn.setEnabled(False)
            set_button_variant(self._toggle_btn, "success")
            return
        self._toggle_btn.setEnabled(True)
        if self._monitor.is_running:
            self._toggle_btn.setText("⏹ 停止保命監控")
            set_button_variant(self._toggle_btn, "danger")
        else:
            self._toggle_btn.setText("▶ 啟動保命監控")
            set_button_variant(self._toggle_btn, "success")

    def _on_snapshot(self, snap: SurvivalSnapshot) -> None:
        self._last_snapshot = snap
        self._p1_card.update_vitals(snap.p1, monitored=0 in snap.monitored_players)
        self._p2_card.update_vitals(snap.p2, monitored=1 in snap.monitored_players)
        self._count_lbl.setText(
            f"保命觸發：{snap.life_triggers} 次 · 補魔觸發：{snap.mana_triggers} 次"
        )
        self._event_lbl.setText(f"最近事件：{snap.last_event}")
        self._notify()

    def _notify(self) -> None:
        if self._on_status_changed is not None:
            self._on_status_changed()
