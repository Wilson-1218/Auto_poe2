"""
ui/ritual_page.py
PySide6 Qt6 祭祀快速選貨（Beta · 鍵鼠自動化）分頁。

特色：
  - 內建 poe2scout 即時市價同步（預兆＋通貨＋全分類傳奇）＋ 繁體中文自動翻譯字典
  - 即時查價測試欄（輸入中文或英文名立即顯示 Divine / Exalted 市價）
  - 預設開啟安全試跑模式（Dry-Run）：僅掃描與估價列表，零風險驗證後再關閉試跑進入實戰
  - 獨立於虛擬手把模擬：鍵鼠模式免啟動 ViGEm 模擬即可直接測試，並支援全域 F12 與晃動滑鼠急停
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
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

from automation.ritual_bot import (
    RitualBot,
    RitualBotConfig,
    RitualEvaluatedItem,
    RitualRunReport,
)
from core.hotkey_capture import KeyboardCaptureSession
from core.hotkey_manager import HotkeyManager
from core.hotkey_spec import format_hotkey_display, normalize_hotkey_spec
from core.hotkey_validator import find_hotkey_conflicts
from core.item_parser import ItemRule, load_rules_from_json
from core.paths import app_base_dir
from core.poe2_price_db import Poe2PriceDatabase
from core.profile_manager import ProfileManager
from ui.qt_utils import (
    MainThreadDispatcher,
    make_card,
    make_label,
    set_button_variant,
)
from ui.ritual_list_dialog import RitualListPickerDialog

_EXEC_BADGE: dict[str, tuple[str, str]] = {
    "bought": ("💎 已直買", "#4ADE80"),
    "bought_cant_defer": ("💎 不可再延→直買", "#2DD4BF"),
    "deferred": ("⏳ 已延後", "#FBBF24"),
    "deferred_fallback": ("⏳ 改延後", "#38BDF8"),
    "failed_defer": ("⚠ 貢禮不足", "#F87171"),
    "dry_run": ("👁 試跑預覽", "#E2E8F0"),
    "skipped": ("— 略過", "#64748B"),
}

_DECISION_BADGE: dict[str, tuple[str, str]] = {
    "buy": ("💎 建議直買", "#4ADE80"),
    "defer": ("⏳ 建議延後", "#FBBF24"),
    "skip": ("— 略過", "#64748B"),
}


class RitualPage(QWidget):
    """祭祀（恩賜之物）快速選貨控制與即時估價預覽頁。"""

    def __init__(
        self,
        *,
        profile_manager: ProfileManager,
        dispatcher: MainThreadDispatcher,
        get_manager: Optional[Callable[[], object | None]] = None,
        get_active_player: Optional[Callable[[], int]] = None,
        on_hotkey_changed: Optional[Callable[[], None]] = None,
        on_exclusive_automation_changed: Optional[Callable[[bool], None]] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._profiles = profile_manager
        self._dispatcher = dispatcher
        self._get_manager = get_manager or (lambda: None)
        self._get_active_player = get_active_player or (lambda: 0)
        self._on_hotkey_changed = on_hotkey_changed
        self._on_exclusive_changed = on_exclusive_automation_changed
        self._exclusive_held: bool = False
        self._price_db = Poe2PriceDatabase()
        self._price_db.load_cache()

        self._hk_mgr = HotkeyManager()
        self._hk_session: Optional[KeyboardCaptureSession] = None
        self._hotkey_str: str = "f7"

        self._stop_evt = threading.Event()
        self._bot_thread: Optional[threading.Thread] = None
        self._syncing: bool = False
        self._loading: bool = False
        self._whitelist_items: list[str] = []
        self._blacklist_items: list[str] = []
        self._last_records: list[RitualEvaluatedItem] = []
        self._last_report: Optional[RitualRunReport] = None
        self._run_trace: list[str] = []
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setSingleShot(True)
        self._countdown_timer.timeout.connect(self._launch_bot_thread)

        self._build_ui()
        self.reload_ui_from_profile()
        self._refresh_price_summary()
        self._maybe_schedule_auto_refresh()

    @property
    def is_running(self) -> bool:
        return self._bot_thread is not None and self._bot_thread.is_alive()

    @property
    def hotkey_spec(self) -> str:
        return self._hotkey_str

    @property
    def hotkey_display(self) -> str:
        return format_hotkey_display(self._hotkey_str) if self._hotkey_str else "未設定"

    def shutdown_hotkeys(self) -> None:
        """關閉／重啟程式時安全卸除祭祀全域快捷鍵並釋放獨佔暫停。"""
        self._set_exclusive_pause(False)
        if self._hk_session is not None:
            self._hk_session.cancel()
            self._hk_session = None
        self._hk_mgr.unregister_all()

    def _register_ritual_hotkey(self) -> None:
        self._hk_mgr.unregister_all()
        if not self._hotkey_str:
            return
        self._hk_mgr.register(
            self._hotkey_str,
            lambda: self._dispatcher.post(self._on_ritual_hotkey_triggered),
        )

    def _on_ritual_hotkey_triggered(self) -> None:
        """遊戲內按下祭祀快捷鍵：未運行時立刻啟動（免 2 秒切窗倒數），運行中則立即停止。"""
        if self.is_running or self._countdown_timer.isActive():
            self.stop_bot()
            return
        if not self._price_db.is_loaded:
            self._set_status("請先點擊「🔄 更新線上物價」載入市價資料庫後再使用快捷鍵。", "#FBBF24")
            return
        self._clear_table()
        self._set_running_ui(True)
        self._set_status(
            f"⚡ 已由快捷鍵 [{self.hotkey_display}] 觸發，馬上開始掃描恩賜之物…",
            "#F3D18E",
        )
        # 預留 150ms 讓手指離開快捷鍵再送出 Ctrl+Alt+C
        self._countdown_timer.start(150)

    def stop_bot(self) -> None:
        """立即觸發急停（可由頁面按鈕或全域 F12 呼叫）。"""
        if self._countdown_timer.isActive():
            self._countdown_timer.stop()
            self._set_exclusive_pause(False)
            self._set_running_ui(False)
            self._set_status("已取消掃描倒數。", "#94A0B8")
        if self.is_running:
            self._stop_evt.set()
            self._set_status("正在中止祭祀掃描…", "#FBBF24")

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

        # 標題與主控按鈕列
        hdr = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label("祭祀快速選貨（Beta · P1/P2 手把 & 鍵鼠雙模式）", "h1"))
        tcol.addWidget(
            make_label(
                "串接 poe.ninja / poe2scout 雙來源即時市價 · 執行時自動暫停跟隨／巨集／保命防干擾 · 支援 P1+P2 雙人同屏",
                "muted",
            )
        )
        hdr.addLayout(tcol)
        hdr.addStretch()

        self._run_btn = QPushButton("▶ 2 秒後開始掃描")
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

        # 上排雙卡：線上物價庫 + 選貨策略
        top_grid = QGridLayout()
        top_grid.setSpacing(12)

        # 1. 線上物價資料庫卡
        db_card = make_card("true")
        dl = QVBoxLayout(db_card)
        dl.setContentsMargins(16, 14, 16, 14)
        dl.setSpacing(10)
        dl.addWidget(make_label("🌐 線上物價資料庫（poe.ninja 為主 ＋ poe2scout 備援）", "h2"))

        lg_row = QHBoxLayout()
        lg_row.setSpacing(8)
        lg_row.addWidget(make_label("賽季：", "muted"))
        self._league_combo = QComboBox()
        self._league_combo.setMinimumWidth(160)
        self._league_combo.currentIndexChanged.connect(lambda _: self._on_ui_changed())
        lg_row.addWidget(self._league_combo, 1)

        self._sync_btn = QPushButton("🔄 更新線上物價")
        set_button_variant(self._sync_btn, "gold")
        self._sync_btn.setToolTip(
            "從 poe2scout 與官方繁中譯名表同步最新預兆／傳奇／通貨市價\n"
            "注意：新賽季開服後記得先切換上方聯賽再按此更新"
        )
        self._sync_btn.clicked.connect(self._start_price_sync)
        lg_row.addWidget(self._sync_btn)
        dl.addLayout(lg_row)

        self._db_summary_lbl = make_label("尚未同步物價（請點「更新線上物價」）", "mono")
        self._db_summary_lbl.setWordWrap(True)
        dl.addWidget(self._db_summary_lbl)

        # 快速查價試算列
        q_row = QHBoxLayout()
        q_row.setSpacing(8)
        q_row.addWidget(make_label("🔍 查價測試：", "muted"))
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("輸入繁中或英文名（例：右旋提升之兆、獵首）")
        self._search_edit.textChanged.connect(self._on_quick_search)
        q_row.addWidget(self._search_edit, 1)
        dl.addLayout(q_row)

        self._search_result_lbl = make_label("—", "muted")
        self._search_result_lbl.setWordWrap(True)
        dl.addWidget(self._search_result_lbl)

        self._auto_refresh_cb = QCheckBox("啟動時若物價超過 2 小時自動背景更新")
        self._auto_refresh_cb.setChecked(True)
        self._auto_refresh_cb.toggled.connect(lambda _: self._on_ui_changed())
        dl.addWidget(self._auto_refresh_cb)
        dl.addStretch()
        top_grid.addWidget(db_card, 0, 0)

        # 2. 選貨策略與安全設定卡
        cfg_card = make_card("true")
        cl = QVBoxLayout(cfg_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)
        cl.addWidget(make_label("⚙ 選貨策略、操作模式與三重安全閥", "h2"))

        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        mode_row.addWidget(make_label("遊戲介面模式：", "muted"))
        self._mode_combo = QComboBox()
        self._mode_combo.setMinimumHeight(28)
        self._mode_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._mode_combo.setMinimumContentsLength(10)
        self._mode_combo.addItem("🎮 手把模式（P1/P2）", "gamepad")
        self._mode_combo.addItem("🖱 鍵鼠模式", "kb_mouse")
        self._mode_combo.setToolTip(
            "依 POE2 遊戲目前使用的控制介面切換：\n"
            "• 手把模式：滑鼠查價 ＋ 虛擬手把閉環定位（Y直買 / 長按Y+A重骰 / RB+A暫緩 / LB+A上貢）\n"
            "• 鍵鼠模式：網格位於中左 (306,266)，純鍵鼠點擊（Ctrl+左鍵直買 / 點擊延後與刷新）"
        )
        self._mode_combo.currentIndexChanged.connect(lambda _: self._on_ui_changed())
        mode_row.addWidget(self._mode_combo, 1)

        self._gp_player_combo = QComboBox()
        self._gp_player_combo.setMinimumHeight(28)
        self._gp_player_combo.setMaximumWidth(156)
        self._gp_player_combo.addItem("👥 自動雙人 P1→P2", "auto_both")
        self._gp_player_combo.addItem("🟡 僅 P1（左）", "p1")
        self._gp_player_combo.addItem("🔵 僅 P2（右）", "p2")
        self._gp_player_combo.setToolTip(
            "手把模式操作對象：選「自動雙人」時若 P1（左）與 P2（右）同時開祭祀，會自動先跑完 P1 再無縫跑 P2！"
        )
        self._gp_player_combo.currentIndexChanged.connect(lambda _: self._on_ui_changed())
        mode_row.addWidget(self._gp_player_combo)
        cl.addLayout(mode_row)

        hk_row = QHBoxLayout()
        hk_row.setSpacing(6)
        hk_row.addWidget(make_label("遊戲內啟動／停止快捷鍵：", "muted"))
        self._hk_btn = QPushButton("[F7]")
        self._hk_btn.setMinimumWidth(86)
        self._hk_btn.clicked.connect(self._start_hk_capture)
        hk_row.addWidget(self._hk_btn)

        hk_clr = QPushButton("✕")
        hk_clr.setFixedSize(28, 28)
        hk_clr.setToolTip("清除快捷鍵")
        set_button_variant(hk_clr, "icon")
        hk_clr.clicked.connect(self._clear_hotkey)
        hk_row.addWidget(hk_clr)

        hk_rst = QPushButton("預設 F7")
        set_button_variant(hk_rst, "ghost")
        hk_rst.clicked.connect(self._reset_default_hotkey)
        hk_row.addWidget(hk_rst)
        hk_row.addWidget(make_label("（開恩賜之物直接按，免切窗）", "muted"))
        hk_row.addStretch()
        cl.addLayout(hk_row)

        th_row = QHBoxLayout()
        th_row.setSpacing(8)
        th_row.addWidget(make_label("最低選取價值：", "muted"))
        self._min_ex_spin = QDoubleSpinBox()
        self._min_ex_spin.setRange(0.0, 50000.0)
        self._min_ex_spin.setDecimals(1)
        self._min_ex_spin.setSingleStep(5.0)
        self._min_ex_spin.setSuffix(" Ex")
        self._min_ex_spin.setValue(30.0)
        self._min_ex_spin.setMaximumWidth(122)
        self._min_ex_spin.setToolTip("只選取市價高於等於此 Exalted 數值的物品（白名單不受此限制）")
        self._min_ex_spin.valueChanged.connect(self._on_threshold_changed)
        th_row.addWidget(self._min_ex_spin)
        self._min_div_hint = make_label("（≈ 0.09 Div）", "mono")
        th_row.addWidget(self._min_div_hint)
        th_row.addStretch()

        th_row.addWidget(make_label("刷新上限：", "muted"))
        self._reroll_spin = QSpinBox()
        self._reroll_spin.setRange(0, 50)
        self._reroll_spin.setValue(0)
        self._reroll_spin.setSpecialValueText("不限")
        self._reroll_spin.setSuffix(" 頁")
        self._reroll_spin.setMaximumWidth(94)
        self._reroll_spin.setToolTip("設為「不限」時會持續刷新，直到重骰按鈕變灰或無法再刷新為止")
        self._reroll_spin.valueChanged.connect(lambda _: self._on_ui_changed())
        th_row.addWidget(self._reroll_spin)
        cl.addLayout(th_row)

        self._dry_run_cb = QCheckBox(
            "安全試跑模式（Dry-Run：只掃描查價與預覽建議，不點擊買／延後／刷新）"
        )
        self._dry_run_cb.setChecked(True)
        self._dry_run_cb.setToolTip("首次使用或改版後建議先勾選，只掃描報價不花任何貢禮")
        self._dry_run_cb.toggled.connect(lambda _: self._on_ui_changed())
        cl.addWidget(self._dry_run_cb)

        self._defer_first_cb = QCheckBox(
            "優先延後（點右上→選貨→點下方「暫緩道具」），最後一頁再 Ctrl+左鍵高價直買"
        )
        self._defer_first_cb.setChecked(True)
        self._defer_first_cb.setToolTip(
            "非最後一頁優先延後以節省貢禮刷更多頁；若某高價物因延後次數上限無法再延後，會自動在刷新前搶先 Ctrl+左鍵直買"
        )
        self._defer_first_cb.toggled.connect(lambda _: self._on_ui_changed())
        cl.addWidget(self._defer_first_cb)

        self._tribute_king_cb = QCheckBox(
            "全部完成後自動點下方「向王上貢」把剩餘貢禮花完"
        )
        self._tribute_king_cb.setChecked(True)
        self._tribute_king_cb.setToolTip("在最後一頁買完所有目標貨品後，點下方按鈕將剩餘零頭貢禮獻給血王")
        self._tribute_king_cb.toggled.connect(lambda _: self._on_ui_changed())
        cl.addWidget(self._tribute_king_cb)

        cat_row = QHBoxLayout()
        cat_row.setSpacing(14)
        self._omen_cb = QCheckBox("納入預兆／通貨")
        self._omen_cb.setChecked(True)
        self._omen_cb.toggled.connect(lambda _: self._on_ui_changed())
        cat_row.addWidget(self._omen_cb)

        self._unique_cb = QCheckBox("納入傳奇裝備")
        self._unique_cb.setChecked(True)
        self._unique_cb.toggled.connect(lambda _: self._on_ui_changed())
        cat_row.addWidget(self._unique_cb)

        self._rules_cb = QCheckBox("套用自訂規則檔")
        self._rules_cb.setChecked(False)
        self._rules_cb.setToolTip("套用 config/rules/sample_ritual_rules.json 作為額外白名單覆寫")
        self._rules_cb.toggled.connect(lambda _: self._on_ui_changed())
        cat_row.addWidget(self._rules_cb)
        cat_row.addStretch()
        cl.addLayout(cat_row)

        wl_row = QHBoxLayout()
        wl_row.setSpacing(8)
        self._wl_btn = QPushButton("✨ 選取白名單 (0)")
        set_button_variant(self._wl_btn, "ghost")
        self._wl_btn.setToolTip("從線上 API 預兆／傳奇清單勾選必拿物品（無視最低價值門檻）")
        self._wl_btn.clicked.connect(lambda: self._open_list_picker("whitelist"))
        wl_row.addWidget(self._wl_btn)

        self._bl_btn = QPushButton("🚫 選取黑名單 (0)")
        set_button_variant(self._bl_btn, "ghost")
        self._bl_btn.setToolTip("從線上 API 清單勾選最高優先略過的物品（即使估價達標也不買不延後）")
        self._bl_btn.clicked.connect(lambda: self._open_list_picker("blacklist"))
        wl_row.addWidget(self._bl_btn)

        self._lists_preview_lbl = make_label("未設定黑白名單覆寫（可從 API 預兆／傳奇清單勾選）", "muted")
        self._lists_preview_lbl.setWordWrap(True)
        wl_row.addWidget(self._lists_preview_lbl, 1)
        cl.addLayout(wl_row)

        safe_hint = make_label(
            "安全機制：執行中切離 POE2、按 F12、或手動晃動滑鼠超過 40px 皆會立即中止。",
            "muted",
        )
        safe_hint.setWordWrap(True)
        cl.addWidget(safe_hint)
        top_grid.addWidget(cfg_card, 0, 1)
        top_grid.setColumnStretch(0, 5)
        top_grid.setColumnStretch(1, 6)
        root.addLayout(top_grid)

        # 下排：即時掃描結果表
        tbl_card = make_card("true")
        tl = QVBoxLayout(tbl_card)
        tl.setContentsMargins(16, 14, 16, 14)
        tl.setSpacing(8)

        thdr = QHBoxLayout()
        thdr.setSpacing(6)
        thdr.addWidget(make_label("📋 即時掃描與市價判定清單", "h2"))
        thdr.addStretch()

        self._copy_out_btn = QPushButton("📋 複製清單")
        set_button_variant(self._copy_out_btn, "ghost")
        self._copy_out_btn.setToolTip(
            "將完整掃描清單、市價判定與逐步驟操作紀錄複製到剪貼簿，可直接貼上回報排查"
        )
        self._copy_out_btn.clicked.connect(self._copy_output_list)
        thdr.addWidget(self._copy_out_btn)

        self._export_out_btn = QPushButton("💾 匯出清單")
        set_button_variant(self._export_out_btn, "ghost")
        self._export_out_btn.setToolTip(
            "將完整清單與執行日誌儲存為文字檔至 logs/ritual_runs/ 資料夾"
        )
        self._export_out_btn.clicked.connect(self._export_output_list)
        thdr.addWidget(self._export_out_btn)

        clr_btn = QPushButton("清除紀錄")
        set_button_variant(clr_btn, "ghost")
        clr_btn.clicked.connect(self._clear_table)
        thdr.addWidget(clr_btn)
        tl.addLayout(thdr)

        self._status_lbl = make_label(
            "待命：開啟 POE2 祭祀視窗（恩賜之物）後點擊右上角「▶ 2 秒後開始掃描」並切回遊戲即可測試。",
            "muted",
        )
        self._status_lbl.setWordWrap(True)
        tl.addWidget(self._status_lbl)

        self._table = QTableWidget(0, 7)
        self._table.setHorizontalHeaderLabels(
            ["頁", "格", "物品名稱", "英文原名", "估價 (Div)", "估價 (Ex)", "判定／狀態"]
        )
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        self._table.setMinimumHeight(260)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        tl.addWidget(self._table)
        root.addWidget(tbl_card, 1)

    # ── 設定讀寫 ──────────────────────────────────────────────────────

    def reload_ui_from_profile(self) -> None:
        self._loading = True
        try:
            cfg = self._profiles.get_ritual_settings()
            self._hotkey_str = normalize_hotkey_spec(str(cfg.get("ritual_hotkey", "f7"))) or ""
            self._refresh_hk_ui()
            self._register_ritual_hotkey()
            self._populate_league_combo(str(cfg.get("league", "")))
            self._min_ex_spin.setValue(float(cfg.get("min_value_exalted", 30.0)))
            self._reroll_spin.setValue(int(cfg.get("max_rerolls", 0)))
            self._dry_run_cb.setChecked(bool(cfg.get("dry_run", True)))
            self._defer_first_cb.setChecked(bool(cfg.get("defer_first", True)))
            self._tribute_king_cb.setChecked(bool(cfg.get("tribute_to_king_at_end", True)))
            self._omen_cb.setChecked(bool(cfg.get("include_omens_currency", True)))
            self._unique_cb.setChecked(bool(cfg.get("include_uniques", True)))
            self._rules_cb.setChecked(bool(cfg.get("use_custom_rules", False)))
            wl_raw = cfg.get("whitelist_items")
            if isinstance(wl_raw, list) and wl_raw:
                self._whitelist_items = [str(x).strip() for x in wl_raw if str(x).strip()]
            else:
                self._whitelist_items = [
                    t.strip()
                    for t in str(cfg.get("whitelist_text", "")).replace("，", ",").split(",")
                    if t.strip()
                ]
            bl_raw = cfg.get("blacklist_items")
            if isinstance(bl_raw, list) and bl_raw:
                self._blacklist_items = [str(x).strip() for x in bl_raw if str(x).strip()]
            else:
                self._blacklist_items = [
                    t.strip()
                    for t in str(cfg.get("blacklist_text", "")).replace("，", ",").split(",")
                    if t.strip()
                ]
            self._refresh_list_badges()
            ctrl_mode = str(cfg.get("control_mode", "gamepad") or "gamepad")
            m_idx = self._mode_combo.findData(ctrl_mode)
            self._mode_combo.setCurrentIndex(m_idx if m_idx >= 0 else 0)
            gp_tgt = str(cfg.get("gamepad_target_players", "auto_both") or "auto_both")
            p_idx = self._gp_player_combo.findData(gp_tgt)
            self._gp_player_combo.setCurrentIndex(p_idx if p_idx >= 0 else 0)
            self._auto_refresh_cb.setChecked(bool(cfg.get("auto_refresh_prices", True)))
            self._refresh_div_hint()
        finally:
            self._loading = False

    def _populate_league_combo(self, selected: str) -> None:
        self._league_combo.clear()
        self._league_combo.addItem("自動偵測最新活躍賽季", "")
        leagues = list(self._price_db.available_leagues)
        if self._price_db.league and self._price_db.league not in leagues:
            leagues.insert(0, self._price_db.league)
        for lg in leagues:
            self._league_combo.addItem(lg, lg)
        matched = 0
        for i in range(self._league_combo.count()):
            if self._league_combo.itemData(i) == selected:
                matched = i
                break
        self._league_combo.setCurrentIndex(matched)

    def _on_threshold_changed(self) -> None:
        self._refresh_div_hint()
        self._on_ui_changed()

    def _refresh_div_hint(self) -> None:
        rate = max(1.0, float(self._price_db.divine_in_exalted))
        div = self._min_ex_spin.value() / rate
        self._min_div_hint.setText(f"（≈ {div:.2f} Div）")

    def _on_ui_changed(self) -> None:
        if self._loading:
            return
        self._profiles.set_ritual_settings(
            {
                "ritual_hotkey": self._hotkey_str,
                "control_mode": str(self._mode_combo.currentData() or "gamepad"),
                "gamepad_target_players": str(self._gp_player_combo.currentData() or "auto_both"),
                "league": str(self._league_combo.currentData() or ""),
                "min_value_exalted": float(self._min_ex_spin.value()),
                "max_rerolls": int(self._reroll_spin.value()),
                "dry_run": self._dry_run_cb.isChecked(),
                "defer_first": self._defer_first_cb.isChecked(),
                "tribute_to_king_at_end": self._tribute_king_cb.isChecked(),
                "include_omens_currency": self._omen_cb.isChecked(),
                "include_uniques": self._unique_cb.isChecked(),
                "use_custom_rules": self._rules_cb.isChecked(),
                "whitelist_items": list(self._whitelist_items),
                "blacklist_items": list(self._blacklist_items),
                "whitelist_text": ", ".join(self._whitelist_items),
                "blacklist_text": ", ".join(self._blacklist_items),
                "auto_refresh_prices": self._auto_refresh_cb.isChecked(),
            },
            persist=True,
        )

    def _open_list_picker(self, mode: str) -> None:
        if not self._price_db.is_loaded:
            QMessageBox.information(
                self,
                "尚未載入物價清單",
                "請先點擊「🔄 更新線上物價」，載入最新預兆與傳奇目錄後即可從選單勾選！",
            )
            return
        cur = self._whitelist_items if mode == "whitelist" else self._blacklist_items
        dlg = RitualListPickerDialog(
            price_db=self._price_db,
            selected_names=cur,
            mode=mode,
            parent=self,
        )
        if dlg.exec():
            picked = dlg.selected_list()
            if mode == "whitelist":
                self._whitelist_items = picked
            else:
                self._blacklist_items = picked
            self._refresh_list_badges()
            self._on_ui_changed()

    def _refresh_list_badges(self) -> None:
        self._wl_btn.setText(f"✨ 選取白名單 ({len(self._whitelist_items)})")
        self._bl_btn.setText(f"🚫 選取黑名單 ({len(self._blacklist_items)})")
        parts: list[str] = []
        if self._whitelist_items:
            zh_wl = [self._price_db.translate_to_chinese(x) for x in self._whitelist_items[:4]]
            more = f" 等{len(self._whitelist_items)}項" if len(self._whitelist_items) > 4 else ""
            parts.append("白：" + "、".join(zh_wl) + more)
        if self._blacklist_items:
            zh_bl = [self._price_db.translate_to_chinese(x) for x in self._blacklist_items[:4]]
            more = f" 等{len(self._blacklist_items)}項" if len(self._blacklist_items) > 4 else ""
            parts.append("黑：" + "、".join(zh_bl) + more)
        if parts:
            self._lists_preview_lbl.setText(" ｜ ".join(parts))
            self._lists_preview_lbl.setToolTip(
                f"白名單：{', '.join(self._whitelist_items) or '無'}\n"
                f"黑名單：{', '.join(self._blacklist_items) or '無'}"
            )
        else:
            self._lists_preview_lbl.setText("未設定黑白名單（可從 API 預兆／傳奇清單勾選）")
            self._lists_preview_lbl.setToolTip("")

    def _maybe_schedule_auto_refresh(self) -> None:
        """若開啟自動刷新且快取缺失或超過 2 小時，延後 1.5 秒於背景靜默更新物價。"""
        if not self._auto_refresh_cb.isChecked():
            return
        age = time.time() - float(self._price_db.updated_at or 0.0)
        if (not self._price_db.is_loaded) or age >= 7200.0:
            QTimer.singleShot(1500, self._start_price_sync)

    # ── 快捷鍵捕獲與設定 ──────────────────────────────────────────────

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
        self._register_ritual_hotkey()
        self._on_ui_changed()
        if self._on_hotkey_changed is not None:
            self._on_hotkey_changed()

    def _reset_default_hotkey(self) -> None:
        self._finalize_hotkey(str(ProfileManager._RITUAL_DEFAULTS["ritual_hotkey"]))

    def _finalize_hotkey(self, spec: str) -> None:
        norm = normalize_hotkey_spec(spec.strip())
        if not norm:
            self._refresh_hk_ui()
            return
        self._hotkey_str = norm
        self._refresh_hk_ui()
        self._register_ritual_hotkey()
        self._on_ui_changed()
        if self._on_hotkey_changed is not None:
            self._on_hotkey_changed()

        cross = [
            (a, b, sp)
            for a, b, sp in find_hotkey_conflicts(self._profiles)
            if "ritual" in (a, b)
        ]
        if cross:
            others = ", ".join(b if a == "ritual" else a for a, b, _ in cross)
            QMessageBox.warning(
                self,
                "熱鍵衝突提醒",
                f"祭祀快捷鍵 [{format_hotkey_display(norm)}] 與以下功能重複：{others}",
            )

    # ── 物價同步與快速查價 ────────────────────────────────────────────

    def _refresh_price_summary(self) -> None:
        if not self._price_db.is_loaded:
            self._db_summary_lbl.setText(
                "尚未載入物價快取，請點「🔄 更新線上物價」（約 3 秒，自動抓最新賽季＋繁中字典）。"
            )
            return
        ts_str = (
            time.strftime("%m/%d %H:%M", time.localtime(self._price_db.updated_at))
            if self._price_db.updated_at > 0
            else "—"
        )
        src_tag = f"[{self._price_db.source}] " if self._price_db.source else ""
        self._db_summary_lbl.setText(
            f"{src_tag}賽季：{self._price_db.league} · 1 Div ≈ {self._price_db.divine_in_exalted:.0f} Ex · "
            f"{self._price_db.item_count} 筆市價 · {self._price_db.zh_dict_count} 筆繁中對照（{ts_str}）"
        )
        self._refresh_div_hint()

    def _start_price_sync(self) -> None:
        if self._syncing:
            return
        self._syncing = True
        self._sync_btn.setEnabled(False)
        self._sync_btn.setText("⏳ 同步中…")
        chosen_league = str(self._league_combo.currentData() or "") or None

        def _worker() -> None:
            try:
                self._price_db.sync_from_online(
                    league=chosen_league,
                    on_status=lambda m: self._dispatcher.post(
                        lambda msg=m: self._db_summary_lbl.setText(msg)
                    ),
                )
                self._dispatcher.post(lambda: self._on_sync_done(None))
            except Exception as exc:
                self._dispatcher.post(lambda e=str(exc): self._on_sync_done(e))

        threading.Thread(target=_worker, daemon=True, name="Poe2PriceSync").start()

    def _on_sync_done(self, err: Optional[str]) -> None:
        self._syncing = False
        self._sync_btn.setEnabled(True)
        self._sync_btn.setText("🔄 更新線上物價")
        if err:
            self._db_summary_lbl.setText(f"✕ 同步失敗：{err}")
            return
        prev_sel = str(self._league_combo.currentData() or "")
        self._loading = True
        try:
            self._populate_league_combo(prev_sel)
        finally:
            self._loading = False
        self._refresh_price_summary()
        self._refresh_list_badges()
        self._on_quick_search(self._search_edit.text())

    def _on_quick_search(self, text: str) -> None:
        q = text.strip()
        if not q:
            self._search_result_lbl.setText("—")
            return
        if not self._price_db.is_loaded:
            self._search_result_lbl.setText("請先點擊「🔄 更新線上物價」。")
            return
        en = self._price_db.translate_to_english(q)
        entry = self._price_db.lookup_name(q)
        if entry is None:
            self._search_result_lbl.setText(f"查無估價（對應英文：{en}）")
            return
        th = self._min_ex_spin.value()
        verdict = "✓ 達標選取" if entry.price_exalted >= th else "— 低於門檻"
        self._search_result_lbl.setText(
            f"{entry.name_en} [{entry.category}] → "
            f"{entry.price_divine:.3f} Div / {entry.price_exalted:.1f} Ex（{verdict}）"
        )

    # ── 祭祀掃描／自動執行 ────────────────────────────────────────────

    def _start_with_countdown(self) -> None:
        if self.is_running or self._countdown_timer.isActive():
            return
        if not self._price_db.is_loaded:
            self._set_status("請先點擊「🔄 更新線上物價」載入市價資料庫後再掃描。", "#FBBF24")
            return
        self._clear_table()
        self._set_running_ui(True)
        self._set_status("⏱ 2 秒後開始掃描！請立即切換到 POE2「恩賜之物」視窗且手離開滑鼠…", "#F3D18E")
        self._countdown_timer.start(2000)

    def _launch_bot_thread(self) -> None:
        self._stop_evt.clear()
        app_cfg = self._profiles.get_app_settings()
        wl_tokens = tuple(self._whitelist_items)
        bl_tokens = tuple(self._blacklist_items)
        ctrl_mode = str(self._mode_combo.currentData() or "gamepad")
        gp_tgt = str(self._gp_player_combo.currentData() or "auto_both")
        cfg = RitualBotConfig(
            min_value_exalted=float(self._min_ex_spin.value()),
            defer_first=self._defer_first_cb.isChecked(),
            max_rerolls=int(self._reroll_spin.value()),
            dry_run=self._dry_run_cb.isChecked(),
            tribute_to_king_at_end=self._tribute_king_cb.isChecked(),
            include_uniques=self._unique_cb.isChecked(),
            include_omens_currency=self._omen_cb.isChecked(),
            whitelist_names=wl_tokens,
            blacklist_names=bl_tokens,
            control_mode=ctrl_mode,
            gamepad_target_players=gp_tgt,
            capture_target=str(app_cfg.get("capture_monitor", "auto") or "auto"),
            game_window_keyword=str(
                app_cfg.get("game_window_keyword", "Path of Exile") or "Path of Exile"
            ),
            require_game_focus=True,
        )
        rules: list[ItemRule] = []
        if self._rules_cb.isChecked():
            meipass = getattr(sys, "_MEIPASS", None)
            candidates = [Path(app_base_dir()) / "config" / "rules" / "sample_ritual_rules.json"]
            if meipass:
                candidates.append(Path(meipass) / "config" / "rules" / "sample_ritual_rules.json")
            rpath = next((p for p in candidates if p.is_file()), None)
            if rpath is not None:
                try:
                    rules = load_rules_from_json(rpath)
                except Exception:
                    rules = []

        # 執行祭祀前自動暫停自動跟隨、所有巨集、保命監控與手把透傳，避免互相搶手把／干擾游標
        self._set_exclusive_pause(True)

        bot = RitualBot(
            price_db=self._price_db,
            config=cfg,
            custom_rules=rules,
            stop_event=self._stop_evt,
            gamepad_manager=self._get_manager(),
            gamepad_index=self._get_active_player(),
            on_status=lambda m: self._dispatcher.post(
                lambda msg=m: self._on_bot_status(msg)
            ),
            on_item_evaluated=lambda rec: self._dispatcher.post(
                lambda r=rec: self._append_record(r)
            ),
        )

        def _worker() -> None:
            rep = bot.run()
            self._dispatcher.post(lambda r=rep: self._on_bot_finished(r))

        self._bot_thread = threading.Thread(target=_worker, daemon=True, name="RitualBot")
        self._bot_thread.start()

    def _set_exclusive_pause(self, active: bool) -> None:
        if self._exclusive_held == active:
            return
        self._exclusive_held = active
        if self._on_exclusive_changed is not None:
            try:
                self._on_exclusive_changed(active)
            except Exception:
                pass

    def _on_bot_status(self, msg: str) -> None:
        now = time.time()
        ms = int((now - int(now)) * 1000)
        ts = f"{time.strftime('%H:%M:%S', time.localtime(now))}.{ms:03d}"
        self._run_trace.append(f"[{ts}] {msg}")
        self._set_status(msg, "#CBD5E1")

    def _on_bot_finished(self, report: RitualRunReport) -> None:
        self._last_report = report
        self._set_exclusive_pause(False)
        self._set_running_ui(False)
        if report.aborted_reason:
            self._run_trace.append(f"[END] 中止：{report.aborted_reason}")
            self._set_status(f"⚠ 已中止：{report.aborted_reason}", "#FBBF24")
            return
        mode = "試跑預覽" if self._dry_run_cb.isChecked() else "自動執行"
        trib_note = " · 已點「向王上貢」" if report.tributed_to_king else ""
        summary = (
            f"✓ {mode}結束：掃描 {report.pages_scanned} 頁 / {report.items_scanned} 件，"
            f"達標 {report.items_wanted} 件（直買 {report.bought_count} · 延後 {report.deferred_count}{trib_note}）。"
        )
        self._run_trace.append(f"[END] {summary}")
        self._set_status(summary, "#4ADE80")

    def _set_running_ui(self, running: bool) -> None:
        self._run_btn.setEnabled(not running)
        self._stop_btn.setEnabled(running)

    def _set_status(self, text: str, color: str) -> None:
        self._status_lbl.setText(text)
        self._status_lbl.setStyleSheet(f"color: {color}; font-size: 12px;")

    def _clear_table(self) -> None:
        self._table.setRowCount(0)
        self._last_records.clear()
        self._last_report = None
        self._run_trace.clear()

    def format_output_list(self) -> str:
        """輸出完整的祭祀掃描清單、市價判定與逐步驟操作日誌（供複製或匯出排查）。"""
        now_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
        mode_lbl = self._mode_combo.currentText()
        gp_tgt = self._gp_player_combo.currentText()
        dry_txt = "Dry-Run 試跑" if self._dry_run_cb.isChecked() else "實戰執行"
        src = self._price_db.source or "cache"
        lines: list[str] = [
            f"=== Auto_POE2 祭祀掃描結果 ({now_str}) ===",
            f"模式：{mode_lbl} | 對象：{gp_tgt} | {dry_txt} | 門檻：{self._min_ex_spin.value():.1f} Ex",
            f"物價：[{src}] {self._price_db.league or '—'} (1 Div ≈ {self._price_db.divine_in_exalted:.0f} Ex)",
        ]
        if self._last_report is not None:
            r = self._last_report
            lines.append(
                f"總結：掃描 {r.pages_scanned} 頁 / {r.items_scanned} 件 · 達標 {r.items_wanted} 件"
                f"（直買 {r.bought_count} · 延後 {r.deferred_count} · 上貢={'是' if r.tributed_to_king else '否'}）"
                + (f" · 中止={r.aborted_reason}" if r.aborted_reason else "")
            )
        lines.append("")
        lines.append("| 頁 | 格 | 物品名稱 | 英文原名 | Div | Ex | 狀態 | 判定原因 |")
        lines.append("|---|---|---|---|---:|---:|---|---|")
        for rec in self._last_records:
            if rec.executed == "dry_run":
                badge = _DECISION_BADGE.get(rec.decision, ("—", ""))[0]
            else:
                badge = _EXEC_BADGE.get(rec.executed, ("—", ""))[0]
            title = rec.item.display_title
            if rec.item.stack_size > 1:
                title = f"{title} ×{rec.item.stack_size}"
            page_tag = f"{rec.player_label}·{rec.page}" if rec.player_label else f"P{rec.page}"
            div_s = f"{rec.total_divine:.3f}" if rec.price else "—"
            ex_s = f"{rec.total_exalted:.1f}" if rec.price else "—"
            lines.append(
                f"| {page_tag} | ({rec.col},{rec.row}) | {title} | {rec.name_en or '—'} "
                f"| {div_s} | {ex_s} | {badge} | {rec.reason} |"
            )
        if self._run_trace:
            lines.append("")
            lines.append("--- 執行步驟時間軸 ---")
            lines.extend(self._run_trace)
        return "\n".join(lines) + "\n"

    def _copy_output_list(self) -> None:
        if not self._last_records and not self._run_trace:
            self._set_status("目前清單為空，請先執行一次掃描後再複製。", "#94A0B8")
            return
        text = self.format_output_list()
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        self._set_status(
            f"📋 已複製完整清單（{len(self._last_records)} 筆物品 · {len(self._run_trace)} 筆步驟）至剪貼簿！",
            "#4ADE80",
        )

    def _export_output_list(self) -> None:
        if not self._last_records and not self._run_trace:
            self._set_status("目前清單為空，請先執行一次掃描後再匯出。", "#94A0B8")
            return
        out_dir = Path(app_base_dir()) / "logs" / "ritual_runs"
        out_dir.mkdir(parents=True, exist_ok=True)
        fname = f"ritual_{time.strftime('%Y%m%d_%H%M%S', time.localtime())}.txt"
        out_path = out_dir / fname
        out_path.write_text(self.format_output_list(), encoding="utf-8")
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(str(out_path))
        self._set_status(
            f"💾 已匯出至 {out_path}（路徑已同步複製到剪貼簿）",
            "#4ADE80",
        )

    def _append_record(self, rec: RitualEvaluatedItem) -> None:
        self._last_records.append(rec)
        row = self._table.rowCount()
        self._table.insertRow(row)

        if rec.executed == "dry_run":
            badge_txt, color_hex = _DECISION_BADGE.get(rec.decision, ("—", "#94A0B8"))
        else:
            badge_txt, color_hex = _EXEC_BADGE.get(rec.executed, ("—", "#94A0B8"))

        title = rec.item.display_title
        if rec.item.stack_size > 1:
            title = f"{title} ×{rec.item.stack_size}"
        page_tag = f"{rec.player_label}·{rec.page}" if rec.player_label else f"P{rec.page}"
        vals = [
            page_tag,
            f"({rec.col},{rec.row})",
            title,
            rec.name_en or "—",
            f"{rec.total_divine:.3f}" if rec.price else "—",
            f"{rec.total_exalted:.1f}" if rec.price else "—",
            badge_txt,
        ]
        fg = QColor(color_hex)
        for col_i, txt in enumerate(vals):
            it = QTableWidgetItem(txt)
            if col_i in (0, 1, 4, 5, 6):
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if col_i in (2, 4, 5, 6):
                it.setForeground(fg)
            it.setToolTip(rec.reason)
            self._table.setItem(row, col_i, it)
        self._table.scrollToBottom()
