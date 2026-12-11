"""
ui/waystone_page.py
PySide6 Qt6 換界石自動製作與分類（Beta · 5 階段全自動流水線／評分分區／混沌預兆／點位校準）。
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
    WAYSTONE_CATEGORY_LABELS,
    WAYSTONE_GRID_SPECS,
    WAYSTONE_MODE_LABELS,
    WaystoneBot,
    WaystoneBotConfig,
    WaystoneRecord,
    WaystoneRunReport,
)
from core.grid_layout import STASH_DROPDOWN_TABS_1080
from core.hotkey_capture import KeyboardCaptureSession
from core.hotkey_manager import HotkeyManager
from core.hotkey_spec import format_hotkey_display, normalize_hotkey_spec
from core.hotkey_validator import find_hotkey_conflicts
from core.poe2_mod_db import Poe2ModDatabase
from core.profile_manager import ProfileManager
from core.waystone_scoring import (
    WAYSTONE_CHAOS_OMENS,
    WaystoneScoringProfile,
    default_waystone_scoring_profiles,
)
from ui.qt_utils import (
    MainThreadDispatcher,
    make_card,
    make_label,
    set_button_variant,
)
from ui.stash_calib_dialog import StashTabCalibDialog
from ui.waystone_score_dialog import WaystoneScoreDialog

_CAT_COLORS: dict[str, str] = {
    "farm_juice": "#4ADE80",
    "ready_vaal": "#C084FC",
    "safe_normal": "#38BDF8",
    "needs_craft": "#FBBF24",
    "danger": "#F87171",
    "low_tier": "#64748B",
}


class WaystonePage(QWidget):
    """換界石全自動製作流水線、多套評分配置與 WayStones 資料夾自動分類頁。"""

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
        self._mod_db = Poe2ModDatabase()
        self._mod_db.load_cache()

        self._scoring_profiles: list[WaystoneScoringProfile] = default_waystone_scoring_profiles()
        self._active_scoring_name: str = self._scoring_profiles[0].name
        self._stash_tabs_1080: dict[str, tuple[int, int]] = dict(STASH_DROPDOWN_TABS_1080)
        self._omen_cbs: dict[str, QCheckBox] = {}
        self._prev_mode: str = "pipeline_simple"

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
            self._set_status("已取消換界石作業倒數。", "#94A0B8")
        if self.is_running:
            self._stop_evt.set()
            self._set_status("正在中止換界石流水線…", "#FBBF24")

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

    def _active_scoring_profile(self) -> WaystoneScoringProfile:
        for p in self._scoring_profiles:
            if p.name == self._active_scoring_name:
                return p
        return self._scoring_profiles[0]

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
        tcol.addWidget(make_label("換界石全自動製作與分類流水線（Beta · 鍵鼠）", "h1"))
        tcol.addWidget(
            make_label(
                "地圖倉取未腐化 T15 → 通貨倉 Shift 連點滿 6 詞（高級開混沌預兆）→ 瓦爾 → 評分 → Ctrl+Shift+左鍵分頁歸入 WayStones 資料夾",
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

        # ── 左卡：作業模式、流水線數量、預兆與倉庫頁點位 ──────────────────
        left_card = make_card("true")
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(16, 14, 16, 14)
        ll.setSpacing(10)

        lhdr = QHBoxLayout()
        lhdr.addWidget(make_label("🗺 流水線製作模式與混沌預兆", "h2"))
        lhdr.addStretch()
        calib_btn = QPushButton("📍 校準倉庫頁點位…")
        set_button_variant(calib_btn, "ghost")
        calib_btn.setToolTip(
            "錄製「地圖倉／通貨倉／祭祀倉／WayStones 資料夾」在釘選下拉清單上的點擊位置\n"
            "注意：倉庫頁順序更動或換電腦使用時請先校準一次"
        )
        calib_btn.clicked.connect(self._open_stash_calib)
        lhdr.addWidget(calib_btn)
        ll.addLayout(lhdr)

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

        # 流水線核心參數列
        pipe_row = QHBoxLayout()
        pipe_row.setSpacing(8)
        pipe_row.addWidget(make_label("來源階級：", "muted"))
        self._src_tier_spin = QSpinBox()
        self._src_tier_spin.setRange(1, 16)
        self._src_tier_spin.setValue(15)
        self._src_tier_spin.setPrefix("T")
        self._src_tier_spin.setMaximumWidth(74)
        self._src_tier_spin.setToolTip("流水線會自動切換至地圖倉對應階級（預設 T15）抓取全部未腐化白／藍／黃圖")
        self._src_tier_spin.valueChanged.connect(lambda _: self._save_settings())
        pipe_row.addWidget(self._src_tier_spin)

        pipe_row.addWidget(make_label("每批數量：", "muted"))
        self._batch_spin = QSpinBox()
        self._batch_spin.setRange(1, 45)
        self._batch_spin.setValue(30)
        self._batch_spin.setSuffix(" 顆")
        self._batch_spin.setMaximumWidth(86)
        self._batch_spin.setToolTip("簡易製作建議 30 顆；高級定向需在背包留格放預兆建議 20 顆（執行前會自動檢查空格）")
        self._batch_spin.valueChanged.connect(lambda _: self._save_settings())
        pipe_row.addWidget(self._batch_spin)

        self._pipe_vaal_cb = QCheckBox("最後點瓦爾")
        self._pipe_vaal_cb.setChecked(True)
        self._pipe_vaal_cb.setToolTip("滿 6 詞（與高級混沌）完成後，按住 Shift 全批上瓦爾寶珠（有機率升 T16）")
        self._pipe_vaal_cb.toggled.connect(lambda _: self._save_settings())
        pipe_row.addWidget(self._pipe_vaal_cb)

        self._pipe_sort_cb = QCheckBox("自動 Ctrl+Shift 分頁")
        self._pipe_sort_cb.setChecked(True)
        self._pipe_sort_cb.setToolTip(
            "依右側評分配置自動切到 WayStones 資料夾各子頁（1～6），以 Ctrl+Shift+左鍵歸位\n"
            "注意：Ctrl+Shift 可繞過地圖倉親和（Affinity），避免飛回地圖倉"
        )
        self._pipe_sort_cb.toggled.connect(lambda _: self._save_settings())
        pipe_row.addWidget(self._pipe_sort_cb)
        pipe_row.addStretch()
        ll.addLayout(pipe_row)

        # 高級模式：4 種混沌預兆勾選區（永遠可先自由勾選設定，僅於高級定向模式套用）
        omen_box = QGridLayout()
        omen_box.setSpacing(6)
        self._omen_hdr_lbl = make_label("高級定向預兆（放背包啟動，每顆換界石混沌×1）：", "muted")
        omen_box.addWidget(self._omen_hdr_lbl, 0, 0, 1, 2)
        omen_tips = {
            "chaotic_quantity": "下一個混沌石為換界石重骰並強化物品數量／掉落相關屬性（放背包啟動，同疊剩餘自動維持開啟）",
            "chaotic_rarity": "下一個混沌石為換界石重骰並強化物品稀有度屬性（放背包啟動，每 10 顆自動換啟下一疊）",
            "chaotic_monsters": "下一個混沌石為換界石重骰並強化怪群／稀有怪物相關屬性（放背包啟動，用剩自動歸還祭祀倉）",
            "chaotic_effectiveness": "下一個混沌石為換界石重骰並強化怪物效能／詞綴效果屬性（放背包啟動，用剩自動歸還祭祀倉）",
        }
        for idx, (okey, zh_name, _en_name) in enumerate(WAYSTONE_CHAOS_OMENS):
            cb = QCheckBox(zh_name)
            cb.setToolTip(omen_tips.get(okey, zh_name))
            cb.toggled.connect(lambda _: self._save_settings())
            self._omen_cbs[okey] = cb
            omen_box.addWidget(cb, 1 + idx // 2, idx % 2)
        ll.addLayout(omen_box)

        # 單頁輔助模式選項（永遠可先預選，於掃描／搬運模式生效）
        aux_row = QHBoxLayout()
        aux_row.setSpacing(8)
        aux_row.addWidget(make_label("單頁網格：", "muted"))
        self._grid_combo = QComboBox()
        for k, (lbl, _) in WAYSTONE_GRID_SPECS.items():
            self._grid_combo.addItem(lbl, k)
        self._grid_combo.setToolTip("於「安全掃描評分預覽」與「自動 Ctrl+左鍵搬運」模式生效")
        self._grid_combo.currentIndexChanged.connect(lambda _: self._save_settings())
        aux_row.addWidget(self._grid_combo, 1)

        aux_row.addWidget(make_label("搬運分類：", "muted"))
        self._extract_combo = QComboBox()
        for k, lbl in WAYSTONE_CATEGORY_LABELS.items():
            self._extract_combo.addItem(lbl, k)
        self._extract_combo.setToolTip("於「自動 Ctrl+左鍵搬運」模式生效")
        self._extract_combo.currentIndexChanged.connect(lambda _: self._save_settings())
        aux_row.addWidget(self._extract_combo)
        ll.addLayout(aux_row)
        ll.addStretch()
        top_grid.addWidget(left_card, 0, 0)

        # ── 右卡：多套評分配置與 WayStones 資料夾 1～6 頁分區摘要 ─────────
        right_card = make_card("true")
        rl = QVBoxLayout(right_card)
        rl.setContentsMargins(16, 14, 16, 14)
        rl.setSpacing(10)

        rhdr = QHBoxLayout()
        rhdr.addWidget(make_label("📊 評分配置與 WayStones 分頁路由", "h2"))
        rhdr.addStretch()
        score_btn = QPushButton("⚙ 調整評分與分區參數…")
        set_button_variant(score_btn, "gold")
        score_btn.setToolTip("開啟可自訂多套評分配置視窗：調整各屬性權重、額外詞綴加減分、危險詞與 WayStones 1～6 頁分數區間")
        score_btn.clicked.connect(self._open_scoring_dialog)
        rhdr.addWidget(score_btn)
        rl.addLayout(rhdr)

        prof_row = QHBoxLayout()
        prof_row.setSpacing(8)
        prof_row.addWidget(make_label("目前套用配置：", "muted"))
        self._score_profile_combo = QComboBox()
        self._score_profile_combo.currentIndexChanged.connect(self._on_scoring_profile_changed)
        prof_row.addWidget(self._score_profile_combo, 1)
        rl.addLayout(prof_row)

        self._profile_preview_lbl = make_label("", "mono")
        self._profile_preview_lbl.setWordWrap(True)
        rl.addWidget(self._profile_preview_lbl)

        self._danger_preview_lbl = make_label("", "muted")
        self._danger_preview_lbl.setWordWrap(True)
        rl.addWidget(self._danger_preview_lbl)

        self._summary_lbl = make_label("統計：尚未執行", "mono")
        self._summary_lbl.setWordWrap(True)
        rl.addWidget(self._summary_lbl)
        rl.addStretch()
        top_grid.addWidget(right_card, 0, 1)
        top_grid.setColumnStretch(0, 6)
        top_grid.setColumnStretch(1, 5)
        root.addLayout(top_grid)

        # ── 下方結果表 ────────────────────────────────────────────────────
        tbl_card = make_card("true")
        tl = QVBoxLayout(tbl_card)
        tl.setContentsMargins(16, 14, 16, 14)
        tl.setSpacing(8)

        thdr = QHBoxLayout()
        thdr.addWidget(make_label("📋 換界石製作、評分與分頁結果清單", "h2"))
        thdr.addStretch()
        clr = QPushButton("清除紀錄")
        set_button_variant(clr, "ghost")
        clr.clicked.connect(self._clear_table)
        thdr.addWidget(clr)
        tl.addLayout(thdr)

        self._status_lbl = make_label(
            "待命：請在 POE2 開啟倉庫並將右側倉庫清單釘選鎖定（🔒），即可啟動全自動流水線或先用「安全掃描評分預覽」測試。",
            "muted",
        )
        self._status_lbl.setWordWrap(True)
        tl.addWidget(self._status_lbl)

        self._table = QTableWidget(0, 7)
        self._table.setHorizontalHeaderLabels(
            ["格", "階級", "稀有度", "數值（怪群／稀有／掉落）", "評分", "目標分頁", "判定說明／動作"]
        )
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        self._table.setMinimumHeight(230)
        hh = self._table.horizontalHeader()
        for ci in range(6):
            hh.setSectionResizeMode(ci, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        tl.addWidget(self._table)
        root.addWidget(tbl_card, 1)

    # ── 設定讀寫與彈窗互動 ────────────────────────────────────────────

    def reload_ui_from_profile(self) -> None:
        self._loading = True
        try:
            cfg = self._profiles.get_waystone_settings()
            self._hotkey_str = normalize_hotkey_spec(str(cfg.get("waystone_hotkey", ""))) or ""
            self._refresh_hk_ui()
            self._register_hotkey()

            mode = str(cfg.get("mode", "pipeline_simple"))
            self._prev_mode = mode
            self._set_combo_data(self._mode_combo, mode)
            self._set_combo_data(self._grid_combo, str(cfg.get("source_grid", "inventory_12x5")))
            self._set_combo_data(self._extract_combo, str(cfg.get("extract_category", "danger")))
            self._src_tier_spin.setValue(int(cfg.get("source_tier", 15)))
            self._batch_spin.setValue(int(cfg.get("batch_count", 30)))
            self._pipe_vaal_cb.setChecked(bool(cfg.get("pipeline_vaal", True)))
            self._pipe_sort_cb.setChecked(bool(cfg.get("pipeline_auto_sort", True)))

            sel_omens = set(cfg.get("selected_omens") or ["chaotic_rarity"])
            for okey, cb in self._omen_cbs.items():
                cb.setChecked(okey in sel_omens)

            raw_tabs = cfg.get("stash_tabs_1080") or {}
            tabs = dict(STASH_DROPDOWN_TABS_1080)
            for k, v in raw_tabs.items():
                if isinstance(v, (list, tuple)) and len(v) == 2:
                    tabs[k] = (int(v[0]), int(v[1]))
            self._stash_tabs_1080 = tabs

            raw_profs = cfg.get("scoring_profiles") or []
            if raw_profs:
                self._scoring_profiles = [
                    WaystoneScoringProfile.from_dict(x) for x in raw_profs if isinstance(x, dict)
                ]
            if not self._scoring_profiles:
                self._scoring_profiles = default_waystone_scoring_profiles()
            self._active_scoring_name = str(
                cfg.get("active_scoring_profile") or self._scoring_profiles[0].name
            )
            self._refresh_scoring_combo_and_preview()
            self._update_mode_control_states()
        finally:
            self._loading = False

    def _refresh_scoring_combo_and_preview(self) -> None:
        was_loading = self._loading
        self._loading = True
        try:
            self._score_profile_combo.clear()
            sel_idx = 0
            for idx, p in enumerate(self._scoring_profiles):
                self._score_profile_combo.addItem(p.name, p.name)
                if p.name == self._active_scoring_name:
                    sel_idx = idx
            self._score_profile_combo.setCurrentIndex(sel_idx)
            self._active_scoring_name = self._scoring_profiles[sel_idx].name

            prof = self._active_scoring_profile()
            lines = [
                f"權重：稀有度×{prof.w_rarity:g} · 怪群×{prof.w_pack_size:g} · 稀有怪×{prof.w_rare_monsters:g} · "
                f"掉落×{prof.w_drop:g} · 效能×{prof.w_monster_eff:g} · T16+{prof.bonus_t16:g}"
            ]
            bk_parts: list[str] = []
            for bk in prof.buckets:
                if not bk.enabled:
                    continue
                if bk.rule_type == "danger":
                    bk_parts.append(f"#{bk.subtab} 危險詞")
                elif bk.rule_type == "t16":
                    bk_parts.append(f"#{bk.subtab} T16專區")
                else:
                    bk_parts.append(f"#{bk.subtab} ≥{bk.min_score:g}({bk.label})")
            lines.append("分頁：" + (" ｜ ".join(bk_parts) if bk_parts else "（尚未啟用分頁）"))
            self._profile_preview_lbl.setText("\n".join(lines))

            d_txt = "、".join(prof.danger_mods[:5])
            if len(prof.danger_mods) > 5:
                d_txt += f" …(共 {len(prof.danger_mods)} 條)"
            self._danger_preview_lbl.setText(f"☣ 危險詞：{d_txt or '無'}")
        finally:
            self._loading = was_loading

    def _on_scoring_profile_changed(self) -> None:
        if self._loading:
            return
        self._active_scoring_name = str(
            self._score_profile_combo.currentData() or self._scoring_profiles[0].name
        )
        self._refresh_scoring_combo_and_preview()
        self._save_settings()

    def _open_scoring_dialog(self) -> None:
        dlg = WaystoneScoreDialog(
            profiles=self._scoring_profiles,
            active_name=self._active_scoring_name,
            mod_db=self._mod_db,
            dispatcher=self._dispatcher,
            parent=self,
        )
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        profs, active_name = dlg.result_profiles()
        self._scoring_profiles = profs
        self._active_scoring_name = active_name
        self._refresh_scoring_combo_and_preview()
        self._save_settings()

    def _open_stash_calib(self) -> None:
        app_cfg = self._profiles.get_app_settings()
        dlg = StashTabCalibDialog(
            tabs_1080=self._stash_tabs_1080,
            capture_target=str(app_cfg.get("capture_monitor", "auto") or "auto"),
            game_window_keyword=str(
                app_cfg.get("game_window_keyword", "Path of Exile") or "Path of Exile"
            ),
            parent=self,
        )
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        self._stash_tabs_1080 = dlg.result_tabs_1080()
        self._save_settings()
        self._set_status("✓ 已更新倉庫頁 1080p 切換點位並存檔。", "#4ADE80")

    @staticmethod
    def _set_combo_data(combo: QComboBox, value: str) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == value:
                combo.setCurrentIndex(i)
                return

    def _update_mode_control_states(self) -> None:
        mode = str(self._mode_combo.currentData() or "pipeline_simple")
        is_adv = mode == "pipeline_advanced"

        # 所有下拉選單、數值欄與勾選框皆保持可隨時點擊預選，僅以標題色提示目前生效區塊
        if is_adv:
            self._omen_hdr_lbl.setText("✨ 高級定向預兆（目前模式已啟用 · 放背包啟動，每顆換界石混沌×1）：")
            self._omen_hdr_lbl.setStyleSheet("color: #F3D18E; font-size: 12px;")
        else:
            self._omen_hdr_lbl.setText("高級定向預兆（可先預選 · 切換至「✨ 流水線 · 高級定向」時生效）：")
            self._omen_hdr_lbl.setStyleSheet("color: #8895AE; font-size: 12px;")

    def _on_mode_changed(self) -> None:
        mode = str(self._mode_combo.currentData() or "pipeline_simple")
        if not self._loading:
            # 切換簡易↔高級時貼心建議預設批次數量（30 ↔ 20）
            if mode == "pipeline_advanced" and self._prev_mode != "pipeline_advanced" and self._batch_spin.value() == 30:
                self._batch_spin.setValue(20)
            elif mode == "pipeline_simple" and self._prev_mode != "pipeline_simple" and self._batch_spin.value() == 20:
                self._batch_spin.setValue(30)
        self._prev_mode = mode
        self._update_mode_control_states()
        self._save_settings()

    def _save_settings(self) -> None:
        if self._loading:
            return
        prof = self._active_scoring_profile()
        self._profiles.set_waystone_settings(
            {
                "waystone_hotkey": self._hotkey_str,
                "mode": str(self._mode_combo.currentData() or "pipeline_simple"),
                "source_grid": str(self._grid_combo.currentData() or "inventory_12x5"),
                "extract_category": str(self._extract_combo.currentData() or "danger"),
                "source_tier": int(self._src_tier_spin.value()),
                "batch_count": int(self._batch_spin.value()),
                "pipeline_vaal": self._pipe_vaal_cb.isChecked(),
                "pipeline_auto_sort": self._pipe_sort_cb.isChecked(),
                "selected_omens": [k for k, cb in self._omen_cbs.items() if cb.isChecked()],
                "stash_tabs_1080": {k: [v[0], v[1]] for k, v in self._stash_tabs_1080.items()},
                "active_scoring_profile": self._active_scoring_name,
                "scoring_profiles": [p.to_dict() for p in self._scoring_profiles],
                "danger_mods_text": ", ".join(prof.danger_mods),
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
        mode = str(self._mode_combo.currentData() or "pipeline_simple")
        if mode == "pipeline_advanced" and not any(cb.isChecked() for cb in self._omen_cbs.values()):
            QMessageBox.warning(
                self, "請選擇預兆", "「高級定向」模式需至少勾選 1 種混沌預兆（或切回簡易製作）。"
            )
            return
        self._clear_table()
        self._set_running_ui(True)
        self._set_status("⏱ 2 秒後啟動換界石作業！請立即切回 POE2 倉庫介面且手離開滑鼠…", "#F3D18E")
        self._countdown_timer.start(2000)

    def _launch_bot_thread(self) -> None:
        self._stop_evt.clear()
        app_cfg = self._profiles.get_app_settings()
        prof = WaystoneScoringProfile.from_dict(self._active_scoring_profile().to_dict())
        cfg = WaystoneBotConfig(
            source_grid=str(self._grid_combo.currentData() or "inventory_12x5"),
            mode=str(self._mode_combo.currentData() or "pipeline_simple"),
            extract_categories=(str(self._extract_combo.currentData() or "danger"),),
            min_tier=int(self._src_tier_spin.value()),
            danger_mods=prof.danger_mods,
            batch_count=int(self._batch_spin.value()),
            source_tier=int(self._src_tier_spin.value()),
            selected_omens=tuple(k for k, cb in self._omen_cbs.items() if cb.isChecked()),
            pipeline_vaal=self._pipe_vaal_cb.isChecked(),
            pipeline_auto_sort=self._pipe_sort_cb.isChecked(),
            stash_tabs_1080=dict(self._stash_tabs_1080),
            scoring_profile=prof,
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
        if report.subtab_counts:
            parts = [f"子頁 #{k}: {v} 顆" for k, v in sorted(report.subtab_counts.items()) if v > 0]
            self._summary_lbl.setText("分頁統計：" + " · ".join(parts))
        else:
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
                f"✓ 完成：掃描 {report.scanned_count} 顆 · 分頁歸位 {report.sorted_count} 顆 · "
                f"消耗通貨 {report.orbs_used} · 預兆 {report.omens_used}",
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
        score_txt = f"{rec.score:.1f}"
        tab_txt = f"#{rec.target_subtab} {rec.bucket_label}" if rec.target_subtab else (rec.bucket_label or "—")
        act_prefix = (
            "[已分頁] "
            if rec.action_taken == "sorted"
            else ("[已搬運] " if rec.action_taken == "extracted" else "")
        )
        vals = [
            f"({rec.col},{rec.row})",
            tier_txt,
            rar_txt,
            stats_txt,
            score_txt,
            tab_txt,
            act_prefix + rec.reason,
        ]
        fg = QColor(_CAT_COLORS.get(rec.category, "#CBD5E1"))
        for ci, txt in enumerate(vals):
            cell = QTableWidgetItem(txt)
            if ci in (0, 1, 2, 3, 4, 5):
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if ci in (1, 4, 5):
                cell.setForeground(fg)
            self._table.setItem(row, ci, cell)
        self._table.scrollToBottom()
