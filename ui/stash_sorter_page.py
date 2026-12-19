"""
ui/stash_sorter_page.py
PySide6 Qt6 倉庫清點與分類（Beta · 鍵鼠自動化）雙分頁介面：
  - 分頁 1「⚙ 掃描與自動分類」：
      * 內建「方案 A（Temp3～Temp6）」實戰規則表，支援自由新增／編輯／排序／停用任意分頁
      * 支援一鍵即時視覺健檢（色域偵測倉庫／背包／釘選清單＋Windows WinRT OCR 自動尋頁）
      * 執行前自動前置健檢與鎖定保護背包原有通貨，結束後自動執行後置閉環查驗
  - 分頁 2「📚 倉存總覽與檢索」：
      * 持久化記錄已掃描／已歸檔各分頁物品（config/stash_catalog.json）
      * 支援品名／基底／完整詞綴多關鍵字檢索，並可依分頁、六大分類、稀有度、物等、市價即時篩選與匯出
"""

from __future__ import annotations

import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Callable, Optional

import mss
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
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
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from automation.stash_picker_bot import (
    PickedItemResult,
    StashPickerBot,
    StashPickerConfig,
    StashPickReport,
)
from automation.stash_sorter_bot import (
    STASH_GRID_SPECS,
    STASH_TAB_LABELS,
    PlanAParams,
    StashScannedItem,
    StashSorterBot,
    StashSorterConfig,
    StashSortReport,
    StashSortRule,
    build_plan_a_rules,
    default_plan_a_rules,
    default_plan_b_5tab_params,
)
from core.display_utils import resolve_capture_rect
from core.grid_layout import STASH_24X24_1080
from core.hotkey_capture import KeyboardCaptureSession
from core.hotkey_manager import HotkeyManager
from core.hotkey_spec import format_hotkey_display, normalize_hotkey_spec
from core.hotkey_validator import find_hotkey_conflicts
from core.item_appraiser import (
    appraisal_rules_path,
    load_appraisal_config,
    reload_active_appraisal_config,
)
from core.paths import app_base_dir
from core.poe2_price_db import Poe2PriceDatabase
from core.poe2_trade_pricer import (
    BackgroundTradePriceQueue,
    Poe2TradePricer,
    TradePriceResult,
    analyze_trade_price_history,
    format_calibration_report_markdown,
    select_low_score_exploration_samples,
)
from core.profile_manager import ProfileManager
from core.screen_capture import mss_raw_to_bgr
from core.stash_catalog import CATALOG_GROUPS, CatalogEntry, StashCatalog
from core.stash_vision import StashHealthReport, inspect_stash_state
from ui.qt_utils import (
    MainThreadDispatcher,
    make_card,
    make_label,
    set_button_variant,
)

_RARITY_LABELS: dict[str, str] = {
    "normal": "普通(白)",
    "magic": "魔法",
    "rare": "稀有",
    "unique": "傳奇",
    "currency": "通貨",
    "gem": "寶石",
    "unknown": "未知",
}

_RARITY_COLORS: dict[str, str] = {
    "normal": "#E2E8F0",
    "magic": "#60A5FA",
    "rare": "#FACC15",
    "unique": "#FB923C",
    "currency": "#F3D18E",
    "gem": "#2DD4BF",
    "unknown": "#94A0B8",
}

_STATUS_BADGE: dict[str, tuple[str, str]] = {
    "dry_run": ("👁 預覽分類", "#E2E8F0"),
    "pending": ("⏳ 待搬運", "#94A0B8"),
    "moved": ("✓ 已搬運", "#4ADE80"),
    "kept": ("— 留原頁", "#64748B"),
    "failed_full": ("⚠ 目標滿倉", "#F87171"),
    "failed_take": ("⚠ 取出失敗", "#FBBF24"),
}

_GRADE_COLORS: dict[str, str] = {
    "S": "#FACC15",
    "A": "#4ADE80",
    "B": "#60A5FA",
    "C": "#94A0B8",
}

_APPRAISAL_ACTIONS: tuple[str, ...] = (
    "高潛力待查價",
    "機會石底材",
    "高階做裝胚",
    "留售／自用",
    "3合1重鑄",
    "拆品質／工匠",
    "拆富豪／賣店",
)


class _NumericTableItem(QTableWidgetItem):
    """支援數值排序（物等／市價）的表格儲存格。"""

    def __init__(self, text: str, sort_val: float) -> None:
        super().__init__(text)
        self._sort_val = float(sort_val)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumericTableItem):
            return self._sort_val < other._sort_val
        return super().__lt__(other)


def summarize_rule_conditions(rule: StashSortRule) -> str:
    """將單條規則條件格式化為精簡可讀摘要。"""
    parts: list[str] = []
    if rule.rarities:
        parts.append("稀有度:" + "/".join(_RARITY_LABELS.get(r, r) for r in rule.rarities))
    if rule.item_classes:
        parts.append(
            "種類:"
            + "、".join(rule.item_classes[:4])
            + ("…" if len(rule.item_classes) > 4 else "")
        )
    if rule.min_ilvl > 0 and rule.max_ilvl > 0:
        parts.append(f"物等 {rule.min_ilvl}~{rule.max_ilvl}")
    elif rule.min_ilvl > 0:
        parts.append(f"物等≥{rule.min_ilvl}")
    elif rule.max_ilvl > 0:
        parts.append(f"物等≤{rule.max_ilvl}")
    if rule.min_quality > 0:
        parts.append(f"品質≥{rule.min_quality}%")
    if rule.min_sockets > 0:
        parts.append(f"洞≥{rule.min_sockets}")
    if rule.min_price_ex > 0:
        parts.append(f"估價≥{rule.min_price_ex:.0f}Ex")
    if rule.min_score > 0:
        parts.append(f"評分≥{rule.min_score}")
    if rule.grades:
        parts.append("評級:" + "/".join(rule.grades))
    if rule.base_keywords:
        parts.append("關鍵字:" + ",".join(rule.base_keywords[:3]))
    if rule.corrupted_filter == "only_corrupted":
        parts.append("僅已腐化")
    elif rule.corrupted_filter == "only_uncorrupted":
        parts.append("僅未腐化")
    return " · ".join(parts) if parts else "全部物品（兜底規則）"


class StashRuleEditorDialog(QDialog):
    """新增／編輯單條倉庫分類規則對話框。"""

    def __init__(
        self,
        rule: Optional[StashSortRule] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("編輯倉庫分類規則" if rule is not None else "新增倉庫分類規則")
        self.setMinimumWidth(520)

        r = rule or StashSortRule(name="新規則", target_tab="temp3")
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(10)

        self._name_edit = QLineEdit(r.name)
        form.addRow("規則名稱：", self._name_edit)

        self._target_combo = QComboBox()
        for key, lbl in STASH_TAB_LABELS.items():
            self._target_combo.addItem(f"{lbl}  [{key}]", key)
        idx = self._target_combo.findData(r.target_tab)
        if idx >= 0:
            self._target_combo.setCurrentIndex(idx)
        form.addRow("目標倉庫頁：", self._target_combo)

        self._classes_edit = QLineEdit(", ".join(r.item_classes))
        self._classes_edit.setPlaceholderText("留空不限；逗號分隔，如：戒指, 項鍊, 腰帶 或 珠寶")
        form.addRow("物品種類：", self._classes_edit)

        rar_box = QHBoxLayout()
        self._rar_cbs: dict[str, QCheckBox] = {}
        for rk in ("normal", "magic", "rare", "unique", "currency", "gem"):
            cb = QCheckBox(_RARITY_LABELS[rk])
            cb.setChecked(rk in r.rarities)
            self._rar_cbs[rk] = cb
            rar_box.addWidget(cb)
        rar_wrap = QWidget()
        rar_wrap.setLayout(rar_box)
        form.addRow("稀有度（全不勾=不限）：", rar_wrap)

        ilvl_row = QHBoxLayout()
        self._min_ilvl = QSpinBox()
        self._min_ilvl.setRange(0, 100)
        self._min_ilvl.setSpecialValueText("不限")
        self._min_ilvl.setValue(r.min_ilvl)
        self._max_ilvl = QSpinBox()
        self._max_ilvl.setRange(0, 100)
        self._max_ilvl.setSpecialValueText("不限")
        self._max_ilvl.setValue(r.max_ilvl)
        ilvl_row.addWidget(make_label("最低：", "muted"))
        ilvl_row.addWidget(self._min_ilvl)
        ilvl_row.addWidget(make_label("最高：", "muted"))
        ilvl_row.addWidget(self._max_ilvl)
        ilvl_row.addStretch()
        ilvl_wrap = QWidget()
        ilvl_wrap.setLayout(ilvl_row)
        form.addRow("物品等級：", ilvl_wrap)

        extra_row = QHBoxLayout()
        self._min_qual = QSpinBox()
        self._min_qual.setRange(0, 30)
        self._min_qual.setSpecialValueText("不限")
        self._min_qual.setSuffix("%")
        self._min_qual.setValue(r.min_quality)
        self._min_sock = QSpinBox()
        self._min_sock.setRange(0, 6)
        self._min_sock.setSpecialValueText("不限")
        self._min_sock.setSuffix("洞")
        self._min_sock.setValue(r.min_sockets)
        self._min_ex = QDoubleSpinBox()
        self._min_ex.setRange(0.0, 50000.0)
        self._min_ex.setDecimals(1)
        self._min_ex.setSpecialValueText("不限")
        self._min_ex.setSuffix(" Ex")
        self._min_ex.setValue(r.min_price_ex)
        extra_row.addWidget(make_label("品質≥", "muted"))
        extra_row.addWidget(self._min_qual)
        extra_row.addWidget(make_label("插槽≥", "muted"))
        extra_row.addWidget(self._min_sock)
        extra_row.addWidget(make_label("市價≥", "muted"))
        extra_row.addWidget(self._min_ex)
        self._min_score = QSpinBox()
        self._min_score.setRange(0, 120)
        self._min_score.setSpecialValueText("不限")
        self._min_score.setSuffix("分")
        self._min_score.setValue(r.min_score)
        extra_row.addWidget(make_label("評分≥", "muted"))
        extra_row.addWidget(self._min_score)
        extra_wrap = QWidget()
        extra_wrap.setLayout(extra_row)
        form.addRow("品質／插槽／估價／評分：", extra_wrap)

        self._kw_edit = QLineEdit(", ".join(r.base_keywords))
        self._kw_edit.setPlaceholderText("留空不限；逗號分隔基底或名稱關鍵字，如：重革腰帶, 珠光項鍊")
        form.addRow("名稱／基底關鍵字：", self._kw_edit)

        self._corr_combo = QComboBox()
        self._corr_combo.addItem("不限腐化狀態", "any")
        self._corr_combo.addItem("僅已腐化", "only_corrupted")
        self._corr_combo.addItem("僅未腐化", "only_uncorrupted")
        cidx = self._corr_combo.findData(r.corrupted_filter)
        if cidx >= 0:
            self._corr_combo.setCurrentIndex(cidx)
        form.addRow("腐化過濾：", self._corr_combo)

        self._ignore_aff_cb = QCheckBox("使用 Ctrl+Shift+左鍵強制放入目標頁（無視倉庫親和力）")
        self._ignore_aff_cb.setChecked(r.ignore_affinity)
        form.addRow("放入方式：", self._ignore_aff_cb)

        self._enabled_cb = QCheckBox("啟用此規則")
        self._enabled_cb.setChecked(r.enabled)
        form.addRow("", self._enabled_cb)

        root.addLayout(form)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def build_rule(self) -> StashSortRule:
        classes = [
            x.strip()
            for x in self._classes_edit.text().replace("、", ",").split(",")
            if x.strip()
        ]
        keywords = [
            x.strip()
            for x in self._kw_edit.text().replace("、", ",").split(",")
            if x.strip()
        ]
        rarities = [rk for rk, cb in self._rar_cbs.items() if cb.isChecked()]
        return StashSortRule(
            name=self._name_edit.text().strip() or "未命名規則",
            target_tab=str(self._target_combo.currentData() or "temp3"),
            enabled=self._enabled_cb.isChecked(),
            item_classes=classes,
            rarities=rarities,
            min_ilvl=int(self._min_ilvl.value()),
            max_ilvl=int(self._max_ilvl.value()),
            min_quality=int(self._min_qual.value()),
            min_sockets=int(self._min_sock.value()),
            min_price_ex=float(self._min_ex.value()),
            min_score=int(self._min_score.value()),
            base_keywords=keywords,
            corrupted_filter=str(self._corr_combo.currentData() or "any"),
            ignore_affinity=self._ignore_aff_cb.isChecked(),
        )


class StashSorterPage(QWidget):
    """倉庫清點、自動分類與倉存總覽檢索主頁。"""

    def __init__(
        self,
        *,
        profile_manager: ProfileManager,
        dispatcher: MainThreadDispatcher,
        catalog: Optional[StashCatalog] = None,
        on_hotkey_changed: Optional[Callable[[], None]] = None,
        on_exclusive_automation_changed: Optional[Callable[[bool], None]] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._profiles = profile_manager
        self._dispatcher = dispatcher
        self._on_hotkey_changed = on_hotkey_changed
        self._on_exclusive_changed = on_exclusive_automation_changed
        self._exclusive_held: bool = False

        self._price_db = Poe2PriceDatabase()
        self._price_db.load_cache()

        self._catalog = catalog if catalog is not None else StashCatalog()
        self._catalog.load()
        self._catalog_filtered: list[CatalogEntry] = []
        self._checked_entry_ids: set[int] = set()
        self._cat_populating: bool = False
        self._pending_pick_targets: list[CatalogEntry] = []

        self._trade_queue = BackgroundTradePriceQueue(
            catalog=self._catalog,
            pricer=Poe2TradePricer(price_db=self._price_db),
            on_item_priced=lambda ent, res: self._dispatcher.post(
                lambda e=ent, r=res: self._on_trade_item_priced(e, r)
            ),
            on_progress=lambda d, t, m: self._dispatcher.post(
                lambda done=d, tot=t, msg=m: self._on_trade_progress(done, tot, msg)
            ),
            on_finished=lambda ok_n, tot, ab: self._dispatcher.post(
                lambda s=ok_n, t=tot, a=ab: self._on_trade_finished(s, t, a)
            ),
        )

        self._hk_mgr = HotkeyManager()
        self._hk_session: Optional[KeyboardCaptureSession] = None
        self._hotkey_str: str = ""

        self._stop_evt = threading.Event()
        self._bot_thread: Optional[threading.Thread] = None
        self._pick_thread: Optional[threading.Thread] = None
        self._health_thread: Optional[threading.Thread] = None
        self._loading: bool = False
        self._force_dry_run_once: bool = False

        self._plan_a_params = PlanAParams()
        self._rules: list[StashSortRule] = default_plan_a_rules()
        self._last_records: list[StashScannedItem] = []
        self._record_row_map: dict[int, int] = {}
        self._last_report: Optional[StashSortReport] = None
        self._run_trace: list[str] = []

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setSingleShot(True)
        self._countdown_timer.timeout.connect(self._launch_bot_thread)

        self._pick_countdown_timer = QTimer(self)
        self._pick_countdown_timer.setSingleShot(True)
        self._pick_countdown_timer.timeout.connect(self._launch_picker_thread)

        self._build_ui()
        self.reload_ui_from_profile()
        self.refresh_catalog_view()

    @property
    def is_running(self) -> bool:
        sort_alive = self._bot_thread is not None and self._bot_thread.is_alive()
        pick_alive = self._pick_thread is not None and self._pick_thread.is_alive()
        return sort_alive or pick_alive

    @property
    def hotkey_spec(self) -> str:
        return self._hotkey_str

    @property
    def hotkey_display(self) -> str:
        return format_hotkey_display(self._hotkey_str) if self._hotkey_str else "未設定"

    def shutdown_hotkeys(self) -> None:
        self._trade_queue.stop()
        self._set_exclusive_pause(False)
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
        self._force_dry_run_once = False
        self._clear_table()
        self._set_running_ui(True)
        self._set_status(
            f"⚡ 已由快捷鍵 [{self.hotkey_display}] 觸發，馬上開始倉庫清點與分類…",
            "#F3D18E",
        )
        self._countdown_timer.start(150)

    def stop_bot(self) -> None:
        if self._countdown_timer.isActive():
            self._countdown_timer.stop()
            self._force_dry_run_once = False
            self._set_exclusive_pause(False)
            self._set_running_ui(False)
            self._set_status("已取消掃描倒數。", "#94A0B8")
        if self._pick_countdown_timer.isActive():
            self._pick_countdown_timer.stop()
            self._pending_pick_targets.clear()
            self._set_exclusive_pause(False)
            self._set_running_ui(False)
            self._cat_detail_lbl.setText("已取消反向挑貨倒數。")
        if self.is_running:
            self._stop_evt.set()
            self._set_status("正在中止倉庫自動化…", "#FBBF24")
            self._cat_detail_lbl.setText("正在中止反向挑貨…")

    # ── UI 建構（頂部標題列 + 雙分頁 QTabWidget） ──────────────────────

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(12)

        # 頂部共用標題列
        hdr = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label("倉庫清點、自動分類與倉存檢索（Beta）", "h1"))
        tcol.addWidget(
            make_label(
                "前置／後置色域健檢 · Windows 原生 OCR 自動尋頁 · 擬人安全批次分類 · APP 內持久化倉存詞綴檢索",
                "muted",
            )
        )
        hdr.addLayout(tcol)
        hdr.addStretch()

        self._health_btn = QPushButton("🩺 立即健檢")
        set_button_variant(self._health_btn, "ghost")
        self._health_btn.setToolTip(
            "不移動滑鼠，立即截取 POE2 畫面偵測倉庫／背包／釘選清單、目前高亮頁，並用 Windows OCR 掃描分頁名稱"
        )
        self._health_btn.clicked.connect(self._on_health_check_clicked)
        hdr.addWidget(self._health_btn)

        self._run_btn = QPushButton("▶ 2 秒後開始掃描")
        set_button_variant(self._run_btn, "primary")
        self._run_btn.setToolTip("點擊後有 2 秒切回 POE2 倉庫畫面；開啟 Dry-Run 時僅唯讀清點預覽並入庫")
        self._run_btn.clicked.connect(self._on_start_clicked)
        hdr.addWidget(self._run_btn)

        self._stop_btn = QPushButton("⏹ 停止")
        set_button_variant(self._stop_btn, "danger")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self.stop_bot)
        hdr.addWidget(self._stop_btn)
        outer.addLayout(hdr)

        # 雙分頁容器
        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_sorter_tab(), "⚙ 掃描與自動分類")
        self._tabs.addTab(self._build_catalog_tab(), "📚 倉存總覽與檢索")
        outer.addWidget(self._tabs, 1)

    def _build_sorter_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget()
        scroll.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(6, 12, 6, 12)
        root.setSpacing(12)

        # 上排雙欄：左＝來源倉與安全閥，右＝分類規則優先表
        top_grid = QGridLayout()
        top_grid.setSpacing(12)

        # 左卡
        cfg_card = make_card("true")
        cl = QVBoxLayout(cfg_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(9)
        cl.addWidget(make_label("⚙ 來源倉庫、健檢與安全設定", "h2"))

        src_row = QHBoxLayout()
        src_row.setSpacing(8)
        src_row.addWidget(make_label("來源倉庫頁：", "muted"))
        self._src_tab_combo = QComboBox()
        self._src_tab_combo.setMinimumHeight(28)
        for key in ("temp1", "temp2", "temp3", "temp4", "temp5", "temp6", "temp7"):
            self._src_tab_combo.addItem(STASH_TAB_LABELS[key], key)
        self._src_tab_combo.currentIndexChanged.connect(lambda _: self._on_ui_changed())
        src_row.addWidget(self._src_tab_combo, 1)

        self._grid_combo = QComboBox()
        self._grid_combo.setMinimumHeight(28)
        self._grid_combo.addItem("四倍倉 24×24", "stash_24x24")
        self._grid_combo.addItem("普通倉 12×12", "stash_12x12")
        self._grid_combo.addItem("資料夾 24×24", "stash_folder_24x24")
        self._grid_combo.addItem("資料夾 12×12", "stash_folder_12x12")
        self._grid_combo.currentIndexChanged.connect(lambda _: self._on_ui_changed())
        src_row.addWidget(self._grid_combo)
        cl.addLayout(src_row)

        fb_row = QHBoxLayout()
        fb_row.setSpacing(8)
        fb_row.addWidget(make_label("未命中規則時：", "muted"))
        self._fallback_combo = QComboBox()
        self._fallback_combo.setMinimumHeight(28)
        for key in ("keep", "temp6", "temp5", "temp4", "temp3", "temp7"):
            self._fallback_combo.addItem(STASH_TAB_LABELS[key], key)
        self._fallback_combo.currentIndexChanged.connect(lambda _: self._on_ui_changed())
        fb_row.addWidget(self._fallback_combo, 1)
        cl.addLayout(fb_row)

        hk_row = QHBoxLayout()
        hk_row.setSpacing(6)
        hk_row.addWidget(make_label("遊戲內快捷鍵：", "muted"))
        self._hk_btn = QPushButton("未設定")
        self._hk_btn.setMinimumWidth(86)
        self._hk_btn.clicked.connect(self._start_hk_capture)
        hk_row.addWidget(self._hk_btn)
        hk_clr = QPushButton("✕")
        hk_clr.setFixedSize(28, 28)
        set_button_variant(hk_clr, "icon")
        hk_clr.clicked.connect(self._clear_hotkey)
        hk_row.addWidget(hk_clr)
        hk_row.addStretch()
        cl.addLayout(hk_row)

        self._dry_run_cb = QCheckBox(
            "安全試跑模式（Dry-Run：只唯讀清點並更新倉存總覽，不搬動任何物品）"
        )
        self._dry_run_cb.setChecked(True)
        self._dry_run_cb.toggled.connect(lambda _: self._on_ui_changed())
        cl.addWidget(self._dry_run_cb)

        self._click_src_cb = QCheckBox(
            "搬運前先點擊右側清單切換來源頁（需先釘選右側分頁清單 🔒）"
        )
        self._click_src_cb.setChecked(True)
        self._click_src_cb.toggled.connect(lambda _: self._on_ui_changed())
        cl.addWidget(self._click_src_cb)

        self._human_mode_cb = QCheckBox(
            "🛡 擬人化安全模式（貝茲曲線滑鼠＋自然隨機停頓＋分批喘息）"
        )
        self._human_mode_cb.setChecked(True)
        self._human_mode_cb.setToolTip(
            "以最小加加速度貝茲曲線滑動滑鼠、高斯隨機點擊時長、每 9~15 次自動換氣微停頓"
        )
        self._human_mode_cb.toggled.connect(lambda _: self._on_ui_changed())
        cl.addWidget(self._human_mode_cb)

        self._verify_cb = QCheckBox(
            "🧮 2D 落點預判與雙重閉環驗證（預判末格＋確認切頁與每件入庫）"
        )
        self._verify_cb.setChecked(True)
        self._verify_cb.setToolTip(
            "取物前預判 12×5 背包剩餘空間與末格落點，切頁優先以右側高亮列驗證（空頁也能準確辨識）"
        )
        self._verify_cb.toggled.connect(lambda _: self._on_ui_changed())
        cl.addWidget(self._verify_cb)

        self._health_cb = QCheckBox(
            "🩺 前置健檢＋後置閉環查驗（開跑前確認倉庫／背包已開，結束後核對保護格與清空狀態）"
        )
        self._health_cb.setChecked(True)
        self._health_cb.toggled.connect(lambda _: self._on_ui_changed())
        cl.addWidget(self._health_cb)

        self._ocr_cb = QCheckBox(
            "🔤 啟用 Windows OCR 自動尋頁（拖動調整倉庫頁順序也能自動辨識座標）"
        )
        self._ocr_cb.setChecked(True)
        self._ocr_cb.setToolTip(
            "使用 Windows 內建 WinRT OCR 讀取右側釘選清單文字與 Y 軸高度（~0.6 秒），免手動重新校準座標"
        )
        self._ocr_cb.toggled.connect(lambda _: self._on_ui_changed())
        cl.addWidget(self._ocr_cb)

        hint = make_label(
            "🛡 自動保護：自動快照背包原有格（如第 0 欄通貨）絕不誤動；隨時按 F12、切窗或晃鼠 40px 立即急停。",
            "muted",
        )
        hint.setWordWrap(True)
        cl.addWidget(hint)
        cl.addStretch()
        top_grid.addWidget(cfg_card, 0, 0)

        # 右卡：分類規則優先表
        rule_card = make_card("true")
        rl = QVBoxLayout(rule_card)
        rl.setContentsMargins(16, 14, 16, 14)
        rl.setSpacing(8)

        rhdr = QHBoxLayout()
        rhdr.addWidget(make_label("🗂 分類規則優先順序（由上而下命中即歸類）", "h2"))
        rhdr.addStretch()

        preset_b_btn = QPushButton("🌟 5頁智慧模式")
        set_button_variant(preset_b_btn, "ghost")
        preset_b_btn.setToolTip(
            "套用方案 2+3 五頁配置：Temp2 高潛力待查價(≥48分) · Temp3 81+白底/胚 · Temp4 珠寶 · Temp5 飾品 · Temp6 拆解回收"
        )
        preset_b_btn.clicked.connect(self._apply_plan_b_5tab_preset)
        rhdr.addWidget(preset_b_btn)

        preset_btn = QPushButton("↻ 4頁方案 A")
        set_button_variant(preset_btn, "ghost")
        preset_btn.setToolTip("載入預設 4 頁方案 A：Temp3 白底/高物等 · Temp4 珠寶 · Temp5 飾品 · Temp6 拆解回收")
        preset_btn.clicked.connect(self._reset_plan_a)
        rhdr.addWidget(preset_btn)

        add_btn = QPushButton("＋ 新增規則")
        set_button_variant(add_btn, "primary")
        add_btn.clicked.connect(self._add_rule)
        rhdr.addWidget(add_btn)
        rl.addLayout(rhdr)

        # 快速可調參數列（白底物等／非白高物等／飾品物等／高價直收／Temp2 潛力分流／白底關鍵字）
        param_row1 = QHBoxLayout()
        param_row1.setSpacing(6)
        param_row1.addWidget(make_label("白底物等≥", "muted"))
        self._p_white_ilvl = QSpinBox()
        self._p_white_ilvl.setRange(0, 100)
        self._p_white_ilvl.setSpecialValueText("不限")
        self._p_white_ilvl.setToolTip("例如設 81：只有 ilvl ≥ 81 的白裝才歸入白底頁，低於 81 的白裝自動歸入回收頁")
        param_row1.addWidget(self._p_white_ilvl)

        param_row1.addWidget(make_label("高物等≥", "muted"))
        self._p_high_ilvl = QSpinBox()
        self._p_high_ilvl.setRange(0, 100)
        self._p_high_ilvl.setSpecialValueText("關閉")
        self._p_high_ilvl.setValue(79)
        self._p_high_ilvl.setToolTip("非白（藍／黃／傳奇）高物等做裝胚門檻")
        param_row1.addWidget(self._p_high_ilvl)

        param_row1.addWidget(make_label("飾品物等≥", "muted"))
        self._p_jew_ilvl = QSpinBox()
        self._p_jew_ilvl.setRange(0, 100)
        self._p_jew_ilvl.setSpecialValueText("不限")
        self._p_jew_ilvl.setValue(65)
        self._p_jew_ilvl.setToolTip("戒指／項鍊／腰帶（藍／黃／傳奇）進入飾品專區的最低物等")
        param_row1.addWidget(self._p_jew_ilvl)

        param_row1.addWidget(make_label("高市價≥", "muted"))
        self._p_high_ex = QDoubleSpinBox()
        self._p_high_ex.setRange(0.0, 50000.0)
        self._p_high_ex.setDecimals(0)
        self._p_high_ex.setSuffix(" Ex")
        self._p_high_ex.setSpecialValueText("關閉")
        self._p_high_ex.setToolTip("設 >0 時在最優先層自動加入高市價直收規則（例：20 Ex）")
        param_row1.addWidget(self._p_high_ex)
        param_row1.addStretch()
        rl.addLayout(param_row1)

        param_row_t2 = QHBoxLayout()
        param_row_t2.setSpacing(6)
        self._p_temp2_cb = QCheckBox("🌟 啟用 Temp2 高潛力待查價頁（本地初篩達標先集中進 Temp2，再背景低速查 Trade2）")
        self._p_temp2_cb.setChecked(False)
        param_row_t2.addWidget(self._p_temp2_cb)
        param_row_t2.addWidget(make_label("潛力分≥", "muted"))
        self._p_pot_score = QSpinBox()
        self._p_pot_score.setRange(20, 100)
        self._p_pot_score.setValue(48)
        self._p_pot_score.setToolTip("本地詞綴協同評分達此門檻（48=A級以上、70=S級）自動分流進 Temp2 待背景查價")
        param_row_t2.addWidget(self._p_pot_score)
        param_row_t2.addStretch()
        rl.addLayout(param_row_t2)

        param_row2 = QHBoxLayout()
        param_row2.setSpacing(6)
        param_row2.addWidget(make_label("白底基底：", "muted"))
        self._p_white_kw = QLineEdit()
        self._p_white_kw.setPlaceholderText("留空=全收；逗號分隔指定基底如：重革腰帶, 珠光項鍊, 三相戒指")
        param_row2.addWidget(self._p_white_kw, 1)

        apply_params_btn = QPushButton("⚡ 套用參數更新規則")
        set_button_variant(apply_params_btn, "primary")
        apply_params_btn.setToolTip("依上方物等／基底／市價門檻立即重建並儲存方案 A 規則表")
        apply_params_btn.clicked.connect(self._apply_plan_a_params)
        param_row2.addWidget(apply_params_btn)
        rl.addLayout(param_row2)

        self._rule_tbl = QTableWidget(0, 4)
        self._rule_tbl.setHorizontalHeaderLabels(["#", "規則名稱", "條件摘要", "去向分頁"])
        self._rule_tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._rule_tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._rule_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._rule_tbl.verticalHeader().setVisible(False)
        self._rule_tbl.setMinimumHeight(215)
        self._rule_tbl.setMaximumHeight(275)
        self._rule_tbl.doubleClicked.connect(lambda _: self._edit_selected_rule())
        rh = self._rule_tbl.horizontalHeader()
        rh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        rh.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        rh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        rh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self._rule_tbl.setColumnWidth(0, 34)
        self._rule_tbl.setColumnWidth(1, 170)
        self._rule_tbl.setColumnWidth(3, 92)
        rl.addWidget(self._rule_tbl)

        rbar = QHBoxLayout()
        rbar.setSpacing(6)
        for text, slot in (
            ("↑ 上移", lambda: self._move_selected_rule(-1)),
            ("↓ 下移", lambda: self._move_selected_rule(1)),
            ("✏ 編輯", self._edit_selected_rule),
            ("⏯ 啟用/停用", self._toggle_selected_rule),
            ("🗑 刪除", self._delete_selected_rule),
        ):
            b = QPushButton(text)
            set_button_variant(b, "ghost")
            b.clicked.connect(slot)
            rbar.addWidget(b)
        rbar.addStretch()
        rl.addLayout(rbar)

        top_grid.addWidget(rule_card, 0, 1)
        top_grid.setColumnStretch(0, 5)
        top_grid.setColumnStretch(1, 7)
        root.addLayout(top_grid)

        # 下排：健檢／查驗結果條 + 清點與搬運明細表
        tbl_card = make_card("true")
        tl = QVBoxLayout(tbl_card)
        tl.setContentsMargins(16, 14, 16, 14)
        tl.setSpacing(8)

        thdr = QHBoxLayout()
        thdr.setSpacing(6)
        thdr.addWidget(make_label("📋 本次掃描與分類去向清單", "h2"))
        thdr.addStretch()

        copy_btn = QPushButton("📋 複製清單")
        set_button_variant(copy_btn, "ghost")
        copy_btn.clicked.connect(self._copy_output_list)
        thdr.addWidget(copy_btn)

        export_btn = QPushButton("💾 匯出清單")
        set_button_variant(export_btn, "ghost")
        export_btn.clicked.connect(self._export_output_list)
        thdr.addWidget(export_btn)

        clr_btn = QPushButton("清除紀錄")
        set_button_variant(clr_btn, "ghost")
        clr_btn.clicked.connect(self._clear_table)
        thdr.addWidget(clr_btn)
        tl.addLayout(thdr)

        self._audit_lbl = make_label(
            "🩺 健檢狀態：尚未檢查（可點右上角「🩺 立即健檢」在不碰滑鼠的情況下確認倉庫狀態與 OCR 分頁）",
            "muted",
        )
        self._audit_lbl.setWordWrap(True)
        tl.addWidget(self._audit_lbl)

        self._status_lbl = make_label(
            "待命：開啟 POE2 倉庫並釘選右側分頁清單（🔒），先勾選 Dry-Run 試跑預覽清點結果再實戰搬運。",
            "muted",
        )
        self._status_lbl.setWordWrap(True)
        tl.addWidget(self._status_lbl)

        self._table = QTableWidget(0, 8)
        self._table.setHorizontalHeaderLabels(
            ["格", "種類", "稀有度", "物等", "物品名稱／基底", "命中規則", "去向分頁", "狀態"]
        )
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        self._table.setAlternatingRowColors(True)
        self._table.setMinimumHeight(270)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(0, 62)
        self._table.setColumnWidth(1, 76)
        self._table.setColumnWidth(2, 68)
        self._table.setColumnWidth(3, 52)
        self._table.setColumnWidth(5, 180)
        self._table.setColumnWidth(6, 90)
        self._table.setColumnWidth(7, 96)
        tl.addWidget(self._table)
        root.addWidget(tbl_card)
        return scroll

    def _build_catalog_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(6, 12, 6, 8)
        root.setSpacing(10)

        # 上方檢索條件卡
        flt_card = make_card("true")
        fl = QVBoxLayout(flt_card)
        fl.setContentsMargins(16, 12, 16, 12)
        fl.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(make_label("🔍 關鍵字（品名／基底／詞綴）：", "muted"))
        self._cat_kw_edit = QLineEdit()
        self._cat_kw_edit.setPlaceholderText("空白分隔多條件 AND，例如：精魂 權杖、生命 抗性、重革腰帶…")
        self._cat_kw_edit.setClearButtonEnabled(True)
        self._cat_kw_edit.textChanged.connect(lambda _: self._apply_catalog_filter())
        row1.addWidget(self._cat_kw_edit, 1)

        scan_now_btn = QPushButton("🔄 唯讀掃描目前來源頁入庫")
        set_button_variant(scan_now_btn, "primary")
        scan_now_btn.setToolTip("不搬動任何物品，立即以 Dry-Run 唯讀掃描目前選定的來源頁並更新此倉存總覽")
        scan_now_btn.clicked.connect(self._on_readonly_scan_into_catalog)
        row1.addWidget(scan_now_btn)
        fl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)

        row2.addWidget(make_label("分頁：", "muted"))
        self._cat_tab_combo = QComboBox()
        self._cat_tab_combo.setMinimumWidth(105)
        self._cat_tab_combo.currentIndexChanged.connect(lambda _: self._apply_catalog_filter())
        row2.addWidget(self._cat_tab_combo)

        row2.addWidget(make_label("大分類：", "muted"))
        self._cat_group_combo = QComboBox()
        self._cat_group_combo.addItem("全部大類", "")
        for g in CATALOG_GROUPS:
            self._cat_group_combo.addItem(g, g)
        self._cat_group_combo.currentIndexChanged.connect(lambda _: self._apply_catalog_filter())
        row2.addWidget(self._cat_group_combo)

        row2.addWidget(make_label("稀有度：", "muted"))
        self._cat_rar_combo = QComboBox()
        self._cat_rar_combo.addItem("全部", "")
        for rk in ("normal", "magic", "rare", "unique", "currency", "gem"):
            self._cat_rar_combo.addItem(_RARITY_LABELS[rk], rk)
        self._cat_rar_combo.currentIndexChanged.connect(lambda _: self._apply_catalog_filter())
        row2.addWidget(self._cat_rar_combo)

        row2.addWidget(make_label("評級：", "muted"))
        self._cat_grade_combo = QComboBox()
        self._cat_grade_combo.addItem("全部", "")
        for gk, gl in (("S", "S 級（頂級）"), ("A", "A 級（高潛力）"), ("B", "B 級（可用）"), ("C", "C 級（拆/重鑄）")):
            self._cat_grade_combo.addItem(gl, gk)
        self._cat_grade_combo.currentIndexChanged.connect(lambda _: self._apply_catalog_filter())
        row2.addWidget(self._cat_grade_combo)

        row2.addWidget(make_label("建議：", "muted"))
        self._cat_action_combo = QComboBox()
        self._cat_action_combo.addItem("全部處置", "")
        for act in _APPRAISAL_ACTIONS:
            self._cat_action_combo.addItem(act, act)
        self._cat_action_combo.currentIndexChanged.connect(lambda _: self._apply_catalog_filter())
        row2.addWidget(self._cat_action_combo)

        row2.addWidget(make_label("物等≥", "muted"))
        self._cat_ilvl_spin = QSpinBox()
        self._cat_ilvl_spin.setRange(0, 100)
        self._cat_ilvl_spin.setSpecialValueText("不限")
        self._cat_ilvl_spin.valueChanged.connect(lambda _: self._apply_catalog_filter())
        row2.addWidget(self._cat_ilvl_spin)

        row2.addWidget(make_label("市價≥", "muted"))
        self._cat_ex_spin = QDoubleSpinBox()
        self._cat_ex_spin.setRange(0.0, 50000.0)
        self._cat_ex_spin.setDecimals(1)
        self._cat_ex_spin.setSuffix(" Ex")
        self._cat_ex_spin.setSpecialValueText("不限")
        self._cat_ex_spin.valueChanged.connect(lambda _: self._apply_catalog_filter())
        row2.addWidget(self._cat_ex_spin)

        reset_flt_btn = QPushButton("重設篩選")
        set_button_variant(reset_flt_btn, "ghost")
        reset_flt_btn.clicked.connect(self._reset_catalog_filters)
        row2.addWidget(reset_flt_btn)
        row2.addStretch()
        fl.addLayout(row2)
        root.addWidget(flt_card)

        # 中段：統計列＋操作按鈕＋倉存表格
        list_card = make_card("true")
        ll = QVBoxLayout(list_card)
        ll.setContentsMargins(16, 12, 16, 12)
        ll.setSpacing(8)

        shdr = QHBoxLayout()
        shdr.setSpacing(6)
        self._cat_summary_lbl = make_label("📚 尚無倉存紀錄，請先掃描倉庫或執行分類。", "muted")
        self._cat_summary_lbl.setWordWrap(True)
        shdr.addWidget(self._cat_summary_lbl, 1)

        reload_btn = QPushButton("↻ 重載倉存")
        set_button_variant(reload_btn, "ghost")
        reload_btn.clicked.connect(self._reload_catalog_from_disk)
        shdr.addWidget(reload_btn)

        reapp_btn = QPushButton("🔄 熱重載評分")
        set_button_variant(reapp_btn, "ghost")
        reapp_btn.setToolTip(
            "重新讀取 config/item_appraisal_rules.json 並立即重算全倉 S/A/B/C 評分與處置建議（免重開程式）"
        )
        reapp_btn.clicked.connect(self._hot_reload_appraisal_rules)
        shdr.addWidget(reapp_btn)

        edit_w_btn = QPushButton("📝 評分權重檔")
        set_button_variant(edit_w_btn, "ghost")
        edit_w_btn.setToolTip("開啟 config/item_appraisal_rules.json（改完按「🔄 熱重載評分」立即生效）")
        edit_w_btn.clicked.connect(self._open_appraisal_rules_file)
        shdr.addWidget(edit_w_btn)

        cal_btn = QPushButton("📊 校準報告")
        set_button_variant(cal_btn, "ghost")
        cal_btn.setToolTip(
            "分析 logs/trade_price_history.jsonl 中的漏網之魚與虛高偏差，匯出並複製 Markdown 報告供 AI Agent 幫你調整權重"
        )
        cal_btn.clicked.connect(self._export_calibration_report)
        shdr.addWidget(cal_btn)

        copy_cat_btn = QPushButton("📋 複製")
        set_button_variant(copy_cat_btn, "ghost")
        copy_cat_btn.clicked.connect(self._copy_catalog_filtered)
        shdr.addWidget(copy_cat_btn)

        exp_cat_btn = QPushButton("💾 匯出")
        set_button_variant(exp_cat_btn, "ghost")
        exp_cat_btn.clicked.connect(self._export_catalog_filtered)
        shdr.addWidget(exp_cat_btn)

        clr_cat_btn = QPushButton("🗑 清空")
        set_button_variant(clr_cat_btn, "ghost")
        clr_cat_btn.clicked.connect(self._clear_catalog_prompt)
        shdr.addWidget(clr_cat_btn)
        ll.addLayout(shdr)

        # 反向從倉庫挑貨 + 背景 Trade2 低速查價操作列
        pbar = QHBoxLayout()
        pbar.setSpacing(6)
        sel_all_btn = QPushButton("☑ 全選篩選")
        set_button_variant(sel_all_btn, "ghost")
        sel_all_btn.clicked.connect(self._select_all_catalog_filtered)
        pbar.addWidget(sel_all_btn)

        sel_none_btn = QPushButton("☐ 取消勾選")
        set_button_variant(sel_none_btn, "ghost")
        sel_none_btn.clicked.connect(self._clear_catalog_selection)
        pbar.addWidget(sel_none_btn)

        self._pick_dry_cb = QCheckBox("👁 僅定位試跑")
        self._pick_dry_cb.setToolTip("只移動滑鼠確認目標物品所在格位，不實際取出至背包")
        self._pick_dry_cb.setChecked(False)
        pbar.addWidget(self._pick_dry_cb)

        self._trade_q_btn = QPushButton("🌐 背景低速查價 (Temp2/潛力)")
        set_button_variant(self._trade_q_btn, "ghost")
        self._trade_q_btn.setToolTip(
            "方案 3 防限流背景查價：每件間隔 11.5 秒慢慢查詢官方 Trade2 直購價並寫入 logs/trade_price_history.jsonl"
        )
        self._trade_q_btn.clicked.connect(self._on_start_bg_trade_pricing)
        pbar.addWidget(self._trade_q_btn)

        self._explore_low_cb = QCheckBox("🎲 20%抽查低分件")
        self._explore_low_cb.setChecked(True)
        self._explore_low_cb.setToolTip(
            "背景查價時自動混入約 20% 尚未查價的 B／高物等 C 級裝備，防止新賽季冷門神詞漏網，並累積校準樣本供 Agent 優化權重"
        )
        pbar.addWidget(self._explore_low_cb)

        self._trade_stop_btn = QPushButton("⏹ 停查")
        set_button_variant(self._trade_stop_btn, "danger")
        self._trade_stop_btn.setEnabled(False)
        self._trade_stop_btn.clicked.connect(self._on_stop_bg_trade_pricing)
        pbar.addWidget(self._trade_stop_btn)

        self._open_trade_url_btn = QPushButton("🔗 市集頁")
        set_button_variant(self._open_trade_url_btn, "ghost")
        self._open_trade_url_btn.setToolTip("於瀏覽器開啟目前選中物品的官方 Trade2 查價結果頁")
        self._open_trade_url_btn.setEnabled(False)
        self._open_trade_url_btn.clicked.connect(self._on_open_selected_trade_url)
        pbar.addWidget(self._open_trade_url_btn)

        pbar.addStretch()

        self._pick_btn = QPushButton("🎯 反向提取勾選物品至背包 (0)")
        set_button_variant(self._pick_btn, "primary")
        self._pick_btn.setToolTip(
            "自動切換到勾選物品所在倉庫分頁，經 Ctrl+Alt+C 核對品名／指紋無誤後以 Ctrl+左鍵取出至背包（背包滿自動停手）"
        )
        self._pick_btn.clicked.connect(self._on_pick_selected_clicked)
        pbar.addWidget(self._pick_btn)
        ll.addLayout(pbar)

        self._trade_q_lbl = make_label(
            "🌐 背景 Trade2 查價待命：建議開啟 5 頁模式將高潛力裝備集中放進 Temp2，再於背景每 ~12 秒安全查價（絕不觸發限流）。",
            "muted",
        )
        self._trade_q_lbl.setWordWrap(True)
        ll.addWidget(self._trade_q_lbl)

        self._cat_table = QTableWidget(0, 11)
        self._cat_table.setHorizontalHeaderLabels(
            [
                "選",
                "分頁",
                "格位",
                "評級／處置",
                "種類",
                "稀有度",
                "物等",
                "物品名稱／基底",
                "市價／Trade2",
                "估價(Ex)",
                "主要詞綴",
            ]
        )
        self._cat_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._cat_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._cat_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._cat_table.verticalHeader().setVisible(False)
        self._cat_table.setAlternatingRowColors(True)
        self._cat_table.setSortingEnabled(True)
        self._cat_table.itemSelectionChanged.connect(self._on_catalog_row_selected)
        self._cat_table.itemChanged.connect(self._on_catalog_item_changed)
        ch = self._cat_table.horizontalHeader()
        for ci in (0, 1, 2, 3, 4, 5, 6, 8, 9):
            ch.setSectionResizeMode(ci, QHeaderView.ResizeMode.Fixed)
        ch.setSectionResizeMode(7, QHeaderView.ResizeMode.Interactive)
        ch.setSectionResizeMode(10, QHeaderView.ResizeMode.Stretch)
        self._cat_table.setColumnWidth(0, 32)
        self._cat_table.setColumnWidth(1, 62)
        self._cat_table.setColumnWidth(2, 52)
        self._cat_table.setColumnWidth(3, 132)
        self._cat_table.setColumnWidth(4, 62)
        self._cat_table.setColumnWidth(5, 60)
        self._cat_table.setColumnWidth(6, 44)
        self._cat_table.setColumnWidth(7, 200)
        self._cat_table.setColumnWidth(8, 132)
        self._cat_table.setColumnWidth(9, 64)
        ll.addWidget(self._cat_table, 1)

        # 底部選取物品完整詞綴檢視列
        self._cat_detail_lbl = make_label(
            "點選上方任意一列物品即可在此檢視完整詞綴、分頁位置與最後掃描時間（滑鼠移上亦有 Tooltip）。",
            "muted",
        )
        self._cat_detail_lbl.setWordWrap(True)
        self._cat_detail_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ll.addWidget(self._cat_detail_lbl)

        root.addWidget(list_card, 1)
        return page

    # ── 即時健檢（不碰滑鼠） ──────────────────────────────────────────

    def _on_health_check_clicked(self) -> None:
        if self._health_thread is not None and self._health_thread.is_alive():
            return
        self._health_btn.setEnabled(False)
        self._set_audit_banner(
            "🩺 正在截取 POE2 畫面並進行色域健檢"
            + (" ＋ Windows WinRT OCR 尋頁…" if self._ocr_cb.isChecked() else "…"),
            "#F3D18E",
        )
        app_cfg = self._profiles.get_app_settings()
        capture_target = str(app_cfg.get("capture_monitor", "auto") or "auto")
        game_kw = str(app_cfg.get("game_window_keyword", "Path of Exile") or "Path of Exile")
        grid_key = str(self._grid_combo.currentData() or "stash_24x24")
        src_spec = STASH_GRID_SPECS.get(grid_key, STASH_24X24_1080)
        run_ocr = self._ocr_cb.isChecked()

        def _worker() -> None:
            try:
                rect = resolve_capture_rect(capture_target, game_keyword=game_kw)
                origin = (int(rect["left"]), int(rect["top"]))
                with mss.mss() as sct:
                    frame = mss_raw_to_bgr(sct.grab(rect))
                rep = inspect_stash_state(
                    frame,
                    rect,
                    frame_origin=origin,
                    stash_spec=src_spec,
                    run_ocr=run_ocr,
                )
                self._dispatcher.post(lambda r=rep: self._on_health_check_done(r, None))
            except Exception as exc:
                self._dispatcher.post(lambda e=str(exc): self._on_health_check_done(None, e))

        self._health_thread = threading.Thread(
            target=_worker, daemon=True, name="StashHealthCheck"
        )
        self._health_thread.start()

    def _on_health_check_done(
        self, report: Optional[StashHealthReport], error: Optional[str]
    ) -> None:
        self._health_btn.setEnabled(True)
        if error:
            self._set_audit_banner(f"✕ 即時健檢失敗：{error}", "#F87171")
            return
        if report is None:
            return
        msg = report.format_summary("即時健檢")
        if report.warnings:
            msg += " · 提醒：" + "；".join(report.warnings)
        elif report.ocr_tabs:
            sample = ", ".join(list(report.ocr_tabs.keys())[:8])
            msg += f"（辨識：{sample}{'…' if len(report.ocr_tabs) > 8 else ''}）"
        color = "#4ADE80" if (report.ok and report.dropdown_open) else "#FBBF24"
        self._set_audit_banner(msg, color)

    def _set_audit_banner(self, text: str, color: str) -> None:
        self._audit_lbl.setText(text)
        self._audit_lbl.setStyleSheet(f"color: {color}; font-size: 12px;")

    # ── 倉存總覽與檢索邏輯 ────────────────────────────────────────────

    def refresh_catalog_view(self) -> None:
        """同步分頁下拉選單並重新套用所有篩選條件刷新倉存表。"""
        prev_tab = str(self._cat_tab_combo.currentData() or "")
        self._cat_tab_combo.blockSignals(True)
        try:
            self._cat_tab_combo.clear()
            self._cat_tab_combo.addItem("全部分頁", "")
            counts = self._catalog.tab_counts()
            for tab_k, cnt in counts.items():
                self._cat_tab_combo.addItem(f"{tab_k.upper()} ({cnt})", tab_k)
            idx = self._cat_tab_combo.findData(prev_tab)
            self._cat_tab_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self._cat_tab_combo.blockSignals(False)
        self._apply_catalog_filter()

    def _apply_catalog_filter(self) -> None:
        filtered = self._catalog.query(
            keyword=self._cat_kw_edit.text(),
            tab=str(self._cat_tab_combo.currentData() or ""),
            group=str(self._cat_group_combo.currentData() or ""),
            rarity=str(self._cat_rar_combo.currentData() or ""),
            grade=str(self._cat_grade_combo.currentData() or ""),
            action=str(self._cat_action_combo.currentData() or ""),
            min_ilvl=int(self._cat_ilvl_spin.value()),
            min_price_ex=float(self._cat_ex_spin.value()),
        )
        self._catalog_filtered = filtered

        was_sorting = self._cat_table.isSortingEnabled()
        self._cat_populating = True
        self._cat_table.setSortingEnabled(False)
        self._cat_table.setRowCount(0)

        # 清除已不存在於目前倉存的舊勾選 id
        live_ids = {id(e) for e in self._catalog.entries}
        self._checked_entry_ids.intersection_update(live_ids)

        total_ex = 0.0
        try:
            for row_i, e in enumerate(filtered):
                total_ex += e.price_ex
                self._cat_table.insertRow(row_i)
                pos = f"({e.col},{e.row})" if e.col >= 0 and e.row >= 0 else "—"
                title = e.display_title
                if e.quality > 0:
                    title += f" (+{e.quality}%)"
                if e.sockets > 0:
                    title += f" [{e.sockets}洞]"
                if e.corrupted:
                    title += " [腐化]"
                mod_snip = " / ".join(e.mods[:2])
                if len(e.mods) > 2:
                    mod_snip += f" …(+{len(e.mods) - 2})"
                grade_badge = f"{e.appraisal_grade}({e.appraisal_score}) {e.appraisal_action}"
                trade_txt = e.trade_price_text or (
                    f"≈{e.price_ex:.1f} Ex" if e.price_ex >= 0.5 else "—"
                )

                tooltip_lines = [
                    f"[{e.tab.upper()}] {title}",
                    f"種類：{e.item_class}（{e.category_group}） · 稀有度：{_RARITY_LABELS.get(e.rarity, e.rarity)} · 物等：{e.item_level or '—'}",
                    f"方案 2 評級：{grade_badge}",
                ]
                if e.appraisal_reasons:
                    tooltip_lines.append("評分依據：" + " · ".join(e.appraisal_reasons))
                if e.trade_price_text:
                    tooltip_lines.append(f"Trade2 市價：{e.trade_price_text}")
                elif e.price_ex >= 0.1:
                    tooltip_lines.append(f"估價：≈ {e.price_ex:.1f} Ex ({e.price_div:.3f} Div)")
                if e.mods:
                    tooltip_lines.append("────────")
                    tooltip_lines.extend(e.mods)
                if e.updated_at:
                    tooltip_lines.append(f"更新時間：{e.updated_at}")
                tip = "\n".join(tooltip_lines)

                chk_it = QTableWidgetItem("")
                chk_it.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsUserCheckable
                )
                chk_it.setCheckState(
                    Qt.CheckState.Checked
                    if id(e) in self._checked_entry_ids
                    else Qt.CheckState.Unchecked
                )

                items: list[QTableWidgetItem] = [
                    chk_it,
                    QTableWidgetItem(e.tab.upper()),
                    QTableWidgetItem(pos),
                    _NumericTableItem(grade_badge, float(e.appraisal_score)),
                    QTableWidgetItem(e.item_class),
                    QTableWidgetItem(_RARITY_LABELS.get(e.rarity, e.rarity)),
                    _NumericTableItem(str(e.item_level or "—"), float(e.item_level)),
                    QTableWidgetItem(title),
                    QTableWidgetItem(trade_txt),
                    _NumericTableItem(
                        f"{e.price_ex:.1f}" if e.price_ex >= 0.1 else "—",
                        float(e.price_ex),
                    ),
                    QTableWidgetItem(mod_snip or "—"),
                ]
                rar_color = QColor(_RARITY_COLORS.get(e.rarity, "#E2E8F0"))
                grade_color = QColor(_GRADE_COLORS.get(e.appraisal_grade, "#CBD5E1"))
                for ci, it in enumerate(items):
                    it.setToolTip(tip)
                    it.setData(Qt.ItemDataRole.UserRole, e)
                    if ci in (0, 1, 2, 4, 5, 6, 8, 9):
                        it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if ci == 1:
                        it.setForeground(QColor("#F3D18E"))
                    elif ci == 3:
                        it.setForeground(grade_color)
                    elif ci in (5, 7):
                        it.setForeground(rar_color)
                    elif ci in (8, 9) and (e.price_ex >= 5.0 or "Div" in trade_txt):
                        it.setForeground(QColor("#4ADE80"))
                    self._cat_table.setItem(row_i, ci, it)
        finally:
            self._cat_table.setSortingEnabled(was_sorting)
            self._cat_populating = False
        self._update_pick_button_label()

        total_all = len(self._catalog.entries)
        counts = self._catalog.tab_counts()
        dist = " · ".join(f"{k.upper()}:{v}" for k, v in counts.items())
        ex_part = f" · 篩選估價合計 ≈ {total_ex:.1f} Ex" if total_ex >= 0.5 else ""
        if total_all == 0:
            self._cat_summary_lbl.setText(
                "📚 倉存總覽尚無紀錄：請切回「掃描與自動分類」執行 Dry-Run 清點，或點右上「🔄 唯讀掃描目前來源頁入庫」。"
            )
        else:
            self._cat_summary_lbl.setText(
                f"📚 顯示 {len(filtered)} / {total_all} 件（{dist}）{ex_part}"
            )
        self._tabs.setTabText(1, f"📚 倉存總覽與檢索 ({total_all})")

    def _on_catalog_item_changed(self, item: QTableWidgetItem) -> None:
        if self._cat_populating or item.column() != 0:
            return
        entry = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(entry, CatalogEntry):
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_entry_ids.add(id(entry))
        else:
            self._checked_entry_ids.discard(id(entry))
        self._update_pick_button_label()

    def _select_all_catalog_filtered(self) -> None:
        self._cat_populating = True
        try:
            for r in range(self._cat_table.rowCount()):
                it = self._cat_table.item(r, 0)
                if it is None:
                    continue
                entry = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(entry, CatalogEntry):
                    self._checked_entry_ids.add(id(entry))
                it.setCheckState(Qt.CheckState.Checked)
        finally:
            self._cat_populating = False
        self._update_pick_button_label()

    def _clear_catalog_selection(self) -> None:
        self._checked_entry_ids.clear()
        self._cat_populating = True
        try:
            for r in range(self._cat_table.rowCount()):
                it = self._cat_table.item(r, 0)
                if it is not None:
                    it.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self._cat_populating = False
        self._update_pick_button_label()

    def _collect_pick_targets(self) -> list[CatalogEntry]:
        """優先回傳勾選方塊的物品；若未勾選任何方塊則改取目前反白選取列。"""
        checked = [e for e in self._catalog.entries if id(e) in self._checked_entry_ids]
        if checked:
            return checked
        selected_rows = sorted({idx.row() for idx in self._cat_table.selectedIndexes()})
        out: list[CatalogEntry] = []
        for r in selected_rows:
            it = self._cat_table.item(r, 0)
            if it is not None:
                entry = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(entry, CatalogEntry):
                    out.append(entry)
        return out

    def _update_pick_button_label(self) -> None:
        cnt = len(self._checked_entry_ids)
        self._pick_btn.setText(f"🎯 反向提取勾選物品至背包 ({cnt})")

    def _on_pick_selected_clicked(self) -> None:
        if self.is_running or self._countdown_timer.isActive() or self._pick_countdown_timer.isActive():
            return
        targets = self._collect_pick_targets()
        if not targets:
            self._cat_detail_lbl.setText("請先勾選左側方塊（或反白選取）想從倉庫挑出的物品。")
            return
        if len(targets) > 12 and not self._pick_dry_cb.isChecked():
            ans = QMessageBox.question(
                self,
                "確認反向挑貨數量",
                f"您勾選了 {len(targets)} 件物品準備取出至背包（12×5 背包放滿時會自動安全停手）。確定要開始嗎？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self._pending_pick_targets = targets
        self._set_running_ui(True)
        mode_txt = "定位試跑" if self._pick_dry_cb.isChecked() else "反向取出"
        self._cat_detail_lbl.setText(
            f"⏳ 2 秒後開始{mode_txt} {len(targets)} 件物品，請立即切回 POE2 倉庫畫面並雙手放開滑鼠…（F12 或晃鼠可急停）"
        )
        self._pick_countdown_timer.start(2000)

    def _launch_picker_thread(self) -> None:
        targets = list(self._pending_pick_targets)
        self._pending_pick_targets.clear()
        if not targets:
            self._set_running_ui(False)
            return

        self._stop_evt.clear()
        app_cfg = self._profiles.get_app_settings()
        cfg = StashPickerConfig(
            grid_key=str(self._grid_combo.currentData() or "stash_24x24"),
            dry_run=self._pick_dry_cb.isChecked(),
            human_mode=self._human_mode_cb.isChecked(),
            enable_health_check=self._health_cb.isChecked(),
            use_ocr_tabs=self._ocr_cb.isChecked(),
            capture_target=str(app_cfg.get("capture_monitor", "auto") or "auto"),
            game_window_keyword=str(
                app_cfg.get("game_window_keyword", "Path of Exile") or "Path of Exile"
            ),
        )
        self._set_exclusive_pause(True)
        bot = StashPickerBot(
            config=cfg,
            targets=targets,
            catalog=self._catalog,
            stop_event=self._stop_evt,
            on_status=lambda m: self._dispatcher.post(lambda msg=m: self._on_picker_status(msg)),
            on_item_result=lambda res: self._dispatcher.post(
                lambda r=res: self._on_picker_item_result(r)
            ),
        )

        def _worker() -> None:
            rep = bot.run()
            self._dispatcher.post(lambda r=rep: self._on_picker_finished(r))

        self._pick_thread = threading.Thread(
            target=_worker, daemon=True, name="StashPickerBot"
        )
        self._pick_thread.start()

    def _on_picker_status(self, msg: str) -> None:
        self._cat_detail_lbl.setText(msg)
        self._on_bot_status(msg)

    def _on_picker_item_result(self, res: PickedItemResult) -> None:
        if res.status == "picked":
            self._checked_entry_ids.discard(id(res.entry))

    def _on_picker_finished(self, report: StashPickReport) -> None:
        self._set_exclusive_pause(False)
        self._set_running_ui(False)
        self.refresh_catalog_view()
        if report.aborted_reason:
            self._cat_detail_lbl.setText(f"⚠ 反向挑貨已中止：{report.aborted_reason}")
            return
        if self._pick_dry_cb.isChecked():
            self._cat_detail_lbl.setText(
                f"👁 定位試跑完成：找到 {report.located_dry}/{report.requested} 件"
                + (f" · 未找到 {report.not_found} 件" if report.not_found else "")
            )
        else:
            self._cat_detail_lbl.setText(
                f"✅ 反向挑貨完成：已取出 {report.picked}/{report.requested} 件至背包（+{report.inv_cells_gained} 格）"
                + (f" · 未找到 {report.not_found} 件" if report.not_found else "")
                + (f" · 背包滿略過 {report.inv_full_skipped} 件" if report.inv_full_skipped else "")
            )

    # ── 背景低速 Trade2 查價佇列（方案 3） ───────────────────────────

    def _collect_trade_queue_targets(self) -> tuple[list[CatalogEntry], dict[int, str]]:
        """
        回傳 (待查價清單, sample_sources對照表)：
          - 有勾選 → 查勾選件（sample_source='manual'）
          - 否則優先查 Temp2 或全倉 S/A 高潛力件（'potential'），
            若勾選「🎲 20%抽查低分件」則自動穿插 B/C 抽查樣本（'explore_low'）防漏網之魚！
        """
        checked = [e for e in self._catalog.entries if id(e) in self._checked_entry_ids]
        if checked:
            return checked, {id(e): "manual" for e in checked}

        t2_unpriced = [
            e for e in self._catalog.entries if e.tab.lower() == "temp2" and not e.trade_checked_at
        ]
        if t2_unpriced:
            primary = t2_unpriced
        else:
            t2_all = [e for e in self._catalog.entries if e.tab.lower() == "temp2"]
            if t2_all:
                primary = t2_all
            else:
                pot_unpriced = [
                    e
                    for e in self._catalog.entries
                    if e.appraisal_action == "高潛力待查價" and not e.trade_checked_at
                ]
                if pot_unpriced:
                    primary = sorted(pot_unpriced, key=lambda x: x.appraisal_score, reverse=True)
                else:
                    primary = sorted(
                        [e for e in self._catalog.entries if e.appraisal_action == "高潛力待查價"],
                        key=lambda x: x.appraisal_score,
                        reverse=True,
                    )

        sources: dict[int, str] = {id(e): "potential" for e in primary}
        if not primary or not self._explore_low_cb.isChecked():
            return primary, sources

        explore = select_low_score_exploration_samples(
            self._catalog.entries, primary, ratio=0.20, max_samples=8
        )
        for e in explore:
            sources[id(e)] = "explore_low"

        # 穿插混合（每 4 件高潛力穿插 1 件低分抽查），不用等整個佇列跑完才驗到低分樣本
        merged: list[CatalogEntry] = []
        exp_iter = iter(explore)
        for idx, item in enumerate(primary, start=1):
            merged.append(item)
            if idx % 4 == 0:
                nxt = next(exp_iter, None)
                if nxt is not None:
                    merged.append(nxt)
        merged.extend(list(exp_iter))
        return merged, sources

    def _on_start_bg_trade_pricing(self) -> None:
        if self._trade_queue.is_running:
            return
        targets, sources = self._collect_trade_queue_targets()
        if not targets:
            self._trade_q_lbl.setText(
                "🌐 目前沒有待查價的 Temp2 或高潛力（S/A 級）物品；可先掃描倉庫或手動勾選想查的物品。"
            )
            return
        if self._trade_queue.start(targets, sample_sources=sources):
            self._trade_q_btn.setEnabled(False)
            self._trade_stop_btn.setEnabled(True)

    def _hot_reload_appraisal_rules(self) -> None:
        cfg = reload_active_appraisal_config(ensure_file=True)
        self._catalog.refresh_all_appraisals(cfg, persist=True)
        self.refresh_catalog_view()
        self._trade_q_lbl.setText(
            f"🔄 已熱重載評分權重（自訂詞 {len(cfg.custom_mod_bonuses)} 條 · S≥{cfg.grade_s_min} / A≥{cfg.grade_a_min}）並重算全倉 {len(self._catalog.entries)} 件！"
        )
        self._trade_q_lbl.setStyleSheet("color: #4ADE80; font-size: 12px;")

    def _open_appraisal_rules_file(self) -> None:
        load_appraisal_config(ensure_file=True)
        path = appraisal_rules_path()
        try:
            if sys.platform == "win32":
                os.startfile(str(path))  # type: ignore[attr-defined]
            else:
                webbrowser.open(path.as_uri())
            self._trade_q_lbl.setText(
                f"📝 已開啟 {path}；修改儲存後點「🔄 熱重載評分」立即套用至全倉！"
            )
        except Exception as exc:
            self._trade_q_lbl.setText(f"⚠ 無法自動開啟檔案（路徑：{path}）：{exc}")

    def _export_calibration_report(self) -> None:
        analysis = analyze_trade_price_history()
        md = format_calibration_report_markdown(analysis)
        out_dir = Path(app_base_dir()) / "logs" / "stash_runs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"appraisal_calibration_{time.strftime('%Y%m%d_%H%M%S', time.localtime())}.md"
        out_path.write_text(md, encoding="utf-8")
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(md)
        self._trade_q_lbl.setText(
            f"📊 已匯出並複製校準報告（有效樣本 {analysis['total_valid']} 筆 · "
            f"漏網之魚 {len(analysis['false_negatives'])} 件 · 虛高 {len(analysis['false_positives'])} 件）→ {out_path.name}"
        )
        self._trade_q_lbl.setStyleSheet("color: #93C5FD; font-size: 12px;")

    def _on_stop_bg_trade_pricing(self) -> None:
        if self._trade_queue.is_running:
            self._trade_queue.stop()
            self._trade_q_lbl.setText("⏳ 正在安全停止背景 Trade2 查價佇列…")

    def _on_trade_progress(self, _done: int, _total: int, msg: str) -> None:
        self._trade_q_lbl.setText(msg)
        self._trade_q_lbl.setStyleSheet("color: #93C5FD; font-size: 12px;")

    def _on_trade_item_priced(self, entry: CatalogEntry, res: TradePriceResult) -> None:
        self._apply_catalog_filter()
        if res.ok:
            self._cat_detail_lbl.setText(
                f"🌐 [{entry.tab.upper()}] {entry.display_title} → Trade2：{res.display_text}"
            )

    def _on_trade_finished(self, succeeded: int, total: int, aborted: bool) -> None:
        self._trade_q_btn.setEnabled(True)
        self._trade_stop_btn.setEnabled(False)
        self._apply_catalog_filter()
        if aborted:
            self._trade_q_lbl.setText(f"⏹ 背景 Trade2 查價已手動停止（已完成 {succeeded}/{total} 件）。")
            self._trade_q_lbl.setStyleSheet("color: #FBBF24; font-size: 12px;")
        else:
            self._trade_q_lbl.setText(
                f"✅ 背景 Trade2 查價完成：成功查詢 {succeeded}/{total} 件並已寫入倉存總覽！"
            )
            self._trade_q_lbl.setStyleSheet("color: #4ADE80; font-size: 12px;")

    def _on_open_selected_trade_url(self) -> None:
        row = self._cat_table.currentRow()
        if row < 0:
            return
        it = self._cat_table.item(row, 0)
        if it is None:
            return
        entry = it.data(Qt.ItemDataRole.UserRole)
        if isinstance(entry, CatalogEntry) and entry.trade_url:
            webbrowser.open(entry.trade_url)

    def _on_catalog_row_selected(self) -> None:
        row = self._cat_table.currentRow()
        if row < 0:
            self._open_trade_url_btn.setEnabled(False)
            return
        it = self._cat_table.item(row, 0)
        if it is None:
            self._open_trade_url_btn.setEnabled(False)
            return
        entry = it.data(Qt.ItemDataRole.UserRole)
        if not isinstance(entry, CatalogEntry):
            self._open_trade_url_btn.setEnabled(False)
            return
        self._open_trade_url_btn.setEnabled(bool(entry.trade_url))
        mods_str = " ｜ ".join(entry.mods) if entry.mods else "（無詞綴）"
        pos = f"({entry.col},{entry.row})" if entry.col >= 0 and entry.row >= 0 else "搬運歸檔"
        reason_str = (
            f" · 評分：{entry.appraisal_grade}({entry.appraisal_score}) {entry.appraisal_action}"
            + (f" [{' / '.join(entry.appraisal_reasons[:3])}]" if entry.appraisal_reasons else "")
        )
        trade_str = f" · Trade2：{entry.trade_price_text}" if entry.trade_price_text else ""
        self._cat_detail_lbl.setText(
            f"[{entry.tab.upper()} {pos}] {entry.display_title} (ilvl {entry.item_level or '—'}){reason_str}{trade_str} — {mods_str}"
        )

    def _reset_catalog_filters(self) -> None:
        self._cat_kw_edit.clear()
        self._cat_tab_combo.setCurrentIndex(0)
        self._cat_group_combo.setCurrentIndex(0)
        self._cat_rar_combo.setCurrentIndex(0)
        self._cat_grade_combo.setCurrentIndex(0)
        self._cat_action_combo.setCurrentIndex(0)
        self._cat_ilvl_spin.setValue(0)
        self._cat_ex_spin.setValue(0.0)

    def _reload_catalog_from_disk(self) -> None:
        self._catalog.load()
        self.refresh_catalog_view()

    def _on_readonly_scan_into_catalog(self) -> None:
        if self.is_running or self._countdown_timer.isActive():
            return
        self._force_dry_run_once = True
        self._tabs.setCurrentIndex(0)
        self._clear_table()
        self._set_running_ui(True)
        self._set_status(
            f"⏳ 2 秒後唯讀掃描 [{self._src_tab_combo.currentText()}] 並更新倉存總覽，請切回 POE2 倉庫畫面…",
            "#F3D18E",
        )
        self._countdown_timer.start(2000)

    def _copy_catalog_filtered(self) -> None:
        if not self._catalog_filtered:
            self._cat_detail_lbl.setText("目前篩選結果為空，無可複製內容。")
            return
        md = self._catalog.export_markdown(self._catalog_filtered)
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(md)
        self._cat_detail_lbl.setText(
            f"📋 已複製 {len(self._catalog_filtered)} 筆倉存篩選清單至剪貼簿！"
        )

    def _export_catalog_filtered(self) -> None:
        if not self._catalog_filtered:
            self._cat_detail_lbl.setText("目前篩選結果為空，無可匯出內容。")
            return
        out_dir = Path(app_base_dir()) / "logs" / "stash_runs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"stash_catalog_{time.strftime('%Y%m%d_%H%M%S', time.localtime())}.md"
        out_path.write_text(
            self._catalog.export_markdown(self._catalog_filtered), encoding="utf-8"
        )
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(str(out_path))
        self._cat_detail_lbl.setText(f"💾 已匯出至 {out_path}（路徑已複製）")

    def _clear_catalog_prompt(self) -> None:
        if not self._catalog.entries:
            return
        ans = QMessageBox.question(
            self,
            "清空倉存紀錄",
            f"確定要清空本機記錄的 {len(self._catalog.entries)} 件倉存總覽資料嗎？（不會動到遊戲內任何物品）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._catalog.clear_all()
            self.refresh_catalog_view()

    # ── 規則 CRUD ─────────────────────────────────────────────────────

    def _refresh_rule_table(self, select_row: int = -1) -> None:
        self._rule_tbl.setRowCount(0)
        for i, rule in enumerate(self._rules):
            self._rule_tbl.insertRow(i)
            idx_it = QTableWidgetItem(f"#{i + 1}" if rule.enabled else f"({i + 1})")
            idx_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            name_it = QTableWidgetItem(rule.name if rule.enabled else f"[停用] {rule.name}")
            cond_it = QTableWidgetItem(summarize_rule_conditions(rule))
            tab_it = QTableWidgetItem(rule.target_tab.upper())
            tab_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            fg = QColor("#E2E8F0") if rule.enabled else QColor("#64748B")
            for ci, it in enumerate((idx_it, name_it, cond_it, tab_it)):
                it.setForeground(QColor("#F3D18E") if (ci == 3 and rule.enabled) else fg)
                self._rule_tbl.setItem(i, ci, it)
        if 0 <= select_row < len(self._rules):
            self._rule_tbl.selectRow(select_row)

    def _selected_rule_index(self) -> int:
        row = self._rule_tbl.currentRow()
        return row if 0 <= row < len(self._rules) else -1

    def _add_rule(self) -> None:
        dlg = StashRuleEditorDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._rules.append(dlg.build_rule())
            self._refresh_rule_table(len(self._rules) - 1)
            self._save_settings()

    def _edit_selected_rule(self) -> None:
        idx = self._selected_rule_index()
        if idx < 0:
            return
        dlg = StashRuleEditorDialog(self._rules[idx], parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._rules[idx] = dlg.build_rule()
            self._refresh_rule_table(idx)
            self._save_settings()

    def _move_selected_rule(self, delta: int) -> None:
        idx = self._selected_rule_index()
        nxt = idx + delta
        if idx < 0 or not (0 <= nxt < len(self._rules)):
            return
        self._rules[idx], self._rules[nxt] = self._rules[nxt], self._rules[idx]
        self._refresh_rule_table(nxt)
        self._save_settings()

    def _toggle_selected_rule(self) -> None:
        idx = self._selected_rule_index()
        if idx < 0:
            return
        self._rules[idx].enabled = not self._rules[idx].enabled
        self._refresh_rule_table(idx)
        self._save_settings()

    def _delete_selected_rule(self) -> None:
        idx = self._selected_rule_index()
        if idx < 0:
            return
        self._rules.pop(idx)
        self._refresh_rule_table(min(idx, len(self._rules) - 1))
        self._save_settings()

    def _read_plan_a_params_from_ui(self) -> PlanAParams:
        kws = [
            x.strip()
            for x in self._p_white_kw.text().replace("、", ",").split(",")
            if x.strip()
        ]
        return PlanAParams(
            white_min_ilvl=int(self._p_white_ilvl.value()),
            white_base_keywords=kws,
            high_ilvl_threshold=int(self._p_high_ilvl.value()),
            jewelry_min_ilvl=int(self._p_jew_ilvl.value()),
            high_value_ex=float(self._p_high_ex.value()),
            enable_temp2_staging=self._p_temp2_cb.isChecked(),
            potential_min_score=int(self._p_pot_score.value()),
        )

    def _write_plan_a_params_to_ui(self, params: PlanAParams) -> None:
        self._p_white_ilvl.setValue(params.white_min_ilvl)
        self._p_high_ilvl.setValue(params.high_ilvl_threshold)
        self._p_jew_ilvl.setValue(params.jewelry_min_ilvl)
        self._p_high_ex.setValue(params.high_value_ex)
        self._p_white_kw.setText(", ".join(params.white_base_keywords))
        self._p_temp2_cb.setChecked(bool(params.enable_temp2_staging))
        self._p_pot_score.setValue(max(20, int(params.potential_min_score or 48)))

    def _apply_plan_a_params(self) -> None:
        self._plan_a_params = self._read_plan_a_params_from_ui()
        self._rules = build_plan_a_rules(self._plan_a_params)
        self._refresh_rule_table(0)
        self._save_settings()
        parts = [
            f"白底 ilvl≥{self._plan_a_params.white_min_ilvl}"
            if self._plan_a_params.white_min_ilvl > 0
            else "白底不限物等",
            f"非白高物等≥{self._plan_a_params.high_ilvl_threshold}"
            if self._plan_a_params.high_ilvl_threshold > 0
            else "高物等關閉",
            f"飾品≥{self._plan_a_params.jewelry_min_ilvl}",
        ]
        if self._plan_a_params.enable_temp2_staging:
            parts.insert(0, f"Temp2潛力≥{self._plan_a_params.potential_min_score}分")
        if self._plan_a_params.high_value_ex > 0:
            parts.insert(0, f"高市價≥{self._plan_a_params.high_value_ex:g}Ex")
        if self._plan_a_params.white_base_keywords:
            parts.append(f"白底關鍵字:{len(self._plan_a_params.white_base_keywords)}項")
        self._set_status(f"✓ 已套用快速分類參數並更新規則表（{' · '.join(parts)}）。", "#4ADE80")

    def _apply_plan_b_5tab_preset(self) -> None:
        self._plan_a_params = default_plan_b_5tab_params()
        self._write_plan_a_params_to_ui(self._plan_a_params)
        self._rules = build_plan_a_rules(self._plan_a_params)
        self._refresh_rule_table(0)
        self._save_settings()
        self._set_status(
            "🌟 已套用 5 頁智慧模式：Temp2 高潛力待查價(≥48分) · Temp3 81+白底/做裝胚 · Temp4 珠寶 · Temp5 飾品 · Temp6 拆解回收。",
            "#4ADE80",
        )

    def _reset_plan_a(self) -> None:
        self._plan_a_params = PlanAParams()
        self._write_plan_a_params_to_ui(self._plan_a_params)
        self._rules = build_plan_a_rules(self._plan_a_params)
        self._refresh_rule_table(0)
        self._save_settings()
        self._set_status(
            "✓ 已重置為方案 A 預設參數與規則（Temp3 白底/高物等79 · Temp4 珠寶 · Temp5 飾品65 · Temp6 拆解回收）。",
            "#4ADE80",
        )

    # ── 設定載入／儲存與熱鍵 ──────────────────────────────────────────

    def reload_ui_from_profile(self) -> None:
        self._loading = True
        try:
            cfg = self._profiles.get_stash_sorter_settings()
            for combo, val in (
                (self._src_tab_combo, str(cfg.get("source_tab", "temp1"))),
                (self._grid_combo, str(cfg.get("source_grid_key", "stash_24x24"))),
                (self._fallback_combo, str(cfg.get("fallback_target_tab", "keep"))),
            ):
                i = combo.findData(val)
                if i >= 0:
                    combo.setCurrentIndex(i)
            self._dry_run_cb.setChecked(bool(cfg.get("dry_run", True)))
            self._click_src_cb.setChecked(bool(cfg.get("click_source_tab_first", True)))
            self._human_mode_cb.setChecked(bool(cfg.get("human_mode", True)))
            self._verify_cb.setChecked(bool(cfg.get("verify_placements", True)))
            self._health_cb.setChecked(bool(cfg.get("enable_health_check", True)))
            self._ocr_cb.setChecked(bool(cfg.get("use_ocr_tabs", True)))

            self._plan_a_params = PlanAParams.from_dict(cfg.get("plan_a_params") or {})
            self._write_plan_a_params_to_ui(self._plan_a_params)

            raw_rules = cfg.get("rules") or []
            if isinstance(raw_rules, list) and raw_rules:
                self._rules = [
                    StashSortRule.from_dict(r) for r in raw_rules if isinstance(r, dict)
                ]
            else:
                self._rules = build_plan_a_rules(self._plan_a_params)
            self._refresh_rule_table()

            raw_hk = str(cfg.get("stash_sorter_hotkey", "") or "").strip()
            self._hotkey_str = (normalize_hotkey_spec(raw_hk) or raw_hk.lower()) if raw_hk else ""
            self._hk_btn.setText(
                f"[{format_hotkey_display(self._hotkey_str)}]" if self._hotkey_str else "未設定"
            )
            self._register_hotkey()
        finally:
            self._loading = False

    def _on_ui_changed(self) -> None:
        if not self._loading:
            self._save_settings()

    def _save_settings(self) -> None:
        cfg = {
            "source_tab": str(self._src_tab_combo.currentData() or "temp1"),
            "source_grid_key": str(self._grid_combo.currentData() or "stash_24x24"),
            "dry_run": self._dry_run_cb.isChecked(),
            "click_source_tab_first": self._click_src_cb.isChecked(),
            "human_mode": self._human_mode_cb.isChecked(),
            "verify_placements": self._verify_cb.isChecked(),
            "enable_health_check": self._health_cb.isChecked(),
            "use_ocr_tabs": self._ocr_cb.isChecked(),
            "fallback_target_tab": str(self._fallback_combo.currentData() or "keep"),
            "stash_sorter_hotkey": self._hotkey_str,
            "plan_a_params": self._plan_a_params.to_dict(),
            "rules": [r.to_dict() for r in self._rules],
        }
        self._profiles.set_stash_sorter_settings(cfg, persist=True)

    def _start_hk_capture(self) -> None:
        if self._hk_session is not None:
            self._hk_session.cancel()
            self._hk_session = None
        self._hk_btn.setText("請按鍵…")

        def _on_captured(spec: str) -> None:
            self._dispatcher.post(lambda s=spec: self._apply_captured_hotkey(s))

        def _on_cancel() -> None:
            self._dispatcher.post(
                lambda: self._hk_btn.setText(
                    f"[{format_hotkey_display(self._hotkey_str)}]"
                    if self._hotkey_str
                    else "未設定"
                )
            )

        self._hk_session = KeyboardCaptureSession(
            on_captured=_on_captured,
            on_cancelled=_on_cancel,
        )
        self._hk_session.start()

    def _apply_captured_hotkey(self, spec: str) -> None:
        self._hk_session = None
        norm = normalize_hotkey_spec(spec) or spec.lower()
        self._hotkey_str = norm
        self._hk_btn.setText(f"[{format_hotkey_display(norm)}]")
        self._save_settings()
        self._register_hotkey()
        if self._on_hotkey_changed is not None:
            self._on_hotkey_changed()
        cross = [
            (a, b, sp)
            for a, b, sp in find_hotkey_conflicts(self._profiles)
            if "stash_sorter" in (a, b)
        ]
        if cross:
            others = ", ".join(b if a == "stash_sorter" else a for a, b, _ in cross)
            QMessageBox.warning(
                self,
                "熱鍵衝突提醒",
                f"倉庫分類快捷鍵 [{format_hotkey_display(norm)}] 與以下功能重複：{others}",
            )

    def _clear_hotkey(self) -> None:
        self._hotkey_str = ""
        self._hk_btn.setText("未設定")
        self._save_settings()
        self._register_hotkey()
        if self._on_hotkey_changed is not None:
            self._on_hotkey_changed()

    # ── 啟動與執行 ────────────────────────────────────────────────────

    def _on_start_clicked(self) -> None:
        if self.is_running or self._countdown_timer.isActive():
            return
        self._force_dry_run_once = False
        self._clear_table()
        self._set_running_ui(True)
        self._set_status(
            "⏳ 2 秒後開始掃描，請立即切回 POE2 倉庫畫面並雙手放開滑鼠…（F12 或晃鼠可急停）",
            "#F3D18E",
        )
        self._countdown_timer.start(2000)

    def _launch_bot_thread(self) -> None:
        self._stop_evt.clear()
        self._price_db.load_cache()
        app_cfg = self._profiles.get_app_settings()
        eff_dry_run = self._dry_run_cb.isChecked() or self._force_dry_run_once
        self._force_dry_run_once = False

        cfg = StashSorterConfig(
            source_tab=str(self._src_tab_combo.currentData() or "temp1"),
            source_grid_key=str(self._grid_combo.currentData() or "stash_24x24"),
            dry_run=eff_dry_run,
            click_source_tab_first=self._click_src_cb.isChecked(),
            human_mode=self._human_mode_cb.isChecked(),
            verify_placements=self._verify_cb.isChecked(),
            enable_health_check=self._health_cb.isChecked(),
            use_ocr_tabs=self._ocr_cb.isChecked(),
            fallback_target_tab=str(self._fallback_combo.currentData() or "keep"),
            rules=[StashSortRule.from_dict(r.to_dict()) for r in self._rules],
            capture_target=str(app_cfg.get("capture_monitor", "auto") or "auto"),
            game_window_keyword=str(
                app_cfg.get("game_window_keyword", "Path of Exile") or "Path of Exile"
            ),
        )

        self._set_exclusive_pause(True)
        bot = StashSorterBot(
            config=cfg,
            price_db=self._price_db,
            catalog=self._catalog,
            stop_event=self._stop_evt,
            on_status=lambda m: self._dispatcher.post(lambda msg=m: self._on_bot_status(msg)),
            on_item_scanned=lambda rec: self._dispatcher.post(
                lambda r=rec: self._append_record(r)
            ),
            on_item_updated=lambda rec: self._dispatcher.post(
                lambda r=rec: self._update_record(r)
            ),
        )

        def _worker() -> None:
            rep = bot.run()
            self._dispatcher.post(lambda r=rep, dr=eff_dry_run: self._on_bot_finished(r, dr))

        self._bot_thread = threading.Thread(target=_worker, daemon=True, name="StashSorterBot")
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
        if msg.startswith(("🩺", "✅ 後置查驗", "⚠ 後置查驗")):
            color = "#4ADE80" if msg.startswith("✅") else ("#FBBF24" if msg.startswith("⚠") else "#93C5FD")
            self._set_audit_banner(msg, color)
        self._set_status(msg, "#CBD5E1")

    def _on_bot_finished(self, report: StashSortReport, was_dry_run: bool = False) -> None:
        self._last_report = report
        self._set_exclusive_pause(False)
        self._set_running_ui(False)
        self.refresh_catalog_view()

        if report.post_audit is not None:
            self._set_audit_banner(
                report.post_audit.summary,
                "#4ADE80" if report.post_audit.ok else "#FBBF24",
            )
        elif report.pre_health is not None:
            self._set_audit_banner(
                report.pre_health.format_summary("前置健檢"),
                "#4ADE80" if report.pre_health.ok else "#FBBF24",
            )

        if report.aborted_reason:
            self._run_trace.append(f"[END] 中止：{report.aborted_reason}")
            self._set_status(f"⚠ 已中止：{report.aborted_reason}", "#FBBF24")
            return
        dist = " · ".join(f"{k.upper()}:{v}" for k, v in sorted(report.tab_counts.items()))
        if was_dry_run:
            summary = f"✓ 試跑清點結束：共 {report.items_found} 件（{dist or '無物品'}），已同步至倉存總覽。"
        else:
            summary = (
                f"✓ 倉庫分類結束：清點 {report.items_found} 件 · 成功搬運 {report.items_moved} 件 · "
                f"留原頁 {report.items_kept} 件（{dist}），已同步至倉存總覽。"
            )
        self._run_trace.append(f"[END] {summary}")
        self._set_status(summary, "#4ADE80")

    def _set_running_ui(self, running: bool) -> None:
        self._run_btn.setEnabled(not running)
        self._stop_btn.setEnabled(running)
        self._health_btn.setEnabled(not running)
        self._pick_btn.setEnabled(not running)

    def _set_status(self, text: str, color: str) -> None:
        self._status_lbl.setText(text)
        self._status_lbl.setStyleSheet(f"color: {color}; font-size: 12px;")

    def _clear_table(self) -> None:
        self._table.setRowCount(0)
        self._last_records.clear()
        self._record_row_map.clear()
        self._last_report = None
        self._run_trace.clear()

    def _append_record(self, rec: StashScannedItem) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)
        self._last_records.append(rec)
        self._record_row_map[id(rec)] = row
        self._render_row(row, rec)
        self._table.scrollToBottom()

    def _update_record(self, rec: StashScannedItem) -> None:
        row = self._record_row_map.get(id(rec))
        if row is not None and 0 <= row < self._table.rowCount():
            self._render_row(row, rec)

    def _render_row(self, row: int, rec: StashScannedItem) -> None:
        badge_txt, color_hex = _STATUS_BADGE.get(rec.status, ("—", "#94A0B8"))
        title = rec.item.display_title
        if rec.item.quality > 0:
            title += f" (+{rec.item.quality}%)"
        if rec.sockets > 0:
            title += f" [{rec.sockets}洞]"
        if rec.price_exalted >= 0.5:
            title += f" ≈{rec.price_exalted:.1f}Ex"
        vals = [
            f"({rec.col},{rec.row})",
            rec.item.item_class,
            _RARITY_LABELS.get(rec.item.rarity, rec.item.rarity),
            str(rec.item.item_level or "—"),
            title,
            rec.matched_rule,
            rec.target_tab.upper(),
            badge_txt,
        ]
        fg = QColor(color_hex)
        for col_i, txt in enumerate(vals):
            it = QTableWidgetItem(txt)
            if col_i in (0, 1, 2, 3, 6, 7):
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if col_i == 6:
                it.setForeground(QColor("#F3D18E"))
            elif col_i in (4, 7):
                it.setForeground(fg)
            self._table.setItem(row, col_i, it)

    # ── Output List 複製／匯出 ────────────────────────────────────────

    def format_output_list(self) -> str:
        now_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
        dry_txt = "Dry-Run 預覽" if self._dry_run_cb.isChecked() else "實戰搬運"
        lines: list[str] = [
            f"=== Auto_POE2 倉庫清點與分類結果 ({now_str}) ===",
            f"來源：{self._src_tab_combo.currentText()} ({self._grid_combo.currentText()}) | {dry_txt}",
        ]
        if self._last_report is not None:
            r = self._last_report
            dist = " · ".join(f"{k.upper()}:{v}" for k, v in sorted(r.tab_counts.items()))
            lines.append(
                f"總結：清點 {r.items_found} 件 · 搬運 {r.items_moved} 件 · 留原頁 {r.items_kept} 件 · "
                f"失敗 {r.items_failed} 件 ({dist})"
            )
            if r.pre_health is not None:
                lines.append(r.pre_health.format_summary("前置健檢"))
            if r.post_audit is not None:
                lines.append(r.post_audit.summary)
        lines.append("")
        lines.append("| 格 | 種類 | 稀有度 | 物等 | 物品名稱 | 命中規則 | 去向 | 狀態 |")
        lines.append("|---|---|---|---:|---|---|---|---|")
        for rec in self._last_records:
            badge = _STATUS_BADGE.get(rec.status, ("—", ""))[0]
            lines.append(
                f"| ({rec.col},{rec.row}) | {rec.item.item_class} | "
                f"{_RARITY_LABELS.get(rec.item.rarity, rec.item.rarity)} | {rec.item.item_level} | "
                f"{rec.item.display_title} | {rec.matched_rule} | {rec.target_tab.upper()} | {badge} |"
            )
        if self._run_trace:
            lines.append("")
            lines.append("--- 執行步驟時間軸 ---")
            lines.extend(self._run_trace)
        return "\n".join(lines) + "\n"

    def _copy_output_list(self) -> None:
        if not self._last_records and not self._run_trace:
            self._set_status("目前清單為空，請先執行一次清點後再複製。", "#94A0B8")
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.format_output_list())
        self._set_status(
            f"📋 已複製倉庫清點結果（{len(self._last_records)} 筆物品）至剪貼簿！",
            "#4ADE80",
        )

    def _export_output_list(self) -> None:
        if not self._last_records and not self._run_trace:
            self._set_status("目前清單為空，請先執行一次清點後再匯出。", "#94A0B8")
            return
        out_dir = Path(app_base_dir()) / "logs" / "stash_runs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"stash_{time.strftime('%Y%m%d_%H%M%S', time.localtime())}.txt"
        out_path.write_text(self.format_output_list(), encoding="utf-8")
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(str(out_path))
        self._set_status(f"💾 已匯出至 {out_path}（路徑已複製到剪貼簿）", "#4ADE80")
