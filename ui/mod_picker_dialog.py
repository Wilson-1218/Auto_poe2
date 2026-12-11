"""
ui/mod_picker_dialog.py
PySide6 Qt6 POE2 官方繁體中文詞綴選單視窗（串接 GGG 官方 trade2/data/stats API）。

供「半自動做裝（目標停手詞綴／排除詞綴）」與「換界石分類（危險詞黑名單）」共用，
玩家直接搜尋勾選官方詞綴即可，免手動打字，且 `#` 佔位符會自動精準比對任意數值。
"""

from __future__ import annotations

import threading
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.poe2_mod_db import ModEntry, Poe2ModDatabase
from ui.qt_utils import MainThreadDispatcher, make_label, set_button_variant

_GROUP_OPTIONS: tuple[tuple[str, str], ...] = (
    ("explicit", "隨機屬性 (Explicit)"),
    ("all", "全部詞綴 (All)"),
    ("implicit", "基底詞綴 (Implicit)"),
    ("desecrated", "褻瀆詞綴 (Desecrated)"),
    ("fractured", "破裂詞綴 (Fractured)"),
    ("enchant", "附魔詞綴 (Enchant)"),
    ("rune", "符文／魂核 (Rune)"),
    ("checked", "☑ 僅顯示已勾選"),
)


class ModPickerDialog(QDialog):
    """從 GGG 官方繁中詞綴庫多關鍵字搜尋並勾選詞綴模板。"""

    def __init__(
        self,
        *,
        mod_db: Poe2ModDatabase,
        selected_mods: list[str],
        dispatcher: MainThreadDispatcher,
        title: str = "📚 從 POE2 官方詞綴庫選取",
        subtitle: str = "勾選官方繁體中文詞綴模板（# 代表數值，自動精準比對），空白分隔可多關鍵字搜尋",
        default_group: str = "explicit",
        waystone_only: bool = False,
        max_select: Optional[int] = None,
        accent_danger: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._mod_db = mod_db
        self._dispatcher = dispatcher
        self._max_select = max_select
        self._accent_hex = "#FCA5A5" if accent_danger else "#F3D18E"
        self._subtitle = subtitle
        self._default_group = default_group
        self._default_waystone_only = waystone_only
        self._selected: list[str] = []
        for s in selected_mods:
            t = s.strip()
            if t and t not in self._selected:
                self._selected.append(t)
        self._suppress_item_changed = False
        self._syncing = False

        self.setWindowTitle(title)
        self.resize(800, 580)
        self.setModal(True)

        self._build_ui()
        if not self._mod_db.is_loaded:
            self._mod_db.load_cache()
        self._update_db_status()
        self._refresh_table()
        if not self._mod_db.is_loaded:
            self._start_online_sync()
        self._search_edit.setFocus()

    def selected_mods(self) -> list[str]:
        """回傳已勾選詞綴模板清單（保留勾選順序）。"""
        return list(self._selected)

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label(self._subtitle, "h2"))
        self._db_status_lbl = make_label("正在載入官方詞綴庫…", "muted")
        tcol.addWidget(self._db_status_lbl)
        hdr.addLayout(tcol, 1)

        self._sync_btn = QPushButton("🔄 更新官方詞綴庫")
        set_button_variant(self._sync_btn, "ghost")
        self._sync_btn.clicked.connect(self._start_online_sync)
        hdr.addWidget(self._sync_btn)
        lay.addLayout(hdr)

        # 分類與多關鍵字搜尋列
        flt = QHBoxLayout()
        flt.setSpacing(8)
        flt.addWidget(make_label("分類：", "muted"))
        self._group_combo = QComboBox()
        for gid, glbl in _GROUP_OPTIONS:
            self._group_combo.addItem(glbl, gid)
        for i in range(self._group_combo.count()):
            if self._group_combo.itemData(i) == self._default_group:
                self._group_combo.setCurrentIndex(i)
                break
        self._group_combo.setMinimumWidth(182)
        self._group_combo.currentIndexChanged.connect(lambda _: self._refresh_table())
        flt.addWidget(self._group_combo)

        self._ws_only_cb = QCheckBox("僅換界石／地圖詞")
        self._ws_only_cb.setChecked(self._default_waystone_only)
        self._ws_only_cb.toggled.connect(lambda _: self._refresh_table())
        flt.addWidget(self._ws_only_cb)

        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText(
            "🔍 空白分隔多關鍵字（例：友方 傷害、精魂、技能寶石、冷卻、點燃地面）"
        )
        self._search_edit.textChanged.connect(lambda _: self._refresh_table())
        flt.addWidget(self._search_edit, 1)
        lay.addLayout(flt)

        # 詞綴勾選表
        self._table = QTableWidget(0, 3)
        self._table.setHorizontalHeaderLabels(["選取", "官方詞綴模板（# 會自動比對任意數值）", "分類"])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemChanged.connect(self._on_item_changed)
        self._table.cellClicked.connect(self._on_cell_clicked)
        lay.addWidget(self._table, 1)

        # 手動補充簡短關鍵字列
        custom_row = QHBoxLayout()
        custom_row.setSpacing(8)
        custom_row.addWidget(make_label("也可手動加入簡短關鍵字：", "muted"))
        self._custom_edit = QLineEdit()
        self._custom_edit.setPlaceholderText("例：%精魂、點燃地面、技能寶石等級（按 Enter 或點 + 加入）")
        self._custom_edit.returnPressed.connect(self._add_custom_mod)
        custom_row.addWidget(self._custom_edit, 1)
        add_btn = QPushButton("+ 加入")
        set_button_variant(add_btn, "ghost")
        add_btn.clicked.connect(self._add_custom_mod)
        custom_row.addWidget(add_btn)
        lay.addLayout(custom_row)

        # 底部操作列
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self._count_lbl = make_label("已選取：0 條", "gold")
        foot.addWidget(self._count_lbl)
        self._hint_lbl = make_label("", "muted")
        foot.addWidget(self._hint_lbl, 1)

        clr_btn = QPushButton("全部清除")
        set_button_variant(clr_btn, "ghost")
        clr_btn.clicked.connect(self._clear_all)
        foot.addWidget(clr_btn)

        cancel_btn = QPushButton("取消")
        set_button_variant(cancel_btn, "ghost")
        cancel_btn.clicked.connect(self.reject)
        foot.addWidget(cancel_btn)

        ok_btn = QPushButton("💾 套用選擇")
        set_button_variant(ok_btn, "gold")
        ok_btn.clicked.connect(self.accept)
        foot.addWidget(ok_btn)
        lay.addLayout(foot)

    def _update_db_status(self, custom_msg: str = "") -> None:
        if custom_msg:
            self._db_status_lbl.setText(custom_msg)
            return
        if self._mod_db.is_loaded:
            self._db_status_lbl.setText(
                f"已載入 GGG 官方繁中詞綴庫：共 {self._mod_db.count} 條（來源 pathofexile.tw，本地快取免等待）"
            )
        else:
            self._db_status_lbl.setText("尚未下載官方詞綴庫，正在自動同步…")

    def _start_online_sync(self) -> None:
        if self._syncing:
            return
        self._syncing = True
        self._sync_btn.setEnabled(False)
        self._sync_btn.setText("同步中…")
        self._update_db_status("正在連線 pathofexile.tw 同步官方繁中詞綴庫…")

        def _worker() -> None:
            try:
                cnt = self._mod_db.sync_from_online()
                self._dispatcher.post(lambda n=cnt: self._on_sync_done(n, None))
            except Exception as exc:
                self._dispatcher.post(lambda e=str(exc): self._on_sync_done(0, e))

        threading.Thread(target=_worker, daemon=True, name="ModDbSync").start()

    def _on_sync_done(self, count: int, err: Optional[str]) -> None:
        self._syncing = False
        self._sync_btn.setEnabled(True)
        self._sync_btn.setText("🔄 更新官方詞綴庫")
        if err:
            self._update_db_status(f"⚠ 官方詞綴庫同步失敗：{err}（仍可手動加入關鍵字）")
        else:
            self._update_db_status(f"✓ 已同步 GGG 官方繁中詞綴庫：共 {count} 條")
            self._refresh_table()

    def _visible_entries(self) -> tuple[list[ModEntry], bool]:
        grp = str(self._group_combo.currentData() or "explicit")
        q = self._search_edit.text().strip()
        ws_only = self._ws_only_cb.isChecked()
        selected_set = set(self._selected)

        if grp == "checked":
            tokens = [t.lower() for t in q.split() if t]
            out: list[ModEntry] = []
            for txt in self._selected:
                if tokens and not all(tok in txt.lower() for tok in tokens):
                    continue
                out.append(
                    ModEntry(id="", text=txt, group="selected", group_label="已選取", is_waystone=False)
                )
            return out, False

        limit = 300
        matches = self._mod_db.search(q, group=grp, waystone_only=ws_only, limit=limit + 1)
        truncated = len(matches) > limit
        matches = matches[:limit]

        # 將不在目前搜尋結果中的已勾選項目置頂（若符合搜尋關鍵字），方便檢視與取消
        shown_texts = {e.text for e in matches}
        tokens = [t.lower() for t in q.split() if t]
        pinned: list[ModEntry] = []
        for txt in self._selected:
            if txt in shown_texts:
                continue
            if tokens and not all(tok in txt.lower() for tok in tokens):
                continue
            pinned.append(
                ModEntry(id="", text=txt, group="custom", group_label="已選取／自訂", is_waystone=False)
            )

        # 已勾選的正規結果也提至最前面（僅當沒有指定過多列時方便直覺看到）
        checked_first = [e for e in matches if e.text in selected_set]
        unchecked_rest = [e for e in matches if e.text not in selected_set]
        return pinned + checked_first + unchecked_rest, truncated

    def _refresh_table(self) -> None:
        rows, truncated = self._visible_entries()
        selected_set = set(self._selected)
        self._suppress_item_changed = True
        try:
            self._table.setRowCount(len(rows))
            for r_idx, entry in enumerate(rows):
                sel = entry.text in selected_set
                chk = QTableWidgetItem("")
                chk.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsSelectable
                )
                chk.setCheckState(
                    Qt.CheckState.Checked if sel else Qt.CheckState.Unchecked
                )
                chk.setData(Qt.ItemDataRole.UserRole, entry.text)
                self._table.setItem(r_idx, 0, chk)

                txt_item = QTableWidgetItem(entry.text)
                txt_item.setForeground(QColor(self._accent_hex if sel else "#E2E8F0"))
                self._table.setItem(r_idx, 1, txt_item)

                grp_item = QTableWidgetItem(
                    f"🗺 {entry.group_label}" if entry.is_waystone else entry.group_label
                )
                grp_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                grp_item.setForeground(QColor("#94A0B8"))
                self._table.setItem(r_idx, 2, grp_item)
        finally:
            self._suppress_item_changed = False

        if truncated:
            self._hint_lbl.setText("僅顯示前 300 條，輸入關鍵字可精準篩選全部詞綴")
        else:
            self._hint_lbl.setText(f"符合條件：{len(rows)} 條")
        self._update_count_lbl()

    def _on_cell_clicked(self, row: int, col: int) -> None:
        if col == 0:
            return
        chk = self._table.item(row, 0)
        if chk is None:
            return
        chk.setCheckState(
            Qt.CheckState.Unchecked
            if chk.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._suppress_item_changed or item.column() != 0:
            return
        txt = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if not txt:
            return
        checked = item.checkState() == Qt.CheckState.Checked
        if checked:
            if (
                self._max_select is not None
                and txt not in self._selected
                and len(self._selected) >= self._max_select
            ):
                self._suppress_item_changed = True
                try:
                    item.setCheckState(Qt.CheckState.Unchecked)
                finally:
                    self._suppress_item_changed = False
                self._hint_lbl.setText(f"⚠ 最多可同時選取 {self._max_select} 條詞綴")
                return
            if txt not in self._selected:
                self._selected.append(txt)
        else:
            if txt in self._selected:
                self._selected.remove(txt)

        row = item.row()
        self._suppress_item_changed = True
        try:
            c = self._table.item(row, 1)
            if c is not None:
                c.setForeground(QColor(self._accent_hex if checked else "#E2E8F0"))
        finally:
            self._suppress_item_changed = False
        self._update_count_lbl()

    def _add_custom_mod(self) -> None:
        txt = self._custom_edit.text().strip()
        if not txt:
            return
        if (
            self._max_select is not None
            and txt not in self._selected
            and len(self._selected) >= self._max_select
        ):
            self._hint_lbl.setText(f"⚠ 最多可同時選取 {self._max_select} 條詞綴")
            return
        if txt not in self._selected:
            self._selected.append(txt)
        self._custom_edit.clear()
        self._refresh_table()

    def _clear_all(self) -> None:
        self._selected.clear()
        self._refresh_table()

    def _update_count_lbl(self) -> None:
        n = len(self._selected)
        if self._max_select is not None:
            self._count_lbl.setText(f"已選取：{n} / {self._max_select} 條")
        else:
            self._count_lbl.setText(f"已選取：{n} 條")
