"""
ui/waystone_score_dialog.py
PySide6 Qt6 換界石評分權重、多配置管理與 WayStones 資料夾 1～6 頁分區設定彈窗。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.item_parser import parse_poe2_item
from core.mk_automation import get_clipboard_text
from core.poe2_mod_db import Poe2ModDatabase
from core.waystone_scoring import (
    FolderBucketRule,
    ScoreModRule,
    WaystoneScoringProfile,
    default_waystone_scoring_profiles,
    score_and_route_waystone,
)
from ui.mod_picker_dialog import ModPickerDialog
from ui.qt_utils import (
    MainThreadDispatcher,
    make_card,
    make_label,
    set_button_variant,
)

_BUCKET_TYPES: tuple[tuple[str, str], ...] = (
    ("score", "分數 ≥"),
    ("t16", "T16 專區"),
    ("danger", "危險詞回收"),
)

_SAMPLE_PREVIEW_WS = """\
物品種類: 換界石
稀有度: 稀有
試算範例
換界石（階級 15）
--------
可用的復活數: 1 (augmented)
物品稀有度: +92% (augmented)
怪群大小: +34% (augmented)
怪物效能: +18% (augmented)
換界石掉落機率: +135% (augmented)
--------
物品等級: 81
--------
{ 前綴 "繁盛的"(階層：1) }
稀有怪物數量增加 35%
{ 後綴 "敏捷之"(階層：1) }
怪物增加15%攻擊、施放、移動速度"""


class WaystoneScoreDialog(QDialog):
    """可自訂多套評分配置、權重公式、額外詞綴加減分與 1～6 頁分區的彈窗。"""

    def __init__(
        self,
        *,
        profiles: list[WaystoneScoringProfile],
        active_name: str,
        mod_db: Poe2ModDatabase,
        dispatcher: MainThreadDispatcher,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._mod_db = mod_db
        self._dispatcher = dispatcher
        self._profiles: list[WaystoneScoringProfile] = [
            WaystoneScoringProfile.from_dict(p.to_dict())
            for p in (profiles or default_waystone_scoring_profiles())
        ]
        if not self._profiles:
            self._profiles = default_waystone_scoring_profiles()

        self._cur_idx = 0
        for idx, p in enumerate(self._profiles):
            if p.name == active_name:
                self._cur_idx = idx
                break

        self._loading = False
        self._weight_spins: dict[str, QDoubleSpinBox] = {}
        self._bucket_rows: list[tuple[QCheckBox, QComboBox, QDoubleSpinBox, QLineEdit]] = []
        self._mod_rule_rows: list[tuple[QWidget, QLineEdit, QDoubleSpinBox]] = []

        self.setWindowTitle("⚙ 換界石評分公式與 WayStones 資料夾分區配置")
        self.resize(1080, 680)
        self.setModal(True)

        self._build_ui()
        self._reload_profile_combo(select_idx=self._cur_idx)
        self._load_current_profile_to_ui()

    def result_profiles(self) -> tuple[list[WaystoneScoringProfile], str]:
        """回傳 (全部配置清單, 當前啟用配置名稱)。"""
        self._commit_ui_to_current_profile()
        return (list(self._profiles), self._profiles[self._cur_idx].name)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # 頂部配置管理列
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(make_label("評分配置：", "h2"))
        self._profile_combo = QComboBox()
        self._profile_combo.setMinimumWidth(200)
        self._profile_combo.currentIndexChanged.connect(self._on_profile_combo_changed)
        top.addWidget(self._profile_combo)

        btn_new = QPushButton("+ 新增")
        set_button_variant(btn_new, "ghost")
        btn_new.clicked.connect(self._create_profile)
        top.addWidget(btn_new)

        btn_dup = QPushButton("📋 複製")
        set_button_variant(btn_dup, "ghost")
        btn_dup.clicked.connect(self._duplicate_profile)
        top.addWidget(btn_dup)

        btn_del = QPushButton("✕ 刪除")
        set_button_variant(btn_del, "ghost")
        btn_del.clicked.connect(self._delete_profile)
        top.addWidget(btn_del)

        top.addStretch()

        btn_rst = QPushButton("↺ 還原內建 3 套預設")
        set_button_variant(btn_rst, "ghost")
        btn_rst.clicked.connect(self._reset_defaults)
        top.addWidget(btn_rst)
        root.addLayout(top)

        # 中央捲動區（左右雙欄）
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(scroll, 1)

        body = QWidget()
        scroll.setWidget(body)
        cols = QGridLayout(body)
        cols.setContentsMargins(2, 2, 2, 2)
        cols.setSpacing(12)

        # ── 左欄：基礎屬性權重 + 額外詞綴加減分 ───────────────────────────
        left_card = make_card("true")
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(14, 12, 14, 12)
        ll.setSpacing(10)
        ll.addWidget(make_label("📊 基礎屬性計分權重（新季 Meta 可隨時微調）", "h2"))

        wgrid = QGridLayout()
        wgrid.setSpacing(8)
        weight_defs: tuple[tuple[str, str, str], ...] = (
            ("w_rarity", "物品稀有度 ×", "/%"),
            ("w_pack_size", "怪群大小 ×", "/%"),
            ("w_drop", "換界石掉落 ×", "/%"),
            ("w_monster_eff", "怪物效能 ×", "/%"),
            ("w_rare_monsters", "稀有怪物 ×", "/%"),
            ("w_magic_monsters", "魔法怪物 ×", "/%"),
            ("w_revives", "可用復活數 ×", "/次"),
            ("w_mod_count", "總詞綴數 ×", "/詞"),
            ("bonus_t16", "瓦出 T16 加分", "分"),
        )
        for idx, (attr, lbl, suf) in enumerate(weight_defs):
            r = idx // 2
            c = (idx % 2) * 2
            wgrid.addWidget(make_label(lbl, "muted"), r, c)
            sp = QDoubleSpinBox()
            sp.setRange(-200.0, 500.0)
            sp.setDecimals(2 if attr != "bonus_t16" else 1)
            sp.setSingleStep(0.1 if attr != "bonus_t16" else 10.0)
            sp.setSuffix(f" {suf}")
            sp.setMaximumWidth(98)
            self._weight_spins[attr] = sp
            wgrid.addWidget(sp, r, c + 1)
        ll.addLayout(wgrid)

        mhdr = QHBoxLayout()
        mhdr.setSpacing(6)
        mhdr.addWidget(make_label("➕ 額外詞綴加減分規則（選配）", "h2"))
        mhdr.addStretch()
        pick_mod_btn = QPushButton("📚 從詞綴庫加入…")
        set_button_variant(pick_mod_btn, "gold")
        pick_mod_btn.clicked.connect(self._open_bonus_mod_picker)
        mhdr.addWidget(pick_mod_btn)
        add_mod_btn = QPushButton("+ 手動")
        set_button_variant(add_mod_btn, "ghost")
        add_mod_btn.clicked.connect(lambda: self._add_mod_rule_row("", 20.0))
        mhdr.addWidget(add_mod_btn)
        ll.addLayout(mhdr)

        self._mod_rules_box = QVBoxLayout()
        self._mod_rules_box.setSpacing(6)
        ll.addLayout(self._mod_rules_box)
        ll.addStretch()
        cols.addWidget(left_card, 0, 0)

        # ── 右欄：WayStones 資料夾 1～6 頁分區 + 危險詞 + 即時試算 ──────────
        right_card = make_card("true")
        rl = QVBoxLayout(right_card)
        rl.setContentsMargins(14, 12, 14, 12)
        rl.setSpacing(10)
        rl.addWidget(make_label("📂 WayStones 資料夾子頁（1～6）分數分區", "h2"))
        route_hint = make_label(
            "路由優先序：危險詞回收 → T16 專區（若啟用）→ 分數由高到低依序匹配（Ctrl+Shift+左鍵歸位）",
            "muted",
        )
        route_hint.setWordWrap(True)
        rl.addWidget(route_hint)

        bgrid = QGridLayout()
        bgrid.setSpacing(6)
        bgrid.addWidget(make_label("子頁", "muted"), 0, 0)
        bgrid.addWidget(make_label("分區規則", "muted"), 0, 1)
        bgrid.addWidget(make_label("門檻分數", "muted"), 0, 2)
        bgrid.addWidget(make_label("分區備註名稱", "muted"), 0, 3)

        for tab_num in range(1, 7):
            cb = QCheckBox(f"#{tab_num}")
            type_cb = QComboBox()
            for tk, tlbl in _BUCKET_TYPES:
                type_cb.addItem(tlbl, tk)
            type_cb.setMaximumWidth(106)
            sc_sp = QDoubleSpinBox()
            sc_sp.setRange(-999.0, 9999.0)
            sc_sp.setDecimals(1)
            sc_sp.setSingleStep(10.0)
            sc_sp.setPrefix("≥ ")
            sc_sp.setMaximumWidth(94)
            lbl_e = QLineEdit()
            lbl_e.setMinimumWidth(110)

            type_cb.currentIndexChanged.connect(
                lambda _i, tc=type_cb, sp=sc_sp: sp.setEnabled(tc.currentData() == "score")
            )
            bgrid.addWidget(cb, tab_num, 0)
            bgrid.addWidget(type_cb, tab_num, 1)
            bgrid.addWidget(sc_sp, tab_num, 2)
            bgrid.addWidget(lbl_e, tab_num, 3)
            self._bucket_rows.append((cb, type_cb, sc_sp, lbl_e))
        rl.addLayout(bgrid)

        dhdr = QHBoxLayout()
        dhdr.setSpacing(6)
        dhdr.addWidget(make_label("☣ 危險詞黑名單（命中直接進危險詞回收頁）：", "muted"))
        dhdr.addStretch()
        dpick = QPushButton("📚 選危險詞")
        set_button_variant(dpick, "ghost")
        dpick.clicked.connect(self._open_danger_mod_picker)
        dhdr.addWidget(dpick)
        rl.addLayout(dhdr)

        self._danger_edit = QLineEdit()
        self._danger_edit.setPlaceholderText("逗號分隔，支援官方 '#' 詞綴模板")
        rl.addWidget(self._danger_edit)

        # 即時評分試算
        prev_row = QHBoxLayout()
        prev_row.setSpacing(6)
        btn_sample = QPushButton("🧪 用範例 T15 試算")
        set_button_variant(btn_sample, "ghost")
        btn_sample.clicked.connect(lambda: self._run_test_score(_SAMPLE_PREVIEW_WS))
        prev_row.addWidget(btn_sample)

        btn_clip = QPushButton("📋 用剪貼簿換界石試算")
        set_button_variant(btn_clip, "ghost")
        btn_clip.clicked.connect(lambda: self._run_test_score(get_clipboard_text()))
        prev_row.addWidget(btn_clip)
        prev_row.addStretch()
        rl.addLayout(prev_row)

        self._preview_lbl = make_label("試算結果：點上方按鈕可即時檢視分數拆解與目標分頁。", "mono")
        self._preview_lbl.setWordWrap(True)
        rl.addWidget(self._preview_lbl)
        rl.addStretch()
        cols.addWidget(right_card, 0, 1)
        cols.setColumnStretch(0, 5)
        cols.setColumnStretch(1, 6)

        # 底部操作列
        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addWidget(make_label("提示：可建立多套配置對應不同策略（刷寶／衝等／新季 Meta）。", "muted"))
        foot.addStretch()
        cancel_btn = QPushButton("取消")
        set_button_variant(cancel_btn, "ghost")
        cancel_btn.clicked.connect(self.reject)
        foot.addWidget(cancel_btn)

        ok_btn = QPushButton("💾 儲存並套用配置")
        set_button_variant(ok_btn, "gold")
        ok_btn.clicked.connect(self._on_accept)
        foot.addWidget(ok_btn)
        root.addLayout(foot)

    # ── 配置切換與 UI 同步 ────────────────────────────────────────────

    def _reload_profile_combo(self, *, select_idx: int) -> None:
        self._loading = True
        try:
            self._profile_combo.clear()
            for p in self._profiles:
                self._profile_combo.addItem(p.name)
            idx = max(0, min(select_idx, len(self._profiles) - 1))
            self._cur_idx = idx
            self._profile_combo.setCurrentIndex(idx)
        finally:
            self._loading = False

    def _on_profile_combo_changed(self, new_idx: int) -> None:
        if self._loading or new_idx < 0 or new_idx >= len(self._profiles):
            return
        self._commit_ui_to_current_profile()
        self._cur_idx = new_idx
        self._load_current_profile_to_ui()

    def _load_current_profile_to_ui(self) -> None:
        self._loading = True
        try:
            p = self._profiles[self._cur_idx]
            for attr, sp in self._weight_spins.items():
                sp.setValue(float(getattr(p, attr, 0.0)))

            for i, (cb, type_cb, sc_sp, lbl_e) in enumerate(self._bucket_rows):
                bk = p.buckets[i] if i < len(p.buckets) else FolderBucketRule(i + 1, f"分頁 {i + 1}")
                cb.setChecked(bk.enabled)
                for j in range(type_cb.count()):
                    if type_cb.itemData(j) == bk.rule_type:
                        type_cb.setCurrentIndex(j)
                        break
                sc_sp.setValue(float(bk.min_score))
                sc_sp.setEnabled(bk.rule_type == "score")
                lbl_e.setText(bk.label)

            self._danger_edit.setText(", ".join(p.danger_mods))
            self._clear_mod_rule_rows()
            for rule in p.mod_rules:
                self._add_mod_rule_row(rule.pattern, rule.points)
        finally:
            self._loading = False

    def _commit_ui_to_current_profile(self) -> None:
        p = self._profiles[self._cur_idx]
        for attr, sp in self._weight_spins.items():
            setattr(p, attr, float(sp.value()))

        buckets: list[FolderBucketRule] = []
        for idx, (cb, type_cb, sc_sp, lbl_e) in enumerate(self._bucket_rows, start=1):
            buckets.append(
                FolderBucketRule(
                    subtab=idx,
                    label=lbl_e.text().strip() or f"分頁 {idx}",
                    enabled=cb.isChecked(),
                    rule_type=str(type_cb.currentData() or "score"),
                    min_score=float(sc_sp.value()),
                )
            )
        p.buckets = tuple(buckets)
        p.danger_mods = tuple(
            t.strip()
            for t in self._danger_edit.text().replace("，", ",").split(",")
            if t.strip()
        )
        rules: list[ScoreModRule] = []
        for _, pat_e, pts_sp in self._mod_rule_rows:
            pat = pat_e.text().strip()
            if pat:
                rules.append(ScoreModRule(pattern=pat, points=float(pts_sp.value())))
        p.mod_rules = tuple(rules)

    # ── 額外詞綴規則與選詞視窗 ────────────────────────────────────────

    def _add_mod_rule_row(self, pattern: str = "", points: float = 20.0) -> None:
        if len(self._mod_rule_rows) >= 8:
            return
        w = QWidget()
        hl = QHBoxLayout(w)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(6)

        pat_e = QLineEdit(pattern)
        pat_e.setPlaceholderText("詞綴關鍵字或官方 '#' 模板")
        pat_e.setToolTip(pattern)
        pat_e.textChanged.connect(lambda t, e=pat_e: e.setToolTip(t))
        hl.addWidget(pat_e, 1)

        pts_sp = QDoubleSpinBox()
        pts_sp.setRange(-500.0, 500.0)
        pts_sp.setDecimals(1)
        pts_sp.setSingleStep(10.0)
        pts_sp.setSuffix(" 分")
        pts_sp.setValue(float(points))
        pts_sp.setMaximumWidth(90)
        hl.addWidget(pts_sp)

        rm = QPushButton("✕")
        rm.setFixedSize(28, 28)
        set_button_variant(rm, "icon")
        entry = (w, pat_e, pts_sp)
        rm.clicked.connect(lambda _c=False, e=entry: self._remove_mod_rule_row(e))
        hl.addWidget(rm)

        self._mod_rule_rows.append(entry)
        self._mod_rules_box.addWidget(w)

    def _remove_mod_rule_row(self, entry) -> None:
        if entry in self._mod_rule_rows:
            self._mod_rule_rows.remove(entry)
            w = entry[0]
            w.hide()
            w.setParent(None)
            w.deleteLater()

    def _clear_mod_rule_rows(self) -> None:
        for entry in list(self._mod_rule_rows):
            w = entry[0]
            w.hide()
            w.setParent(None)
            w.deleteLater()
        self._mod_rule_rows.clear()

    def _open_bonus_mod_picker(self) -> None:
        existing_pts = {pat_e.text().strip(): float(pts_sp.value()) for _, pat_e, pts_sp in self._mod_rule_rows if pat_e.text().strip()}
        dlg = ModPickerDialog(
            mod_db=self._mod_db,
            selected_mods=list(existing_pts.keys()),
            dispatcher=self._dispatcher,
            title="➕ 選取換界石加減分词綴（最多 8 條）",
            subtitle="勾選想額外加分或扣分的地圖詞綴，套用後可設定每條增減分數",
            default_group="explicit",
            waystone_only=True,
            max_select=8,
            parent=self,
        )
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        self._clear_mod_rule_rows()
        for pat in dlg.selected_mods()[:8]:
            self._add_mod_rule_row(pat, existing_pts.get(pat, 25.0))

    def _open_danger_mod_picker(self) -> None:
        cur = [
            t.strip()
            for t in self._danger_edit.text().replace("，", ",").split(",")
            if t.strip()
        ]
        dlg = ModPickerDialog(
            mod_db=self._mod_db,
            selected_mods=cur,
            dispatcher=self._dispatcher,
            title="☣ 選取此配置的換界石危險詞",
            subtitle="命中任一危險詞將直接送往本配置設定的「危險詞回收」子頁",
            default_group="explicit",
            waystone_only=True,
            accent_danger=True,
            parent=self,
        )
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        self._danger_edit.setText(", ".join(dlg.selected_mods()))

    # ── 配置 CRUD 與即時試算 ──────────────────────────────────────────

    def _create_profile(self) -> None:
        name, ok = QInputDialog.getText(self, "新增評分配置", "請輸入新配置名稱（例：S3 打寶策略）：")
        name = name.strip()
        if not ok or not name:
            return
        if any(p.name == name for p in self._profiles):
            QMessageBox.warning(self, "名稱重複", f"已存在名為「{name}」的配置。")
            return
        self._commit_ui_to_current_profile()
        self._profiles.append(WaystoneScoringProfile(name=name))
        self._reload_profile_combo(select_idx=len(self._profiles) - 1)
        self._load_current_profile_to_ui()

    def _duplicate_profile(self) -> None:
        self._commit_ui_to_current_profile()
        src = self._profiles[self._cur_idx]
        name, ok = QInputDialog.getText(
            self, "複製評分配置", "請輸入複製後的新名稱：", text=f"{src.name} (複製)"
        )
        name = name.strip()
        if not ok or not name:
            return
        if any(p.name == name for p in self._profiles):
            QMessageBox.warning(self, "名稱重複", f"已存在名為「{name}」的配置。")
            return
        clone = WaystoneScoringProfile.from_dict(src.to_dict())
        clone.name = name
        self._profiles.append(clone)
        self._reload_profile_combo(select_idx=len(self._profiles) - 1)
        self._load_current_profile_to_ui()

    def _delete_profile(self) -> None:
        if len(self._profiles) <= 1:
            QMessageBox.information(self, "無法刪除", "至少需保留 1 套評分配置。")
            return
        del self._profiles[self._cur_idx]
        self._reload_profile_combo(select_idx=max(0, self._cur_idx - 1))
        self._load_current_profile_to_ui()

    def _reset_defaults(self) -> None:
        self._profiles = default_waystone_scoring_profiles()
        self._reload_profile_combo(select_idx=0)
        self._load_current_profile_to_ui()

    def _run_test_score(self, raw_text: str) -> None:
        self._commit_ui_to_current_profile()
        item = parse_poe2_item(raw_text or "")
        if item is None:
            self._preview_lbl.setText("⚠ 剪貼簿內容無法解析為 POE2 換界石，請先在遊戲內對換界石按 Ctrl+Alt+C。")
            return
        res = score_and_route_waystone(item, self._profiles[self._cur_idx])
        parts = " + ".join(f"{k}({v:+.1f})" for k, v in res.breakdown) or "無權重得分"
        tab_txt = f"WayStones #{res.target_subtab}（{res.bucket_label}）" if res.target_subtab else res.bucket_label
        if res.is_danger:
            self._preview_lbl.setText(
                f"☣ 命中危險詞「{res.matched_danger_mod}」→ {tab_txt}（參考總分 {res.total_score:.1f}）"
            )
        else:
            self._preview_lbl.setText(f"✓ 總分 {res.total_score:.1f} 分 → {tab_txt}\n拆解：{parts}")

    def _on_accept(self) -> None:
        self._commit_ui_to_current_profile()
        self.accept()
