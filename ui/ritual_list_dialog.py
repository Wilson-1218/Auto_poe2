"""
ui/ritual_list_dialog.py
PySide6 Qt6 祭祀黑白名單選單視窗（直接讀取 poe2scout API 全套預兆／傳奇／通貨＋繁中譯名勾選）。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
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

from core.poe2_price_db import CatalogItem, Poe2PriceDatabase
from ui.qt_utils import make_label, set_button_variant

_GROUP_LABELS: dict[str, str] = {
    "ritual": "🕯 預兆／祭祀",
    "unique": "🟠 傳奇裝備",
    "currency": "💰 通貨／碎片",
    "custom": "✏ 自訂項目",
}


class RitualListPickerDialog(QDialog):
    """從線上物價 API 清單勾選祭祀白名單（必選）或黑名單（必略過）。"""

    def __init__(
        self,
        *,
        price_db: Poe2PriceDatabase,
        selected_names: list[str],
        mode: str = "whitelist",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._price_db = price_db
        self._is_whitelist = mode != "blacklist"
        self._selected: set[str] = {s.strip() for s in selected_names if s and s.strip()}
        self._catalog: list[CatalogItem] = price_db.list_catalog_items()
        self._catalog_keys: set[str] = {it.name_en.lower() for it in self._catalog}
        self._suppress_item_changed = False

        title = (
            "✨ 選取祭祀白名單（必選，無視最低門檻）"
            if self._is_whitelist
            else "🚫 選取祭祀黑名單（最高優先略過）"
        )
        self.setWindowTitle(title)
        self.resize(780, 560)
        self.setModal(True)

        self._build_ui()
        self._refresh_table()

    def selected_list(self) -> list[str]:
        """回傳已勾選項目清單（依市價排序，自訂項排於後）。"""
        ordered: list[str] = []
        seen: set[str] = set()
        for it in self._catalog:
            if it.name_en in self._selected or it.name_zh in self._selected:
                if it.name_en not in seen:
                    ordered.append(it.name_en)
                    seen.add(it.name_en)
        for name in sorted(self._selected):
            if name not in seen and name.lower() not in {x.lower() for x in seen}:
                ordered.append(name)
                seen.add(name)
        return ordered

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hdr_txt = (
            "勾選任何預兆、傳奇或通貨加入「必選白名單」（預設依市價由高到低排列）"
            if self._is_whitelist
            else "勾選任何不想要的預兆、傳奇或通貨加入「必略過黑名單」"
        )
        lay.addWidget(make_label(hdr_txt, "h2"))

        # 篩選與搜尋列
        flt = QHBoxLayout()
        flt.setSpacing(8)
        flt.addWidget(make_label("分類：", "muted"))
        self._group_combo = QComboBox()
        self._group_combo.addItem(f"全部（{len(self._catalog)} 項）", "all")
        self._group_combo.addItem("🕯 預兆／祭祀 (Ritual)", "ritual")
        self._group_combo.addItem("🟠 傳奇裝備 (Uniques)", "unique")
        self._group_combo.addItem("💰 通貨／碎片 (Currency)", "currency")
        self._group_combo.addItem("☑ 僅顯示已勾選", "checked")
        self._group_combo.setMinimumWidth(190)
        self._group_combo.currentIndexChanged.connect(lambda _: self._refresh_table())
        flt.addWidget(self._group_combo)

        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("🔍 搜尋繁體中文或英文名稱（例：獵首、抹除之兆、Omen）")
        self._search_edit.textChanged.connect(lambda _: self._refresh_table())
        flt.addWidget(self._search_edit, 1)
        lay.addLayout(flt)

        # 勾選清單表格
        self._table = QTableWidget(0, 6)
        self._table.setHorizontalHeaderLabels(
            ["選取", "繁體中文名稱", "英文原名", "分類", "估價 (Div)", "估價 (Ex)"]
        )
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemChanged.connect(self._on_item_changed)
        self._table.cellClicked.connect(self._on_cell_clicked)
        lay.addWidget(self._table, 1)

        # 手動補充未收錄新季物品列
        custom_row = QHBoxLayout()
        custom_row.setSpacing(8)
        custom_row.addWidget(make_label("新季未收錄？手動新增：", "muted"))
        self._custom_edit = QLineEdit()
        self._custom_edit.setPlaceholderText("輸入中文或英文名稱按「+ 加入」")
        self._custom_edit.returnPressed.connect(self._add_custom_name)
        custom_row.addWidget(self._custom_edit, 1)
        add_btn = QPushButton("+ 加入")
        set_button_variant(add_btn, "ghost")
        add_btn.clicked.connect(self._add_custom_name)
        custom_row.addWidget(add_btn)
        lay.addLayout(custom_row)

        # 底部操作列
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self._count_lbl = make_label("已選取 0 項", "gold")
        foot.addWidget(self._count_lbl)
        foot.addStretch()

        clr_btn = QPushButton("全部清除")
        set_button_variant(clr_btn, "ghost")
        clr_btn.clicked.connect(self._clear_all)
        foot.addWidget(clr_btn)

        cancel_btn = QPushButton("取消")
        set_button_variant(cancel_btn, "ghost")
        cancel_btn.clicked.connect(self.reject)
        foot.addWidget(cancel_btn)

        ok_btn = QPushButton("💾 套用名單")
        set_button_variant(ok_btn, "gold")
        ok_btn.clicked.connect(self.accept)
        foot.addWidget(ok_btn)
        lay.addLayout(foot)

    def _is_entry_selected(self, item: CatalogItem) -> bool:
        return (item.name_en in self._selected) or (
            bool(item.name_zh) and item.name_zh in self._selected
        )

    def _visible_rows(self) -> list[CatalogItem]:
        grp = str(self._group_combo.currentData() or "all")
        q = self._search_edit.text().strip().lower()

        rows: list[CatalogItem] = []
        # 補上不屬於 API 目錄的手動自訂項目（排最前面方便檢視與取消勾選）
        for custom in sorted(self._selected):
            if custom.lower() in self._catalog_keys:
                continue
            # 若該自訂字串是某個目錄項目的中文名，就不重複列出
            if any(it.name_zh == custom for it in self._catalog):
                continue
            ci = CatalogItem(
                name_zh=custom,
                name_en=custom,
                category="custom",
                group="custom",
                price_divine=0.0,
                price_exalted=0.0,
            )
            if grp in ("all", "checked") and (not q or q in custom.lower()):
                rows.append(ci)

        for it in self._catalog:
            sel = self._is_entry_selected(it)
            if grp == "checked" and not sel:
                continue
            if grp not in ("all", "checked") and it.group != grp:
                continue
            if q:
                hay = f"{it.name_zh} {it.name_en} {it.category}".lower()
                if q not in hay:
                    continue
            rows.append(it)
        return rows

    def _refresh_table(self) -> None:
        rows = self._visible_rows()
        self._suppress_item_changed = True
        try:
            self._table.setRowCount(len(rows))
            for r_idx, it in enumerate(rows):
                sel = self._is_entry_selected(it)
                chk = QTableWidgetItem("")
                chk.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsSelectable
                )
                chk.setCheckState(
                    Qt.CheckState.Checked if sel else Qt.CheckState.Unchecked
                )
                chk.setData(Qt.ItemDataRole.UserRole, (it.name_en, it.name_zh))
                self._table.setItem(r_idx, 0, chk)

                zh_disp = it.name_zh or "—"
                grp_disp = _GROUP_LABELS.get(it.group, it.category)
                div_disp = f"{it.price_divine:.2f}" if it.group != "custom" else "—"
                ex_disp = f"{it.price_exalted:.0f}" if it.group != "custom" else "—"

                vals = [zh_disp, it.name_en, grp_disp, div_disp, ex_disp]
                accent = QColor("#F3D18E" if self._is_whitelist else "#FCA5A5") if sel else QColor("#E2E8F0")
                for ci, txt in enumerate(vals, start=1):
                    cell = QTableWidgetItem(txt)
                    if ci in (3, 4, 5):
                        cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if ci in (1, 4, 5):
                        cell.setForeground(accent)
                    self._table.setItem(r_idx, ci, cell)
        finally:
            self._suppress_item_changed = False
        self._update_count_lbl()

    def _on_cell_clicked(self, row: int, col: int) -> None:
        if col == 0:
            return
        chk = self._table.item(row, 0)
        if chk is None:
            return
        new_st = (
            Qt.CheckState.Unchecked
            if chk.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )
        chk.setCheckState(new_st)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._suppress_item_changed or item.column() != 0:
            return
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not payload:
            return
        name_en, name_zh = payload
        checked = item.checkState() == Qt.CheckState.Checked
        if checked:
            self._selected.add(name_en)
            if name_zh:
                self._selected.discard(name_zh)
        else:
            self._selected.discard(name_en)
            if name_zh:
                self._selected.discard(name_zh)
        # 更新該列文字顏色
        accent = QColor("#F3D18E" if self._is_whitelist else "#FCA5A5") if checked else QColor("#E2E8F0")
        row = item.row()
        self._suppress_item_changed = True
        try:
            for ci in (1, 4, 5):
                c = self._table.item(row, ci)
                if c is not None:
                    c.setForeground(accent)
        finally:
            self._suppress_item_changed = False
        self._update_count_lbl()

    def _add_custom_name(self) -> None:
        txt = self._custom_edit.text().strip()
        if not txt:
            return
        self._selected.add(txt)
        self._custom_edit.clear()
        self._refresh_table()

    def _clear_all(self) -> None:
        self._selected.clear()
        self._refresh_table()

    def _update_count_lbl(self) -> None:
        n = len(self.selected_list())
        kind = "白名單" if self._is_whitelist else "黑名單"
        self._count_lbl.setText(f"已選取 {kind}：{n} 項")
