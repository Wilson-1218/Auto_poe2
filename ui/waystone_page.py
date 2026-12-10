"""
ui/waystone_page.py
PySide6 Qt6 換界石自動製作與分類（Beta · 整頁掃描／危險詞篩選／批次加工／搬運）。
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

from automation.waystone_bot import (
    DEFAULT_DANGER_MODS,
    WAYSTONE_CATEGORY_LABELS,
    WAYSTONE_GRID_SPECS,
    WAYSTONE_MODE_LABELS,
    WaystoneBot,
    WaystoneBotConfig,
    WaystoneRecord,
    WaystoneRunReport,
)
from core.hotkey_capture import KeyboardCaptureSession
from core.hotkey_manager import HotkeyManager
from core.hotkey_spec import format_hotkey_display, normalize_hotkey_spec
from core.hotkey_validator import find_hotkey_conflicts
from core.profile_manager import ProfileManager
from ui.qt_utils import (
    MainThreadDispatcher,
    make_card,
    make_label,
    set_button_variant,
)

_CAT_COLORS: dict[str, str] = {
    "farm_juice": "#4ADE80",
    "ready_vaal": "#C084FC",
    "safe_normal": "#38BDF8",
    "needs_craft": "#FBBF24",
    "danger": "#F87171",
    "low_tier": "#64748B",
}


class WaystonePage(QWidget):
    """換界石自動製作、危險詞過濾與搬運分類頁。"""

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
        self._hotkey_str: str = ""

        self._stop_evt = threading.Event()
        self._bot_thread: Optional[threading.Thread] = None
        self._loading: bool = False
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
            self._set_status("已取消換界石掃描倒數。", "#94A0B8")
        if self.is_running:
            self._stop_evt.set()
            self._set_status("正在中止換界石作業…", "#FBBF24")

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
        self._set_status(f"⚡ 已由快捷鍵 [{self.hotkey_display}] 觸發換界石作業…", "#F3D18E")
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
        tcol.addWidget(make_label("換界石製作與自動分類（Beta · 鍵鼠）", "h1"))
        tcol.addWidget(
            make_label(
                "整頁掃描背包／倉庫換界石 · 過濾危險詞 · 自動 Ctrl+左鍵搬運分類 · 批次上點金／富豪／崇高／瓦爾",
                "muted",
            )
        )
        hdr.addLayout(tcol)
        hdr.addStretch()

        self._run_btn = QPushButton("▶ 2 秒後開始執行")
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

        # 左卡：作業模式、來源網格與快捷鍵
        left_card = make_card("true")
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(16, 14, 16, 14)
        ll.setSpacing(10)
        ll.addWidget(make_label("🗺 作業模式與來源網格", "h2"))

        hk_row = QHBoxLayout()
        hk_row.setSpacing(6)
        hk_row.addWidget(make_label("快捷鍵（選配）：", "muted"))
        self._hk_btn = QPushButton("點擊設定")
        self._hk_btn.setMinimumWidth(92)
        self._hk_btn.clicked.connect(self._start_hk_capture)
        hk_row.addWidget(self._hk_btn)

        hk_clr = QPushButton("✕")
        hk_clr.setFixedSize(28, 28)
        set_button_variant(hk_clr, "icon")
        hk_clr.clicked.connect(self._clear_hotkey)
        hk_row.addWidget(hk_clr)
        hk_row.addStretch()
        ll.addLayout(hk_row)

        m_row = QHBoxLayout()
        m_row.setSpacing(8)
        m_row.addWidget(make_label("作業模式：", "muted"))
        self._mode_combo = QComboBox()
        for k, lbl in WAYSTONE_MODE_LABELS.items():
            self._mode_combo.addItem(lbl, k)
        self._mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        m_row.addWidget(self._mode_combo, 1)
        ll.addLayout(m_row)

        g_row = QHBoxLayout()
        g_row.setSpacing(8)
        g_row.addWidget(make_label("來源網格：", "muted"))
        self._grid_combo = QComboBox()
        for k, (lbl, _) in WAYSTONE_GRID_SPECS.items():
            self._grid_combo.addItem(lbl, k)
        self._grid_combo.currentIndexChanged.connect(lambda _: self._save_settings())
        g_row.addWidget(self._grid_combo, 1)
        ll.addLayout(g_row)

        ex_row = QHBoxLayout()
        ex_row.setSpacing(8)
        ex_row.addWidget(make_label("搬運目標分類：", "muted"))
        self._extract_combo = QComboBox()
        for k, lbl in WAYSTONE_CATEGORY_LABELS.items():
            self._extract_combo.addItem(lbl, k)
        self._extract_combo.currentIndexChanged.connect(lambda _: self._save_settings())
        ex_row.addWidget(self._extract_combo, 1)
        ll.addLayout(ex_row)

        craft_row = QHBoxLayout()
        craft_row.setSpacing(10)
        self._exalt_cb = QCheckBox("安全黃圖補崇高至 6 詞")
        self._exalt_cb.toggled.connect(lambda _: self._save_settings())
        craft_row.addWidget(self._exalt_cb)
        self._vaal_cb = QCheckBox("安全圖自動點瓦爾")
        self._vaal_cb.toggled.connect(lambda _: self._save_settings())
        craft_row.addWidget(self._vaal_cb)
        craft_row.addStretch()
        craft_row.addWidget(make_label("通貨上限：", "muted"))
        self._max_orb_spin = QSpinBox()
        self._max_orb_spin.setRange(1, 200)
        self._max_orb_spin.setValue(30)
        self._max_orb_spin.setSuffix(" 顆")
        self._max_orb_spin.setMaximumWidth(86)
        self._max_orb_spin.valueChanged.connect(lambda _: self._save_settings())
        craft_row.addWidget(self._max_orb_spin)
        ll.addLayout(craft_row)
        ll.addStretch()
        top_grid.addWidget(left_card, 0, 0)

        # 右卡：篩選門檻與危險詞黑名單
        right_card = make_card("true")
        rl = QVBoxLayout(right_card)
        rl.setContentsMargins(16, 14, 16, 14)
        rl.setSpacing(10)
        rl.addWidget(make_label("☣ 品質門檻與危險詞過濾", "h2"))

        stat_grid = QGridLayout()
        stat_grid.setSpacing(8)

        stat_grid.addWidget(make_label("最低階級 (Tier)：", "muted"), 0, 0)
        self._tier_spin = QSpinBox()
        self._tier_spin.setRange(1, 16)
        self._tier_spin.setValue(15)
        self._tier_spin.setPrefix("T")
        self._tier_spin.setMaximumWidth(84)
        self._tier_spin.valueChanged.connect(lambda _: self._save_settings())
        stat_grid.addWidget(self._tier_spin, 0, 1)

        stat_grid.addWidget(make_label("高量怪群門檻：", "muted"), 0, 2)
        self._pack_spin = QSpinBox()
        self._pack_spin.setRange(0, 200)
        self._pack_spin.setValue(20)
        self._pack_spin.setSuffix("%")
        self._pack_spin.setMaximumWidth(88)
        self._pack_spin.valueChanged.connect(lambda _: self._save_settings())
        stat_grid.addWidget(self._pack_spin, 0, 3)

        stat_grid.addWidget(make_label("高量稀有度門檻：", "muted"), 1, 0)
        self._rarity_spin = QSpinBox()
        self._rarity_spin.setRange(0, 300)
        self._rarity_spin.setValue(0)
        self._rarity_spin.setSuffix("%")
        self._rarity_spin.setMaximumWidth(88)
        self._rarity_spin.valueChanged.connect(lambda _: self._save_settings())
        stat_grid.addWidget(self._rarity_spin, 1, 1)

        stat_grid.addWidget(make_label("高量掉落率門檻：", "muted"), 1, 2)
        self._drop_spin = QSpinBox()
        self._drop_spin.setRange(0, 500)
        self._drop_spin.setValue(80)
        self._drop_spin.setSuffix("%")
        self._drop_spin.setMaximumWidth(88)
        self._drop_spin.valueChanged.connect(lambda _: self._save_settings())
        stat_grid.addWidget(self._drop_spin, 1, 3)
        rl.addLayout(stat_grid)

        rl.addWidget(make_label("危險詞黑名單（逗號分隔，命中任一即歸類為「☣ 危險詞／回收」）：", "muted"))
        self._danger_edit = QLineEdit(", ".join(DEFAULT_DANGER_MODS))
        self._danger_edit.editingFinished.connect(self._save_settings)
        rl.addWidget(self._danger_edit)

        self._summary_lbl = make_label("統計：尚未掃描", "mono")
        self._summary_lbl.setWordWrap(True)
        rl.addWidget(self._summary_lbl)
        rl.addStretch()
        top_grid.addWidget(right_card, 0, 1)
        top_grid.setColumnStretch(0, 6)
        top_grid.setColumnStretch(1, 5)
        root.addLayout(top_grid)

        # 下方結果表
        tbl_card = make_card("true")
        tl = QVBoxLayout(tbl_card)
        tl.setContentsMargins(16, 14, 16, 14)
        tl.setSpacing(8)

        thdr = QHBoxLayout()
        thdr.addWidget(make_label("📋 換界石分類結果清單", "h2"))
        thdr.addStretch()
        clr = QPushButton("清除紀錄")
        set_button_variant(clr, "ghost")
        clr.clicked.connect(self._clear_table)
        thdr.addWidget(clr)
        tl.addLayout(thdr)

        self._status_lbl = make_label(
            "待命：建議先以「安全掃描分類預覽」檢查規則分類結果，確認無誤後再切至「搬運」或「批次加工」。",
            "muted",
        )
        self._status_lbl.setWordWrap(True)
        tl.addWidget(self._status_lbl)

        self._table = QTableWidget(0, 6)
        self._table.setHorizontalHeaderLabels(
            ["格", "階級", "稀有度", "數值（怪群／稀有／掉落）", "分類", "判定說明／動作"]
        )
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        self._table.setMinimumHeight(230)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        tl.addWidget(self._table)
        root.addWidget(tbl_card, 1)

    # ── 設定讀寫 ──────────────────────────────────────────────────────

    def reload_ui_from_profile(self) -> None:
        self._loading = True
        try:
            cfg = self._profiles.get_waystone_settings()
            self._hotkey_str = normalize_hotkey_spec(str(cfg.get("waystone_hotkey", ""))) or ""
            self._refresh_hk_ui()
            self._register_hotkey()

            self._set_combo_data(self._mode_combo, str(cfg.get("mode", "scan_only")))
            self._set_combo_data(self._grid_combo, str(cfg.get("source_grid", "inventory_12x5")))
            self._set_combo_data(self._extract_combo, str(cfg.get("extract_category", "danger")))
            self._tier_spin.setValue(int(cfg.get("min_tier", 15)))
            self._pack_spin.setValue(int(cfg.get("min_pack_size_pct", 20)))
            self._rarity_spin.setValue(int(cfg.get("min_rarity_pct", 0)))
            self._drop_spin.setValue(int(cfg.get("min_drop_pct", 80)))
            self._danger_edit.setText(
                str(cfg.get("danger_mods_text", ", ".join(DEFAULT_DANGER_MODS)))
            )
            self._exalt_cb.setChecked(bool(cfg.get("craft_exalt_to_6", False)))
            self._vaal_cb.setChecked(bool(cfg.get("craft_vaal_safe", False)))
            self._max_orb_spin.setValue(int(cfg.get("max_orbs", 30)))
            self._on_mode_changed()
        finally:
            self._loading = False

    @staticmethod
    def _set_combo_data(combo: QComboBox, value: str) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == value:
                combo.setCurrentIndex(i)
                return

    def _on_mode_changed(self) -> None:
        mode = str(self._mode_combo.currentData() or "scan_only")
        self._grid_combo.setEnabled(mode != "batch_craft")
        self._extract_combo.setEnabled(mode == "extract")
        is_craft = mode == "batch_craft"
        self._exalt_cb.setEnabled(is_craft)
        self._vaal_cb.setEnabled(is_craft)
        self._max_orb_spin.setEnabled(is_craft)
        self._save_settings()

    def _save_settings(self) -> None:
        if self._loading:
            return
        self._profiles.set_waystone_settings(
            {
                "waystone_hotkey": self._hotkey_str,
                "mode": str(self._mode_combo.currentData() or "scan_only"),
                "source_grid": str(self._grid_combo.currentData() or "inventory_12x5"),
                "extract_category": str(self._extract_combo.currentData() or "danger"),
                "min_tier": int(self._tier_spin.value()),
                "min_pack_size_pct": int(self._pack_spin.value()),
                "min_rarity_pct": int(self._rarity_spin.value()),
                "min_drop_pct": int(self._drop_spin.value()),
                "danger_mods_text": self._danger_edit.text().strip(),
                "craft_exalt_to_6": self._exalt_cb.isChecked(),
                "craft_vaal_safe": self._vaal_cb.isChecked(),
                "max_orbs": int(self._max_orb_spin.value()),
            },
            persist=True,
        )

    # ── 快捷鍵 ────────────────────────────────────────────────────────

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
            (a, b, sp) for a, b, sp in find_hotkey_conflicts(self._profiles) if "waystone" in (a, b)
        ]
        if cross:
            others = ", ".join(b if a == "waystone" else a for a, b, _ in cross)
            QMessageBox.warning(
                self,
                "熱鍵衝突提醒",
                f"換界石快捷鍵 [{format_hotkey_display(norm)}] 與以下功能重複：{others}",
            )

    # ── 執行控制 ──────────────────────────────────────────────────────

    def _start_with_countdown(self) -> None:
        if self.is_running or self._countdown_timer.isActive():
            return
        self._clear_table()
        self._set_running_ui(True)
        self._set_status("⏱ 2 秒後開始掃描換界石！請立即切回 POE2 且手離開滑鼠…", "#F3D18E")
        self._countdown_timer.start(2000)

    def _launch_bot_thread(self) -> None:
        self._stop_evt.clear()
        app_cfg = self._profiles.get_app_settings()
        dangers = tuple(
            t.strip()
            for t in self._danger_edit.text().replace("，", ",").split(",")
            if t.strip()
        )
        cfg = WaystoneBotConfig(
            source_grid=str(self._grid_combo.currentData() or "inventory_12x5"),
            mode=str(self._mode_combo.currentData() or "scan_only"),
            extract_categories=(str(self._extract_combo.currentData() or "danger"),),
            min_tier=int(self._tier_spin.value()),
            min_pack_size_pct=float(self._pack_spin.value()),
            min_rarity_pct=float(self._rarity_spin.value()),
            min_drop_pct=float(self._drop_spin.value()),
            danger_mods=dangers,
            craft_exalt_to_6=self._exalt_cb.isChecked(),
            craft_vaal_safe=self._vaal_cb.isChecked(),
            max_orbs=int(self._max_orb_spin.value()),
            capture_target=str(app_cfg.get("capture_monitor", "auto") or "auto"),
            game_window_keyword=str(
                app_cfg.get("game_window_keyword", "Path of Exile") or "Path of Exile"
            ),
        )
        bot = WaystoneBot(
            config=cfg,
            stop_event=self._stop_evt,
            on_status=lambda m: self._dispatcher.post(lambda msg=m: self._set_status(msg, "#CBD5E1")),
            on_record=lambda r: self._dispatcher.post(lambda rec=r: self._append_record(rec)),
        )

        def _worker() -> None:
            rep = bot.run()
            self._dispatcher.post(lambda r=rep: self._on_finished(r))

        self._bot_thread = threading.Thread(target=_worker, daemon=True, name="WaystoneBot")
        self._bot_thread.start()

    def _on_finished(self, report: WaystoneRunReport) -> None:
        self._set_running_ui(False)
        parts = [
            f"{WAYSTONE_CATEGORY_LABELS.get(k, k)} {v}"
            for k, v in report.category_counts.items()
            if v > 0
        ]
        self._summary_lbl.setText("統計：" + (" · ".join(parts) if parts else "無換界石"))
        if report.aborted_reason:
            self._set_status(f"⚠ 已中止：{report.aborted_reason}", "#FBBF24")
        else:
            self._set_status(
                f"✓ 完成：掃描 {report.scanned_count} 顆 · 搬運 {report.extracted_count} 顆 · "
                f"消耗通貨 {report.orbs_used} 顆。",
                "#4ADE80",
            )

    def _set_running_ui(self, running: bool) -> None:
        self._run_btn.setEnabled(not running)
        self._stop_btn.setEnabled(running)

    def _set_status(self, text: str, color: str) -> None:
        self._status_lbl.setText(text)
        self._status_lbl.setStyleSheet(f"color: {color}; font-size: 12px;")

    def _clear_table(self) -> None:
        self._table.setRowCount(0)

    def _append_record(self, rec: WaystoneRecord) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)
        it = rec.item
        tier_txt = f"T{it.waystone_tier}" if it.waystone_tier else "—"
        rar_txt = f"{it.rarity_raw or it.rarity}{' (腐)' if it.corrupted else ''}"
        stats_txt = f"+{it.pack_size_pct:.0f}% / +{it.item_rarity_pct:.0f}% / +{it.waystone_drop_pct:.0f}%"
        cat_txt = WAYSTONE_CATEGORY_LABELS.get(rec.category, rec.category)
        act_prefix = (
            "[已搬運] "
            if rec.action_taken == "extracted"
            else ("[已加工] " if rec.action_taken == "crafted" else "")
        )
        vals = [f"({rec.col},{rec.row})", tier_txt, rar_txt, stats_txt, cat_txt, act_prefix + rec.reason]
        fg = QColor(_CAT_COLORS.get(rec.category, "#CBD5E1"))
        for ci, txt in enumerate(vals):
            cell = QTableWidgetItem(txt)
            if ci in (0, 1, 2, 3, 4):
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if ci in (1, 4):
                cell.setForeground(fg)
            self._table.setItem(row, ci, cell)
        self._table.scrollToBottom()
