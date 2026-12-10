"""
ui/craft_page.py
PySide6 Qt6 半自動做裝助手（Beta · 通貨倉自動點通貨＋詞綴命中即停）。
"""

from __future__ import annotations

import threading
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from automation.craft_bot import (
    CRAFT_WORKFLOW_LABELS,
    ORB_LABELS,
    CraftBot,
    CraftBotConfig,
    CraftRunReport,
    CraftStepLog,
)
from core.hotkey_capture import KeyboardCaptureSession
from core.hotkey_manager import HotkeyManager
from core.hotkey_spec import format_hotkey_display, normalize_hotkey_spec
from core.hotkey_validator import find_hotkey_conflicts
from core.item_parser import ModCondition
from core.profile_manager import ProfileManager
from ui.qt_utils import (
    MainThreadDispatcher,
    make_card,
    make_label,
    set_button_variant,
)

_KIND_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "不限"),
    ("prefix", "前綴"),
    ("suffix", "後綴"),
)


class CraftPage(QWidget):
    """通貨倉半自動做裝控制與即時詞綴解析預覽頁。"""

    def __init__(
        self,
        *,
        profile_manager: ProfileManager,
        dispatcher: MainThreadDispatcher,
        on_hotkey_changed: Optional[Callable[[], None]] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._profiles = profile_manager
        self._dispatcher = dispatcher
        self._on_hotkey_changed = on_hotkey_changed

        self._hk_mgr = HotkeyManager()
        self._hk_session: Optional[KeyboardCaptureSession] = None
        self._hotkey_str: str = "f8"

        self._stop_evt = threading.Event()
        self._bot_thread: Optional[threading.Thread] = None
        self._loading: bool = False
        self._cond_rows: list[tuple[QWidget, QLineEdit, QDoubleSpinBox, QComboBox, QSpinBox]] = []

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setSingleShot(True)
        self._countdown_timer.timeout.connect(self._launch_bot_thread)

        self._build_ui()
        self.reload_ui_from_profile()

    @property
    def is_running(self) -> bool:
        return self._bot_thread is not None and self._bot_thread.is_alive()

    @property
    def hotkey_spec(self) -> str:
        return self._hotkey_str

    @property
    def hotkey_display(self) -> str:
        return format_hotkey_display(self._hotkey_str) if self._hotkey_str else "未設定"

    def stop_bot(self) -> None:
        if self._countdown_timer.isActive():
            self._countdown_timer.stop()
            self._set_running_ui(False)
            self._set_status("已取消做裝倒數。", "#94A0B8")
        if self.is_running:
            self._stop_evt.set()
            self._set_status("正在中止半自動做裝…", "#FBBF24")

    def shutdown_hotkeys(self) -> None:
        if self._hk_session is not None:
            self._hk_session.cancel()
            self._hk_session = None
        self._hk_mgr.unregister_all()

    def _register_hotkey(self) -> None:
        self._hk_mgr.unregister_all()
        if not self._hotkey_str:
            return
        self._hk_mgr.register(
            self._hotkey_str,
            lambda: self._dispatcher.post(self._on_hotkey_triggered),
        )

    def _on_hotkey_triggered(self) -> None:
        if self.is_running or self._countdown_timer.isActive():
            self.stop_bot()
            return
        self._clear_table()
        self._set_running_ui(True)
        self._set_status(f"⚡ 已由快捷鍵 [{self.hotkey_display}] 觸發做裝…", "#F3D18E")
        self._countdown_timer.start(150)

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

        hdr = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label("半自動做裝助手（Beta · 通貨倉）", "h1"))
        tcol.addWidget(
            make_label(
                "右鍵通貨 → 左鍵中央格 → Ctrl+Alt+C 解析前／後綴與階層 → 命中目標立刻停手並音效提示",
                "muted",
            )
        )
        hdr.addLayout(tcol)
        hdr.addStretch()

        self._run_btn = QPushButton("▶ 2 秒後開始做裝")
        set_button_variant(self._run_btn, "gold")
        self._run_btn.setMinimumWidth(156)
        self._run_btn.clicked.connect(self._start_with_countdown)
        hdr.addWidget(self._run_btn)

        self._stop_btn = QPushButton("⏹ 停止")
        set_button_variant(self._stop_btn, "danger")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self.stop_bot)
        hdr.addWidget(self._stop_btn)
        root.addLayout(hdr)

        top_grid = QGridLayout()
        top_grid.setSpacing(12)

        # 左卡：做裝模式、通貨與安全上限
        mode_card = make_card("true")
        ml = QVBoxLayout(mode_card)
        ml.setContentsMargins(16, 14, 16, 14)
        ml.setSpacing(10)
        ml.addWidget(make_label("⚙ 做裝流程、快捷鍵與防燒光上限", "h2"))

        hk_row = QHBoxLayout()
        hk_row.setSpacing(6)
        hk_row.addWidget(make_label("遊戲內啟動／停止：", "muted"))
        self._hk_btn = QPushButton("[F8]")
        self._hk_btn.setMinimumWidth(82)
        self._hk_btn.clicked.connect(self._start_hk_capture)
        hk_row.addWidget(self._hk_btn)

        hk_clr = QPushButton("✕")
        hk_clr.setFixedSize(28, 28)
        set_button_variant(hk_clr, "icon")
        hk_clr.clicked.connect(self._clear_hotkey)
        hk_row.addWidget(hk_clr)

        hk_rst = QPushButton("預設 F8")
        set_button_variant(hk_rst, "ghost")
        hk_rst.clicked.connect(self._reset_default_hotkey)
        hk_row.addWidget(hk_rst)
        hk_row.addStretch()
        ml.addLayout(hk_row)

        wf_row = QHBoxLayout()
        wf_row.setSpacing(8)
        wf_row.addWidget(make_label("做裝流程：", "muted"))
        self._wf_combo = QComboBox()
        for k, lbl in CRAFT_WORKFLOW_LABELS.items():
            self._wf_combo.addItem(lbl, k)
        self._wf_combo.currentIndexChanged.connect(self._on_workflow_changed)
        wf_row.addWidget(self._wf_combo, 1)
        ml.addLayout(wf_row)

        orb_row = QHBoxLayout()
        orb_row.setSpacing(8)
        orb_row.addWidget(make_label("主力通貨：", "muted"))
        self._orb_combo = QComboBox()
        for k, lbl in ORB_LABELS.items():
            self._orb_combo.addItem(lbl, k)
        self._orb_combo.currentIndexChanged.connect(lambda _: self._save_settings())
        orb_row.addWidget(self._orb_combo, 1)

        orb_row.addWidget(make_label("消耗上限：", "muted"))
        self._max_spin = QSpinBox()
        self._max_spin.setRange(1, 200)
        self._max_spin.setValue(10)
        self._max_spin.setSuffix(" 顆")
        self._max_spin.setMaximumWidth(92)
        self._max_spin.valueChanged.connect(lambda _: self._save_settings())
        orb_row.addWidget(self._max_spin)
        ml.addLayout(orb_row)

        self._dry_run_cb = QCheckBox(
            "安全試讀模式（Dry-Run：只讀取中央格詞綴並測試條件，絕不點通貨）"
        )
        self._dry_run_cb.setChecked(True)
        self._dry_run_cb.toggled.connect(lambda _: self._save_settings())
        ml.addWidget(self._dry_run_cb)

        self._chaos_full_cb = QCheckBox("白→藍→黃滿 6 詞未命中時，自動轉點混沌石續洗")
        self._chaos_full_cb.setChecked(False)
        self._chaos_full_cb.toggled.connect(lambda _: self._save_settings())
        ml.addWidget(self._chaos_full_cb)
        ml.addStretch()
        top_grid.addWidget(mode_card, 0, 0)

        # 右卡：目標停手詞綴條件編輯器
        cond_card = make_card("true")
        cl = QVBoxLayout(cond_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(8)

        chdr = QHBoxLayout()
        chdr.addWidget(make_label("🎯 目標停手詞綴條件（命中即停）", "h2"))
        chdr.addStretch()
        add_cond = QPushButton("+ 新增條件")
        set_button_variant(add_cond, "gold")
        add_cond.clicked.connect(lambda: self._add_condition_row("", 0.0, "", 0, save=True))
        chdr.addWidget(add_cond)
        cl.addLayout(chdr)

        logic_row = QHBoxLayout()
        logic_row.setSpacing(8)
        logic_row.addWidget(make_label("判定方式：", "muted"))
        self._logic_combo = QComboBox()
        self._logic_combo.addItem("全部命中 (AND)", "all")
        self._logic_combo.addItem("任選至少 K 條命中 (OR / K-of-N)", "any")
        self._logic_combo.currentIndexChanged.connect(self._on_logic_changed)
        logic_row.addWidget(self._logic_combo, 1)
        logic_row.addWidget(make_label("K =", "muted"))
        self._min_k_spin = QSpinBox()
        self._min_k_spin.setRange(1, 6)
        self._min_k_spin.setValue(1)
        self._min_k_spin.setMaximumWidth(68)
        self._min_k_spin.setEnabled(False)
        self._min_k_spin.valueChanged.connect(lambda _: self._save_settings())
        logic_row.addWidget(self._min_k_spin)
        cl.addLayout(logic_row)

        self._cond_container = QVBoxLayout()
        self._cond_container.setSpacing(6)
        cl.addLayout(self._cond_container)

        forbid_row = QHBoxLayout()
        forbid_row.setSpacing(6)
        forbid_row.addWidget(make_label("排除詞綴：", "muted"))
        self._forbid_edit = QLineEdit()
        self._forbid_edit.setPlaceholderText("逗號分隔，若出現這些詞綴則不算達標")
        self._forbid_edit.editingFinished.connect(self._save_settings)
        forbid_row.addWidget(self._forbid_edit, 1)
        cl.addLayout(forbid_row)
        cl.addStretch()
        top_grid.addWidget(cond_card, 0, 1)
        top_grid.setColumnStretch(0, 5)
        top_grid.setColumnStretch(1, 6)
        root.addLayout(top_grid)

        # 下方：做裝步驟與詞綴日誌表
        log_card = make_card("true")
        ll = QVBoxLayout(log_card)
        ll.setContentsMargins(16, 14, 16, 14)
        ll.setSpacing(8)

        lhdr = QHBoxLayout()
        lhdr.addWidget(make_label("📋 裝備詞綴解析與消耗紀錄", "h2"))
        lhdr.addStretch()
        clr = QPushButton("清除紀錄")
        set_button_variant(clr, "ghost")
        clr.clicked.connect(self._clear_table)
        lhdr.addWidget(clr)
        ll.addLayout(lhdr)

        self._status_lbl = make_label(
            "待命：將裝備放入「通貨倉中央格」後，按 F8 或點擊「▶ 2 秒後開始做裝」（預設安全試讀不耗通貨）。",
            "muted",
        )
        self._status_lbl.setWordWrap(True)
        ll.addWidget(self._status_lbl)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(
            ["步驟", "使用通貨", "裝備狀態", "當前詞綴摘要", "判定結果"]
        )
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        self._table.setMinimumHeight(220)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        ll.addWidget(self._table)
        root.addWidget(log_card, 1)

    def _add_condition_row(
        self,
        pattern: str = "",
        min_val: float = 0.0,
        kind: str = "",
        min_tier: int = 0,
        *,
        save: bool = False,
    ) -> None:
        if len(self._cond_rows) >= 6:
            return
        w = QWidget()
        rl = QHBoxLayout(w)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)

        pat_e = QLineEdit(pattern)
        pat_e.setPlaceholderText("詞綴關鍵字（例：%精魂、技能寶石等級）")
        pat_e.editingFinished.connect(self._save_settings)
        rl.addWidget(pat_e, 1)

        val_sp = QDoubleSpinBox()
        val_sp.setRange(0.0, 9999.0)
        val_sp.setDecimals(1)
        val_sp.setSpecialValueText("值不限")
        val_sp.setPrefix("≥")
        val_sp.setValue(float(min_val))
        val_sp.setMaximumWidth(88)
        val_sp.valueChanged.connect(lambda _: self._save_settings())
        rl.addWidget(val_sp)

        kind_cb = QComboBox()
        for k, lbl in _KIND_CHOICES:
            kind_cb.addItem(lbl, k)
        for i in range(kind_cb.count()):
            if kind_cb.itemData(i) == kind:
                kind_cb.setCurrentIndex(i)
                break
        kind_cb.setMaximumWidth(78)
        kind_cb.currentIndexChanged.connect(lambda _: self._save_settings())
        rl.addWidget(kind_cb)

        tier_sp = QSpinBox()
        tier_sp.setRange(0, 12)
        tier_sp.setSpecialValueText("T不限")
        tier_sp.setPrefix("T≥")
        tier_sp.setValue(int(min_tier))
        tier_sp.setMaximumWidth(78)
        tier_sp.valueChanged.connect(lambda _: self._save_settings())
        rl.addWidget(tier_sp)

        rm = QPushButton("✕")
        rm.setFixedSize(28, 28)
        set_button_variant(rm, "icon")
        entry = (w, pat_e, val_sp, kind_cb, tier_sp)
        rm.clicked.connect(lambda _c=False, e=entry: self._remove_condition_row(e))
        rl.addWidget(rm)

        self._cond_rows.append(entry)
        self._cond_container.addWidget(w)
        if save:
            self._save_settings()

    def _remove_condition_row(self, entry) -> None:
        if entry in self._cond_rows:
            self._cond_rows.remove(entry)
            w = entry[0]
            w.hide()
            w.setParent(None)
            w.deleteLater()
            self._save_settings()

    def _clear_condition_rows(self) -> None:
        for entry in list(self._cond_rows):
            w = entry[0]
            w.hide()
            w.setParent(None)
            w.deleteLater()
        self._cond_rows.clear()

    # ── 設定讀寫與快捷鍵 ──────────────────────────────────────────────

    def reload_ui_from_profile(self) -> None:
        self._loading = True
        try:
            cfg = self._profiles.get_craft_settings()
            self._hotkey_str = normalize_hotkey_spec(str(cfg.get("craft_hotkey", "f8"))) or ""
            self._refresh_hk_ui()
            self._register_hotkey()

            wf = str(cfg.get("workflow", "chaos_spam"))
            for i in range(self._wf_combo.count()):
                if self._wf_combo.itemData(i) == wf:
                    self._wf_combo.setCurrentIndex(i)
                    break

            orb = str(cfg.get("primary_orb", "chaos_1"))
            for i in range(self._orb_combo.count()):
                if self._orb_combo.itemData(i) == orb:
                    self._orb_combo.setCurrentIndex(i)
                    break

            self._max_spin.setValue(int(cfg.get("max_attempts", 10)))
            self._dry_run_cb.setChecked(bool(cfg.get("dry_run", True)))
            self._chaos_full_cb.setChecked(bool(cfg.get("chaos_when_full", False)))
            self._logic_combo.setCurrentIndex(0 if cfg.get("match_all", True) else 1)
            self._min_k_spin.setValue(int(cfg.get("min_match_count", 1)))
            self._min_k_spin.setEnabled(not bool(cfg.get("match_all", True)))
            self._forbid_edit.setText(str(cfg.get("forbid_text", "")))

            self._clear_condition_rows()
            conds = cfg.get("conditions") or []
            if not conds:
                self._add_condition_row("%精魂", 35.0, "prefix", 0)
            else:
                for c in conds:
                    self._add_condition_row(
                        str(c.get("pattern", "")),
                        float(c.get("min_value") or 0.0),
                        str(c.get("kind") or ""),
                        int(c.get("min_tier") or 0),
                    )
            self._on_workflow_changed()
        finally:
            self._loading = False

    def _save_settings(self) -> None:
        if self._loading:
            return
        conds = []
        for _, pat_e, val_sp, kind_cb, tier_sp in self._cond_rows:
            conds.append(
                {
                    "pattern": pat_e.text().strip(),
                    "min_value": float(val_sp.value()) if val_sp.value() > 0 else None,
                    "kind": str(kind_cb.currentData() or "") or None,
                    "min_tier": int(tier_sp.value()) if tier_sp.value() > 0 else None,
                }
            )
        self._profiles.set_craft_settings(
            {
                "craft_hotkey": self._hotkey_str,
                "workflow": str(self._wf_combo.currentData() or "chaos_spam"),
                "primary_orb": str(self._orb_combo.currentData() or "chaos_1"),
                "max_attempts": int(self._max_spin.value()),
                "dry_run": self._dry_run_cb.isChecked(),
                "chaos_when_full": self._chaos_full_cb.isChecked(),
                "match_all": self._logic_combo.currentData() == "all",
                "min_match_count": int(self._min_k_spin.value()),
                "conditions": conds,
                "forbid_text": self._forbid_edit.text().strip(),
            },
            persist=True,
        )

    def _on_workflow_changed(self) -> None:
        wf = str(self._wf_combo.currentData() or "chaos_spam")
        self._chaos_full_cb.setEnabled(wf == "magic_to_rare")
        self._save_settings()

    def _on_logic_changed(self) -> None:
        self._min_k_spin.setEnabled(self._logic_combo.currentData() == "any")
        self._save_settings()

    def _refresh_hk_ui(self) -> None:
        txt = f"[{format_hotkey_display(self._hotkey_str)}]" if self._hotkey_str else "點擊設定"
        self._hk_btn.setText(txt)
        set_button_variant(self._hk_btn, "")

    def _start_hk_capture(self) -> None:
        if self._hk_session is not None and self._hk_session.active:
            return
        set_button_variant(self._hk_btn, "capture")
        self._hk_btn.setText("請按任意鍵…")
        self._hk_session = KeyboardCaptureSession(
            on_key=self._finalize_hotkey,
            schedule=self._dispatcher.post,
        )
        self._hk_session.start()

    def _clear_hotkey(self) -> None:
        self._hotkey_str = ""
        self._refresh_hk_ui()
        self._register_hotkey()
        self._save_settings()
        if self._on_hotkey_changed is not None:
            self._on_hotkey_changed()

    def _reset_default_hotkey(self) -> None:
        self._finalize_hotkey(str(ProfileManager._CRAFT_DEFAULTS["craft_hotkey"]))

    def _finalize_hotkey(self, spec: str) -> None:
        norm = normalize_hotkey_spec(spec.strip())
        if not norm:
            self._refresh_hk_ui()
            return
        self._hotkey_str = norm
        self._refresh_hk_ui()
        self._register_hotkey()
        self._save_settings()
        if self._on_hotkey_changed is not None:
            self._on_hotkey_changed()
        cross = [
            (a, b, sp) for a, b, sp in find_hotkey_conflicts(self._profiles) if "craft" in (a, b)
        ]
        if cross:
            others = ", ".join(b if a == "craft" else a for a, b, _ in cross)
            QMessageBox.warning(
                self,
                "熱鍵衝突提醒",
                f"做裝快捷鍵 [{format_hotkey_display(norm)}] 與以下功能重複：{others}",
            )

    # ── 執行控制 ──────────────────────────────────────────────────────

    def _start_with_countdown(self) -> None:
        if self.is_running or self._countdown_timer.isActive():
            return
        self._clear_table()
        self._set_running_ui(True)
        self._set_status("⏱ 2 秒後開始讀取通貨倉中央格！請立即切回 POE2 且手離開滑鼠…", "#F3D18E")
        self._countdown_timer.start(2000)

    def _launch_bot_thread(self) -> None:
        self._stop_evt.clear()
        app_cfg = self._profiles.get_app_settings()
        conds: list[ModCondition] = []
        for _, pat_e, val_sp, kind_cb, tier_sp in self._cond_rows:
            p = pat_e.text().strip()
            if not p:
                continue
            conds.append(
                ModCondition(
                    pattern=p,
                    min_value=float(val_sp.value()) if val_sp.value() > 0 else None,
                    kind=str(kind_cb.currentData() or "") or None,
                    min_tier=int(tier_sp.value()) if tier_sp.value() > 0 else None,
                )
            )
        forbids = tuple(
            ModCondition(pattern=t.strip())
            for t in self._forbid_edit.text().replace("，", ",").split(",")
            if t.strip()
        )
        cfg = CraftBotConfig(
            workflow=str(self._wf_combo.currentData() or "chaos_spam"),
            primary_orb=str(self._orb_combo.currentData() or "chaos_1"),
            max_attempts=int(self._max_spin.value()),
            dry_run=self._dry_run_cb.isChecked(),
            chaos_when_full=self._chaos_full_cb.isChecked(),
            conditions=tuple(conds),
            match_all=(self._logic_combo.currentData() == "all"),
            min_match_count=int(self._min_k_spin.value()),
            forbid_mods=forbids,
            capture_target=str(app_cfg.get("capture_monitor", "auto") or "auto"),
            game_window_keyword=str(
                app_cfg.get("game_window_keyword", "Path of Exile") or "Path of Exile"
            ),
        )
        bot = CraftBot(
            config=cfg,
            stop_event=self._stop_evt,
            on_status=lambda m: self._dispatcher.post(lambda msg=m: self._set_status(msg, "#CBD5E1")),
            on_step=lambda lg: self._dispatcher.post(lambda s=lg: self._append_step(s)),
        )

        def _worker() -> None:
            rep = bot.run()
            self._dispatcher.post(lambda r=rep: self._on_finished(r))

        self._bot_thread = threading.Thread(target=_worker, daemon=True, name="CraftBot")
        self._bot_thread.start()

    def _on_finished(self, report: CraftRunReport) -> None:
        self._set_running_ui(False)
        if report.aborted_reason:
            self._set_status(f"⚠ 已中止：{report.aborted_reason}", "#FBBF24")
        elif report.hit_target:
            self._set_status(f"🎉 {report.stop_reason}", "#4ADE80")
        else:
            self._set_status(f"ℹ {report.stop_reason}", "#94A0B8")

    def _set_running_ui(self, running: bool) -> None:
        self._run_btn.setEnabled(not running)
        self._stop_btn.setEnabled(running)

    def _set_status(self, text: str, color: str) -> None:
        self._status_lbl.setText(text)
        self._status_lbl.setStyleSheet(f"color: {color}; font-size: 12px;")

    def _clear_table(self) -> None:
        self._table.setRowCount(0)

    def _append_step(self, lg: CraftStepLog) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)
        mods_preview = " ｜ ".join(m.text for m in lg.item.mods[:4])
        if len(lg.item.mods) > 4:
            mods_preview += f" …(+{len(lg.item.mods) - 4})"
        state_txt = f"{lg.item.rarity_raw or lg.item.rarity} ({lg.item.prefix_count}前/{lg.item.suffix_count}後)"
        vals = [
            f"#{lg.step}",
            lg.orb_used,
            state_txt,
            mods_preview or "(無詞綴)",
            lg.note,
        ]
        fg = QColor("#4ADE80") if lg.matched else QColor("#CBD5E1")
        for ci, txt in enumerate(vals):
            it = QTableWidgetItem(txt)
            if ci in (0, 1, 2, 4):
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if ci in (0, 4):
                it.setForeground(fg)
            self._table.setItem(row, ci, it)
        self._table.scrollToBottom()
