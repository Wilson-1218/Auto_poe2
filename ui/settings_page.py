"""
ui/settings_page.py
設定檔管理（profiles.json）、迷你 HUD 控制、小地圖配色目錄與快速使用教學。
"""

from __future__ import annotations

import os
import webbrowser
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ui.qt_utils import make_card, make_label, set_button_variant
from vision.minimap_palettes import user_palettes_dir

VIGEM_BUS_RELEASES_URL = "https://github.com/ViGEm/ViGEmBus/releases/latest"


class SettingsPage(QWidget):
    """集中管理設定檔、迷你 HUD 行為、自訂配色與快速入門教學。"""

    def __init__(
        self,
        *,
        on_save_all: Callable[[], None],
        on_reload_profile: Callable[[], None],
        on_export_profile: Callable[[], None],
        on_import_profile: Callable[[], None],
        on_toggle_hud_visible: Callable[[bool], None],
        on_toggle_hud_click_through: Callable[[bool], None],
        on_reset_hud_pos: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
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

        root.addWidget(make_label("設定、迷你 HUD 與使用說明", "h1"))
        root.addWidget(
            make_label("設定檔備份、遊戲內懸浮 HUD 行為與系統依賴檢查", "muted")
        )

        # ── 上排雙卡：設定檔管理 + 迷你 HUD 設定 ──
        top_grid = QGridLayout()
        top_grid.setSpacing(12)

        prof_card = make_card("true")
        pl = QVBoxLayout(prof_card)
        pl.setContentsMargins(16, 14, 16, 14)
        pl.setSpacing(10)
        pl.addWidget(make_label("📁 設定檔管理（config/profiles.json）", "h2"))
        pdesc = make_label(
            "所有按鍵映射、巨集槽位、跟隨參數與熱鍵皆儲存於此，可隨時匯出備份。",
            "muted",
        )
        pdesc.setWordWrap(True)
        pl.addWidget(pdesc)

        bgrid = QGridLayout()
        bgrid.setSpacing(8)
        save_btn = QPushButton("💾 儲存所有設定")
        set_button_variant(save_btn, "gold")
        save_btn.clicked.connect(on_save_all)
        bgrid.addWidget(save_btn, 0, 0)

        reload_btn = QPushButton("↻ 重新載入設定檔")
        reload_btn.clicked.connect(on_reload_profile)
        bgrid.addWidget(reload_btn, 0, 1)

        exp_btn = QPushButton("匯出備份 JSON…")
        set_button_variant(exp_btn, "ghost")
        exp_btn.clicked.connect(on_export_profile)
        bgrid.addWidget(exp_btn, 1, 0)

        imp_btn = QPushButton("匯入設定 JSON…")
        set_button_variant(imp_btn, "ghost")
        imp_btn.clicked.connect(on_import_profile)
        bgrid.addWidget(imp_btn, 1, 1)
        pl.addLayout(bgrid)

        pal_btn = QPushButton("📂 開啟自訂小地圖配色資料夾")
        set_button_variant(pal_btn, "ghost")
        pal_btn.clicked.connect(self._open_palettes_folder)
        pl.addWidget(pal_btn)
        top_grid.addWidget(prof_card, 0, 0)

        hud_card = make_card("true")
        hl = QVBoxLayout(hud_card)
        hl.setContentsMargins(16, 14, 16, 14)
        hl.setSpacing(10)
        hl.addWidget(make_label("🖥 遊戲內迷你置頂 HUD", "h2"))
        hdesc = make_label(
            "無邊框視窗模式遊玩 POE2 時，可即時在螢幕角落顯示模擬、目前主控（P1/P2）、跟隨與巨集狀態。",
            "muted",
        )
        hdesc.setWordWrap(True)
        hl.addWidget(hdesc)

        self.hud_show_cb = QCheckBox("顯示迷你置頂 HUD 條（未鎖定時可左鍵拖曳）")
        self.hud_show_cb.setChecked(True)
        self.hud_show_cb.toggled.connect(on_toggle_hud_visible)
        hl.addWidget(self.hud_show_cb)

        self.hud_pass_cb = QCheckBox("開啟滑鼠穿透（遊戲內不誤觸 HUD）")
        self.hud_pass_cb.setChecked(False)
        self.hud_pass_cb.toggled.connect(on_toggle_hud_click_through)
        hl.addWidget(self.hud_pass_cb)

        reset_row = QHBoxLayout()
        reset_hud = QPushButton("重設 HUD 至左上角")
        set_button_variant(reset_hud, "ghost")
        reset_hud.clicked.connect(on_reset_hud_pos)
        reset_row.addWidget(reset_hud)
        reset_row.addStretch()
        hl.addLayout(reset_row)
        hl.addStretch()
        top_grid.addWidget(hud_card, 0, 1)
        top_grid.setColumnStretch(0, 1)
        top_grid.setColumnStretch(1, 1)

        root.addLayout(top_grid)

        # ── 快速使用教學與系統依賴 ──
        guide_card = make_card("true")
        gl = QVBoxLayout(guide_card)
        gl.setContentsMargins(16, 14, 16, 14)
        gl.setSpacing(8)
        gl.addWidget(make_label("📖 Auto_POE2 2.0 快速上手指南", "h2"))

        steps_text = (
            "1. 確認已安裝並執行 ViGEm Bus Driver，建議以「系統管理員身分」啟動本程式以確保全域熱鍵穩定。\n"
            "2. 點擊左側「▶ 啟動模擬」建立 2 支虛擬 Xbox 360 手把（P1 / P2）。\n"
            "3. 前往「🎮 控制器映射」可直接點擊互動手把圖（含背鍵 P1/P2）綁定按鈕或套用預設。\n"
            "4. 按切換主控熱鍵（預設 F9）可一鍵在 P1 與 P2 之間切換實體手把控制，同時自動切換「🧭 自動跟隨 v2」方向（P2→P1 或 P1→P2）。\n"
            "5. 前往「🎬 巨集中心 v2」使用 P1/P2 雙軌並行時間軸、實體手把即時錄製與四種觸發模式（單次／循環／按住連發／週期倒數）；巨集作用於副手時會短暫禮讓跟隨並在結束後自動恢復。"
        )
        lbl = QLabel(steps_text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #CBD5E1; line-height: 1.6;")
        gl.addWidget(lbl)

        link_row = QHBoxLayout()
        vg_btn = QPushButton("⬇ 下載 ViGEm Bus Driver（GitHub Releases）")
        set_button_variant(vg_btn, "ghost")
        vg_btn.clicked.connect(lambda: webbrowser.open(VIGEM_BUS_RELEASES_URL))
        link_row.addWidget(vg_btn)
        link_row.addStretch()
        gl.addLayout(link_row)

        root.addWidget(guide_card)
        root.addStretch()

    @staticmethod
    def _open_palettes_folder() -> None:
        folder = user_palettes_dir()
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(folder))
        except Exception:
            pass
