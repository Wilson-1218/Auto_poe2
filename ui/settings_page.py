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
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.display_utils import list_monitors
from core.env_diagnostics import DiagnosticItem, run_environment_diagnostics
from core.vigem_installer import VIGEM_RELEASES_PAGE
from ui.qt_utils import make_card, make_label, set_button_variant
from ui.vigem_install_dialog import VigemInstallDialog
from vision.minimap_palettes import user_palettes_dir

VIGEM_BUS_RELEASES_URL = VIGEM_RELEASES_PAGE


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
        on_toggle_hud_compact: Callable[[bool], None],
        on_reset_hud_pos: Callable[[], None],
        on_app_settings_changed: Callable[[], None] | None = None,
        on_open_bug_report: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_app_settings_changed = on_app_settings_changed
        self._loading_app_cfg = False
        self._diag_loaded = False
        self._saved_capture_monitor = "auto"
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

        self.hud_compact_cb = QCheckBox("極簡膠囊模式（僅顯示主控／跟隨／倒數／血盾，幾乎零遮擋）")
        self.hud_compact_cb.setChecked(False)
        self.hud_compact_cb.toggled.connect(on_toggle_hud_compact)
        hl.addWidget(self.hud_compact_cb)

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

        # ── 中排：顯示器擷取目標、前景視窗保護與系統匣常駐 ──
        guard_card = make_card("true")
        ggl = QVBoxLayout(guard_card)
        ggl.setContentsMargins(16, 12, 16, 12)
        ggl.setSpacing(8)
        ggl.addWidget(make_label("🪟 顯示器適配、前景保護與系統匣常駐", "h2"))

        mon_row = QHBoxLayout()
        mon_row.setSpacing(8)
        mon_row.addWidget(make_label("遊戲畫面擷取來源：", "muted"))
        self.monitor_combo = QComboBox()
        self.monitor_combo.setMinimumWidth(310)
        self.monitor_combo.currentIndexChanged.connect(lambda _: self._emit_app_cfg())
        mon_row.addWidget(self.monitor_combo)

        rescan_mon_btn = QPushButton("↻ 重掃螢幕")
        set_button_variant(rescan_mon_btn, "ghost")
        rescan_mon_btn.clicked.connect(self.refresh_monitor_list)
        mon_row.addWidget(rescan_mon_btn)
        mon_row.addStretch()
        ggl.addLayout(mon_row)
        self.refresh_monitor_list()

        self.focus_guard_cb = QCheckBox(
            "僅在 POE2 視窗為前景時運作（Alt+Tab 查市集／PoB 自動暫停跟隨、保命與連動巨集，切回即自動恢復）"
        )
        self.focus_guard_cb.toggled.connect(self._emit_app_cfg)
        ggl.addWidget(self.focus_guard_cb)

        kw_row = QHBoxLayout()
        kw_row.setSpacing(8)
        kw_row.addWidget(make_label("遊戲視窗標題關鍵字：", "muted"))
        self.focus_keyword_edit = QLineEdit("Path of Exile")
        self.focus_keyword_edit.setMaximumWidth(280)
        self.focus_keyword_edit.editingFinished.connect(self._emit_app_cfg)
        kw_row.addWidget(self.focus_keyword_edit)
        kw_row.addWidget(make_label("（逗號分隔多關鍵字，自動定位 POE2 視窗與前景保護）", "muted"))
        kw_row.addStretch()
        ggl.addLayout(kw_row)

        self.tray_min_cb = QCheckBox(
            "視窗最小化時收至右下角系統匣（不佔工作列，僅保留迷你 HUD 浮在遊戲畫面）"
        )
        self.tray_min_cb.toggled.connect(self._emit_app_cfg)
        ggl.addWidget(self.tray_min_cb)
        root.addWidget(guard_card)

        # ── 跨電腦系統環境一鍵體檢 ──
        diag_card = make_card("true")
        dl = QVBoxLayout(diag_card)
        dl.setContentsMargins(16, 12, 16, 12)
        dl.setSpacing(8)
        dh = QHBoxLayout()
        dh.addWidget(make_label("🩺 系統環境體檢（跨電腦相容檢查）", "h2"))
        dh.addStretch()
        self._install_vigem_btn = QPushButton("⚡ 一鍵安裝 ViGEmBus")
        set_button_variant(self._install_vigem_btn, "ghost")
        self._install_vigem_btn.clicked.connect(self._open_vigem_installer)
        dh.addWidget(self._install_vigem_btn)
        self._diag_btn = QPushButton("🔄 重新檢測")
        set_button_variant(self._diag_btn, "ghost")
        self._diag_btn.clicked.connect(self.refresh_diagnostics)
        dh.addWidget(self._diag_btn)
        if on_open_bug_report is not None:
            bug_btn = QPushButton("🐛 問題回報 / 診斷包")
            set_button_variant(bug_btn, "gold")
            bug_btn.setToolTip("一鍵打包去敏日誌與系統體檢（.zip）、複製摘要或開啟 GitHub Issue")
            bug_btn.clicked.connect(on_open_bug_report)
            dh.addWidget(bug_btn)
        dl.addLayout(dh)

        self._diag_container = QVBoxLayout()
        self._diag_container.setSpacing(5)
        self._diag_placeholder = make_label("點擊「重新檢測」檢查管理員權限、ViGEmBus 驅動、顯示器與模板狀態。", "muted")
        self._diag_container.addWidget(self._diag_placeholder)
        dl.addLayout(self._diag_container)
        root.addWidget(diag_card)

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
        link_row.setSpacing(8)
        auto_vg_btn = QPushButton("⚡ 一鍵自動安裝 ViGEmBus（離線隨附／官方校驗）")
        set_button_variant(auto_vg_btn, "gold")
        auto_vg_btn.clicked.connect(self._open_vigem_installer)
        link_row.addWidget(auto_vg_btn)

        vg_btn = QPushButton("🌐 手動下載頁（GitHub Releases）")
        set_button_variant(vg_btn, "ghost")
        vg_btn.clicked.connect(lambda: webbrowser.open(VIGEM_BUS_RELEASES_URL))
        link_row.addWidget(vg_btn)
        link_row.addStretch()
        gl.addLayout(link_row)

        root.addWidget(guide_card)
        root.addStretch()

    def refresh_monitor_list(self) -> None:
        prev_loading = self._loading_app_cfg
        self._loading_app_cfg = True
        try:
            cur_data = str(
                self.monitor_combo.currentData() or self._saved_capture_monitor or "auto"
            )
            self.monitor_combo.clear()
            self.monitor_combo.addItem(
                "自動偵測 POE2 視窗（推薦，支援多螢幕／720p–4K／21:9）", "auto"
            )
            for m in list_monitors():
                self.monitor_combo.addItem(m.label, m.target_key)
            matched = 0
            for i in range(self.monitor_combo.count()):
                if self.monitor_combo.itemData(i) == cur_data:
                    matched = i
                    break
            self.monitor_combo.setCurrentIndex(matched)
        finally:
            self._loading_app_cfg = prev_loading

    def ensure_diagnostics_loaded(self) -> None:
        if not self._diag_loaded:
            self.refresh_diagnostics()

    def refresh_diagnostics(self) -> None:
        self._diag_loaded = True
        kw = self.focus_keyword_edit.text().strip() or "Path of Exile"
        items = run_environment_diagnostics(game_window_keyword=kw)
        self._render_diagnostics(items)

    def _render_diagnostics(self, items: list[DiagnosticItem]) -> None:
        while self._diag_container.count():
            child = self._diag_container.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        style_map = {
            "ok": ("✓ 正常", "#4ADE80", "rgba(34,197,94,35)", "rgba(34,197,94,100)"),
            "warn": ("! 提示", "#FBBF24", "rgba(245,158,11,35)", "rgba(245,158,11,110)"),
            "error": ("✕ 缺少", "#F87171", "rgba(239,68,68,45)", "rgba(248,113,113,120)"),
        }
        for item in items:
            if item.key == "vigem":
                if item.status == "ok":
                    self._install_vigem_btn.setText("⚙ 重裝／修復 ViGEmBus")
                    set_button_variant(self._install_vigem_btn, "ghost")
                else:
                    self._install_vigem_btn.setText("⚡ 一鍵安裝 ViGEmBus")
                    set_button_variant(self._install_vigem_btn, "gold")
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 2, 0, 2)
            rl.setSpacing(10)

            txt, fg, bg, bd = style_map.get(item.status, style_map["warn"])
            badge = QLabel(txt)
            badge.setFixedSize(62, 22)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setStyleSheet(
                f"background: {bg}; color: {fg}; border: 1px solid {bd};"
                "border-radius: 4px; padding: 1px 4px; font-weight: 700; font-size: 11px;"
            )
            rl.addWidget(badge)

            title_lbl = QLabel(f"{item.title}：")
            title_lbl.setFixedWidth(124)
            title_lbl.setStyleSheet("color: #E2E8F0; font-weight: 600; font-size: 12px;")
            rl.addWidget(title_lbl)

            detail_txt = item.detail if not item.hint else f"{item.detail} — {item.hint}"
            det_lbl = QLabel(detail_txt)
            det_lbl.setWordWrap(True)
            det_lbl.setStyleSheet("color: #94A0B8; font-size: 12px;")
            rl.addWidget(det_lbl, 1)
            self._diag_container.addWidget(row_w)

    def load_app_settings(self, cfg: dict) -> None:
        self._loading_app_cfg = True
        try:
            self._saved_capture_monitor = str(cfg.get("capture_monitor", "auto") or "auto")
            matched = 0
            for i in range(self.monitor_combo.count()):
                if self.monitor_combo.itemData(i) == self._saved_capture_monitor:
                    matched = i
                    break
            self.monitor_combo.setCurrentIndex(matched)
            self.focus_guard_cb.setChecked(bool(cfg.get("only_when_game_focused", False)))
            self.focus_keyword_edit.setText(str(cfg.get("game_window_keyword", "Path of Exile")))
            self.tray_min_cb.setChecked(bool(cfg.get("minimize_to_tray", False)))
        finally:
            self._loading_app_cfg = False

    def collect_guard_settings(self) -> dict:
        return {
            "capture_monitor": str(self.monitor_combo.currentData() or "auto"),
            "only_when_game_focused": self.focus_guard_cb.isChecked(),
            "game_window_keyword": self.focus_keyword_edit.text().strip() or "Path of Exile",
            "minimize_to_tray": self.tray_min_cb.isChecked(),
        }

    def _emit_app_cfg(self) -> None:
        if not self._loading_app_cfg and self._on_app_settings_changed is not None:
            self._on_app_settings_changed()

    def _open_vigem_installer(self) -> None:
        dlg = VigemInstallDialog(self)
        dlg.exec()
        self.refresh_diagnostics()

    @staticmethod
    def _open_palettes_folder() -> None:
        folder = user_palettes_dir()
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(folder))
        except Exception:
            pass
