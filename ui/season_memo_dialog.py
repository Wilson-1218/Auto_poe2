"""
ui/season_memo_dialog.py
PySide6 Qt6 新賽季更新備忘視窗（可自由編輯檢查清單＋一鍵跳轉相關頁面＋自由記事本）。
"""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
    QDialog,
)

from core.profile_manager import ProfileManager
from ui.qt_utils import make_card, make_label, set_button_variant

_PAGE_NAMES: dict[str, str] = {
    "ritual": "祭祀",
    "craft": "做裝",
    "waystone": "換界石",
    "follow": "跟隨",
    "survival": "保命",
    "macros": "巨集",
    "settings": "設定",
}


class SeasonMemoDialog(QDialog):
    """新賽季開荒／改版前更新檢查清單與自由記事本（自動存檔）。"""

    def __init__(
        self,
        *,
        profile_manager: ProfileManager,
        on_navigate: Optional[Callable[[str], None]] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._profiles = profile_manager
        self._on_navigate = on_navigate
        self._rows: list[tuple[QWidget, QCheckBox, QLineEdit, str]] = []

        self.setWindowTitle("📋 新賽季更新備忘 & 檢查清單（可自由編輯）")
        self.resize(860, 660)
        self.setModal(True)

        self._build_ui()
        self._load_from_profile()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # 頂部標題與進度列
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label("📋 新賽季更新備忘（開季／大改版必查清單）", "h1"))
        self._progress_lbl = make_label("進度：0 / 0 項已完成", "gold")
        tcol.addWidget(self._progress_lbl)
        hdr.addLayout(tcol, 1)

        btn_uncheck = QPushButton("☐ 全部重置未勾選")
        set_button_variant(btn_uncheck, "ghost")
        btn_uncheck.setToolTip("新賽季開始時一鍵清除全部勾選狀態，保留文字內容")
        btn_uncheck.clicked.connect(self._uncheck_all)
        hdr.addWidget(btn_uncheck)

        btn_reset = QPushButton("↺ 還原預設範本")
        set_button_variant(btn_reset, "ghost")
        btn_reset.setToolTip("還原內建 10 項新賽季建議檢查項目與記事範本")
        btn_reset.clicked.connect(self._reset_to_defaults)
        hdr.addWidget(btn_reset)
        root.addLayout(hdr)

        # 上半：可捲動檢查清單卡片
        list_card = make_card("true")
        lcl = QVBoxLayout(list_card)
        lcl.setContentsMargins(12, 10, 12, 10)
        lcl.setSpacing(8)
        lcl.addWidget(
            make_label("✓ 檢查項目（每一項皆可直接改字、勾選、刪除，或點右側快速前往對應設定頁）", "muted")
        )

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumHeight(270)
        body = QWidget()
        self._list_layout = QVBoxLayout(body)
        self._list_layout.setContentsMargins(2, 2, 6, 2)
        self._list_layout.setSpacing(6)
        self._list_layout.addStretch()
        scroll.setWidget(body)
        lcl.addWidget(scroll, 1)

        add_row = QHBoxLayout()
        add_row.setSpacing(6)
        self._new_item_edit = QLineEdit()
        self._new_item_edit.setPlaceholderText("輸入自訂新賽季待辦事項（例：檢查新預兆價格、調整篩選器）按 Enter 或點 + 新增")
        self._new_item_edit.returnPressed.connect(self._add_new_item)
        add_row.addWidget(self._new_item_edit, 1)

        add_btn = QPushButton("+ 新增項目")
        set_button_variant(add_btn, "gold")
        add_btn.clicked.connect(self._add_new_item)
        add_row.addWidget(add_btn)
        lcl.addLayout(add_row)
        root.addWidget(list_card, 3)

        # 下半：自由編輯備忘記事本
        note_card = make_card("true")
        ncl = QVBoxLayout(note_card)
        ncl.setContentsMargins(12, 10, 12, 10)
        ncl.setSpacing(6)
        ncl.addWidget(make_label("📝 自由記事本（新季聯賽名、新通貨／預兆重點、流派與刷圖筆記）", "h2"))

        self._notes_edit = QPlainTextEdit()
        self._notes_edit.setMinimumHeight(130)
        self._notes_edit.setStyleSheet(
            "QPlainTextEdit {"
            "  background-color: #11141B; color: #E8ECF4; border: 1px solid #2E3646;"
            "  border-radius: 6px; padding: 8px; font-size: 13px;"
            "}"
            "QPlainTextEdit:focus { border-color: #D8A956; }"
        )
        ncl.addWidget(self._notes_edit, 1)
        root.addWidget(note_card, 2)

        # 底部按鈕列
        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addWidget(make_label("所有編輯會自動寫入設定檔，重啟程式不會遺失。", "muted"))
        foot.addStretch()
        cancel_btn = QPushButton("取消")
        set_button_variant(cancel_btn, "ghost")
        cancel_btn.clicked.connect(self.reject)
        foot.addWidget(cancel_btn)

        save_btn = QPushButton("💾 儲存備忘")
        set_button_variant(save_btn, "gold")
        save_btn.clicked.connect(self._save_and_close)
        foot.addWidget(save_btn)
        root.addLayout(foot)

    def _clear_rows(self) -> None:
        for w, _, _, _ in list(self._rows):
            w.hide()
            w.setParent(None)
            w.deleteLater()
        self._rows.clear()

    def _add_row(self, done: bool, text: str, page: str = "") -> None:
        w = QWidget()
        hl = QHBoxLayout(w)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(6)

        cb = QCheckBox("")
        cb.setChecked(bool(done))
        cb.toggled.connect(lambda _: self._update_progress())
        hl.addWidget(cb)

        edit = QLineEdit(text)
        edit.setPlaceholderText("輸入檢查項目內容…")
        hl.addWidget(edit, 1)

        if page and page in _PAGE_NAMES and self._on_navigate is not None:
            go_btn = QPushButton(f"前往{_PAGE_NAMES[page]} →")
            set_button_variant(go_btn, "ghost")
            go_btn.setToolTip(f"自動儲存備忘並跳轉至「{_PAGE_NAMES[page]}」頁面")
            go_btn.clicked.connect(lambda _c=False, pk=page: self._jump_to_page(pk))
            hl.addWidget(go_btn)

        rm_btn = QPushButton("✕")
        rm_btn.setFixedSize(28, 28)
        set_button_variant(rm_btn, "icon")
        rm_btn.setToolTip("刪除此項目")
        entry = (w, cb, edit, page)
        rm_btn.clicked.connect(lambda _c=False, e=entry: self._remove_row(e))
        hl.addWidget(rm_btn)

        self._rows.append(entry)
        # 插入於 stretch 之前
        self._list_layout.insertWidget(max(0, self._list_layout.count() - 1), w)
        self._update_progress()

    def _remove_row(self, entry) -> None:
        if entry in self._rows:
            self._rows.remove(entry)
            w = entry[0]
            w.hide()
            w.setParent(None)
            w.deleteLater()
            self._update_progress()

    def _add_new_item(self) -> None:
        txt = self._new_item_edit.text().strip()
        if not txt:
            return
        self._add_row(False, txt, "")
        self._new_item_edit.clear()

    def _load_from_profile(self) -> None:
        memo = self._profiles.get_season_memo()
        self._clear_rows()
        for row in memo.get("checklist") or []:
            if isinstance(row, dict):
                self._add_row(
                    bool(row.get("done", False)),
                    str(row.get("text", "")),
                    str(row.get("page", "")),
                )
        self._notes_edit.setPlainText(str(memo.get("notes", "")))
        self._update_progress()

    def _collect_memo(self) -> dict:
        items = []
        for _, cb, edit, page in self._rows:
            txt = edit.text().strip()
            if txt:
                items.append({"done": cb.isChecked(), "text": txt, "page": page})
        return {
            "checklist": items,
            "notes": self._notes_edit.toPlainText(),
        }

    def _update_progress(self) -> None:
        total = len(self._rows)
        done = sum(1 for _, cb, _, _ in self._rows if cb.isChecked())
        self._progress_lbl.setText(f"準備進度：{done} / {total} 項已完成")

    def _uncheck_all(self) -> None:
        for _, cb, _, _ in self._rows:
            cb.setChecked(False)
        self._update_progress()

    def _reset_to_defaults(self) -> None:
        self._clear_rows()
        defaults = ProfileManager._SEASON_MEMO_DEFAULTS
        for row in defaults["checklist"]:
            self._add_row(bool(row["done"]), str(row["text"]), str(row["page"]))
        self._notes_edit.setPlainText(str(defaults["notes"]))
        self._update_progress()

    def _jump_to_page(self, page_key: str) -> None:
        self._profiles.set_season_memo(self._collect_memo(), persist=True)
        self.accept()
        if self._on_navigate is not None:
            self._on_navigate(page_key)

    def _save_and_close(self) -> None:
        self._profiles.set_season_memo(self._collect_memo(), persist=True)
        self.accept()
