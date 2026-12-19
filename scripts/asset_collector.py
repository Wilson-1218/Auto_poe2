"""
scripts/asset_collector.py
Auto_POE2 跨電腦快速校準精靈 ＆ 新賽季素材收集小工具（獨立運行、免啟動 ViGEmBus 虛擬手把）：

Tab 1 — 🎯 跨電腦快速校準（換電腦 1 分鐘即調即用）：
  - 本機環境快檢（管理員 / ViGEmBus / POE2 視窗 / 手把）＋ 血盾球即時辨識驗證
  - 目標螢幕選擇（多螢幕適配）
  - 導引式 F3 連點校準全部 25 項可變座標（倉庫 4 頁籤、4 大網格兩點校準、祭祀 3 按鈕、通貨與預兆槽、小地圖框）
  - 一鍵「✅ 立即套用到本機」寫入 config/machine_calibration.json 並同步 config/profiles.json（支援匯出／匯入）

Tab 2 — 📸 新賽季素材收集（無損 PNG / 物品原文 / 線上資料庫同步）：
  - F2：無損原始 PNG 截圖（依新季清單分類命名，可自動跳下一項）
  - F3：記滑鼠座標＋RGB/HSV 取色＋2× 紅十字放大圖（points.json）
  - F4：一鍵抓取游標下遊戲物品原文（自動 Ctrl+Alt+C、解析並去重寫入 items_samples.txt）
  - 一鍵同步官方繁中詞綴庫與 poe2scout 市價，輸出 manifest.md 總覽

啟動方式：雙擊專案根目錄 collect_assets.bat，或執行 python scripts/asset_collector.py
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

# 確保從任意工作目錄執行都能匯入專案模組
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import cv2  # noqa: E402
from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.asset_collector_core import (  # noqa: E402
    SEASON_CAPTURE_PRESETS,
    SeasonAssetSession,
    normalize_to_1080p,
)
from core.bug_report import reveal_in_file_manager  # noqa: E402
from core.calibration_store import (  # noqa: E402
    CALIBRATION_ITEMS,
    CALIBRATION_SPEC_MAP,
    CalibrationItemSpec,
    apply_calibration_to_profile,
    compute_grid_1080_from_two_corners,
    compute_rect_1080_from_two_corners,
    empty_calibration_data,
    load_machine_calibration,
    save_machine_calibration,
)
from core.display_utils import (  # noqa: E402
    REF_SCREEN_H,
    REF_SCREEN_W,
    list_monitors,
    resolve_capture_rect,
)
from core.env_diagnostics import run_environment_diagnostics  # noqa: E402
from core.feedback_sound import (  # noqa: E402
    play_follow_on,
    play_macro_off,
    play_macro_on,
    play_switch_to_p1,
    play_switch_to_p2,
)
from core.mk_automation import (  # noqa: E402
    MKAutomationController,
    get_clipboard_text,
    get_cursor_pos,
    set_clipboard_text,
)
from core.poe2_mod_db import Poe2ModDatabase  # noqa: E402
from core.poe2_price_db import Poe2PriceDatabase  # noqa: E402
from core.screen_capture import FastScreenCapture  # noqa: E402
from ui.qt_utils import (  # noqa: E402
    MainThreadDispatcher,
    load_app_icon,
    make_card,
    make_label,
    set_button_variant,
)
from ui.theme import APP_STYLESHEET  # noqa: E402
from vision.vital_globe_detector import analyze_globe_in_frame  # noqa: E402

_CALIB_GROUPS: list[tuple[str, str]] = [
    ("all", "全部項目"),
    ("stash_tabs", "📁 倉庫 4 頁籤"),
    ("grids", "📐 網格兩點校準"),
    ("ritual_btns", "🕯 祭祀 3 按鈕"),
    ("currency_omens", "🔨 通貨與預兆槽"),
    ("minimap", "🧭 小地圖框"),
]


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def _copy_hovered_poe2_item_text() -> str:
    """不移動滑鼠、直接送出 Ctrl+Alt+C 並讀取 POE2 遊戲物品原文。"""
    sentinel = "__AUTO_POE2_COLLECTOR_EMPTY__"
    set_clipboard_text(sentinel)
    stop_evt = threading.Event()
    mk = MKAutomationController(
        stop_event=stop_evt,
        require_game_focus=False,
        failsafe_move_px=99999.0,
    )
    mk._send_key_vk(0x11, key_up=False)  # Ctrl
    mk._send_key_vk(0x12, key_up=False)  # Alt
    mk._send_key_vk(0x43, key_up=False)  # C
    time.sleep(0.025)
    mk._send_key_vk(0x43, key_up=True)
    mk._send_key_vk(0x12, key_up=True)
    mk._send_key_vk(0x11, key_up=True)

    deadline = time.perf_counter() + 0.25
    while time.perf_counter() < deadline:
        txt = get_clipboard_text(retries=2)
        if txt and txt != sentinel:
            return txt
        time.sleep(0.015)
    return ""


class AssetCollectorWindow(QMainWindow):
    """跨電腦快速校準精靈 ＆ 新賽季素材收集獨立小視窗。"""

    def __init__(
        self,
        *,
        session_dir: Path | None = None,
        calib_path: Path | None = None,
    ) -> None:
        super().__init__()
        self._session = SeasonAssetSession(session_dir)
        self._calib_path = calib_path
        self._calib_data: dict[str, Any] = load_machine_calibration(
            calib_path, force_reload=True
        )
        self._pending_2pt_key: str | None = None
        self._pending_2pt_first: tuple[int, int] | None = None
        self._visible_calib_keys: list[str] = []

        self._capture = FastScreenCapture(prefer_dxgi=False)
        self._dispatcher = MainThreadDispatcher(self)
        self._hotkeys_registered: list[object] = []
        self._db_busy = False

        self.setWindowTitle("Auto_POE2 — 跨電腦快速校準精靈 ＆ 新賽季素材收集器")
        self.setMinimumSize(820, 680)
        self.resize(900, 720)
        ico = load_app_icon()
        if not ico.isNull():
            self.setWindowIcon(ico)

        self._build_ui()
        self._refresh_counts()
        self._rebuild_calib_table()
        self._register_hotkeys()

        self._cursor_timer = QTimer(self)
        self._cursor_timer.setInterval(100)
        self._cursor_timer.timeout.connect(self._poll_cursor_readout)
        self._cursor_timer.start()

    # ── UI 建構 ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # ── 頂部標題與全域控制列 ──
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label("🚀 Auto_POE2 跨電腦校準精靈 ＆ 新賽季素材收集器", "h1"))
        tcol.addWidget(
            make_label(
                "換新電腦用分頁 1 一鍵校準全部可變點位即套即用 · 新賽季改版用分頁 2 收集無損圖與物品樣本",
                "muted",
            )
        )
        hdr.addLayout(tcol, 1)

        self._topmost_cb = QCheckBox("📌 置頂")
        self._topmost_cb.setToolTip("讓此視窗保持浮在最上層（雙螢幕放副螢幕時可取消）")
        self._topmost_cb.toggled.connect(self._toggle_topmost)
        hdr.addWidget(self._topmost_cb)

        self._hk_enable_cb = QCheckBox("全域熱鍵 F2/F3/F4")
        self._hk_enable_cb.setChecked(True)
        self._hk_enable_cb.setToolTip("勾選後在遊戲內按 F2 截圖 / F3 校準或取點 / F4 抓物品原文")
        self._hk_enable_cb.toggled.connect(self._on_hk_toggle)
        hdr.addWidget(self._hk_enable_cb)
        root.addLayout(hdr)

        # ── 即時游標座標＋目前熱鍵路由提示條 ──
        status_strip = make_card("true")
        sl = QHBoxLayout(status_strip)
        sl.setContentsMargins(12, 6, 12, 6)
        sl.setSpacing(10)
        self._hk_mode_lbl = make_label("🎯 F3 作用中：校準目前選取項目", "gold")
        sl.addWidget(self._hk_mode_lbl)
        sl.addStretch()
        self._cursor_lbl = make_label("游標：(0, 0) → 1080p (0, 0)", "muted")
        self._cursor_lbl.setStyleSheet("font-family: Consolas; color: #94A3B8; font-size: 12px;")
        sl.addWidget(self._cursor_lbl)
        root.addWidget(status_strip)

        # ── 雙分頁主體 ──
        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_calibration_tab(), "🎯 跨電腦快速校準（即調即用）")
        self._tabs.addTab(self._build_collector_tab(), "📸 新賽季素材收集（截圖 / 物品 / DB）")
        self._tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self._tabs, 1)

    def _build_calibration_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 10, 8, 8)
        lay.setSpacing(10)

        # 1. 本機環境＋螢幕＋血球即測卡
        env_card = make_card("true")
        el = QVBoxLayout(env_card)
        el.setContentsMargins(12, 10, 12, 10)
        el.setSpacing(8)

        r1 = QHBoxLayout()
        r1.setSpacing(8)
        r1.addWidget(make_label("目標螢幕：", "muted"))
        self._mon_combo = QComboBox()
        self._mon_combo.setMinimumWidth(240)
        self._mon_combo.setMinimumHeight(30)
        self._mon_combo.addItem("自動偵測 POE2 遊戲視窗（推薦）", "auto")
        for m in list_monitors():
            self._mon_combo.addItem(m.label, m.target_key)
        saved_mon = str(self._calib_data.get("capture_monitor") or "auto")
        idx = self._mon_combo.findData(saved_mon)
        if idx >= 0:
            self._mon_combo.setCurrentIndex(idx)
        self._mon_combo.currentIndexChanged.connect(self._on_monitor_changed)
        r1.addWidget(self._mon_combo)

        diag_btn = QPushButton("🩺 檢測本機環境")
        set_button_variant(diag_btn, "ghost")
        diag_btn.setToolTip("一鍵確認管理員權限、ViGEmBus 驅動、POE2 視窗解析度與手把")
        diag_btn.clicked.connect(self._on_run_env_check)
        r1.addWidget(diag_btn)

        globe_btn = QPushButton("🩸 驗證血盾球偵測")
        set_button_variant(globe_btn, "ghost")
        globe_btn.setToolTip("立即截取遊戲畫面，測試此電腦解析度下 P1/P2 血量與護盾辨識是否準確")
        globe_btn.clicked.connect(self._on_test_globes)
        r1.addWidget(globe_btn)
        r1.addStretch()
        el.addLayout(r1)

        self._env_result_lbl = make_label(
            "提示：在新電腦首次設定時，先點「🩺 檢測本機環境」確認驅動與視窗，再開 POE2 測試血球與校準下方點位。",
            "muted",
        )
        self._env_result_lbl.setWordWrap(True)
        el.addWidget(self._env_result_lbl)
        lay.addWidget(env_card)

        # 2. 群組篩選＋導引提示橫幅
        f_row = QHBoxLayout()
        f_row.setSpacing(8)
        f_row.addWidget(make_label("篩選模組：", "muted"))
        self._group_combo = QComboBox()
        self._group_combo.setMinimumWidth(180)
        self._group_combo.setMinimumHeight(28)
        for g_key, g_lbl in _CALIB_GROUPS:
            self._group_combo.addItem(g_lbl, g_key)
        self._group_combo.currentIndexChanged.connect(self._rebuild_calib_table)
        f_row.addWidget(self._group_combo)

        self._calib_auto_next_cb = QCheckBox("F3 錄完自動跳下一項（導引連點模式）")
        self._calib_auto_next_cb.setChecked(True)
        f_row.addWidget(self._calib_auto_next_cb)
        f_row.addStretch()

        self._calib_progress_lbl = make_label("已校準 0 / 25 項", "gold")
        f_row.addWidget(self._calib_progress_lbl)
        lay.addLayout(f_row)

        self._guide_banner = QLabel("選取下方任一項目，切回 POE2 把游標移到目標位置按 F3 即可自動記錄。")
        self._guide_banner.setWordWrap(True)
        self._guide_banner.setStyleSheet(
            "background: rgba(216,169,86,28); color: #F3D18E; "
            "border: 1px solid rgba(216,169,86,110); border-radius: 7px; "
            "padding: 8px 12px; font-weight: 600; font-size: 12px;"
        )
        lay.addWidget(self._guide_banner)

        # 3. 可變數據校準總表
        self._calib_table = QTableWidget(0, 4)
        self._calib_table.setHorizontalHeaderLabels(["分類", "校準項目", "目前 1080p 數值", "狀態"])
        self._calib_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._calib_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._calib_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._calib_table.verticalHeader().setVisible(False)
        hdr_v = self._calib_table.horizontalHeader()
        hdr_v.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr_v.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr_v.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr_v.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._calib_table.currentCellChanged.connect(self._on_calib_row_selected)
        lay.addWidget(self._calib_table, 1)

        # 4. 底部套用與匯入／匯出列
        b_row = QHBoxLayout()
        b_row.setSpacing(8)

        apply_btn = QPushButton("✅ 立即套用到本機 Auto_POE2")
        set_button_variant(apply_btn, "gold")
        apply_btn.setMinimumHeight(36)
        apply_btn.setToolTip(
            "儲存至 config/machine_calibration.json 並同步更新 config/profiles.json（主程式自動讀取生效）"
        )
        apply_btn.clicked.connect(self.action_apply_calibration)
        b_row.addWidget(apply_btn)

        rec_btn = QPushButton("🎯 立即記錄此項 [F3]")
        set_button_variant(rec_btn, "ghost")
        rec_btn.setMinimumHeight(36)
        rec_btn.clicked.connect(self.action_calibrate_selected)
        b_row.addWidget(rec_btn)

        clr_one_btn = QPushButton("↺ 重設此項")
        set_button_variant(clr_one_btn, "ghost")
        clr_one_btn.setMinimumHeight(36)
        clr_one_btn.clicked.connect(self._on_reset_selected_calib)
        b_row.addWidget(clr_one_btn)

        b_row.addStretch()

        exp_btn = QPushButton("📤 匯出…")
        set_button_variant(exp_btn, "ghost")
        exp_btn.setMinimumHeight(36)
        exp_btn.setToolTip("將此台電腦的校準檔匯出為 JSON（方便帶到同解析度電腦共用）")
        exp_btn.clicked.connect(self._on_export_calib)
        b_row.addWidget(exp_btn)

        imp_btn = QPushButton("📥 匯入…")
        set_button_variant(imp_btn, "ghost")
        imp_btn.setMinimumHeight(36)
        imp_btn.clicked.connect(self._on_import_calib)
        b_row.addWidget(imp_btn)

        clr_all_btn = QPushButton("↺ 全部還原預設")
        set_button_variant(clr_all_btn, "danger")
        clr_all_btn.setMinimumHeight(36)
        clr_all_btn.clicked.connect(self._on_reset_all_calib)
        b_row.addWidget(clr_all_btn)
        lay.addLayout(b_row)

        return page

    def _build_collector_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 10, 8, 8)
        lay.setSpacing(10)

        # 輸出資料夾快捷列
        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        top_row.addWidget(
            make_label(f"素材包目錄：{self._session.root}（自動忽略於 Git）", "muted"), 1
        )
        self._counts_lbl = make_label("截圖 0 · 點位 0 · 物品 0", "gold")
        top_row.addWidget(self._counts_lbl)

        open_dir_btn = QPushButton("📂 開啟素材包")
        set_button_variant(open_dir_btn, "ghost")
        open_dir_btn.clicked.connect(lambda: reveal_in_file_manager(self._session.root))
        top_row.addWidget(open_dir_btn)

        copy_dir_btn = QPushButton("📋 複製路徑（貼給 AI）")
        set_button_variant(copy_dir_btn, "gold")
        copy_dir_btn.clicked.connect(self._copy_session_path)
        top_row.addWidget(copy_dir_btn)
        lay.addLayout(top_row)

        # 預設分類設定卡
        cfg_card = make_card("true")
        cl = QVBoxLayout(cfg_card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(8)

        r2 = QHBoxLayout()
        r2.setSpacing(8)
        r2.addWidget(make_label("預設項目：", "muted"))
        self._preset_combo = QComboBox()
        self._preset_combo.setMinimumWidth(260)
        self._preset_combo.setMinimumHeight(30)
        for cat, tag, label in SEASON_CAPTURE_PRESETS:
            self._preset_combo.addItem(label, (cat, tag))
        self._preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        r2.addWidget(self._preset_combo)

        r2.addWidget(make_label("標籤 / 檔名：", "muted"))
        self._tag_edit = QLineEdit(SEASON_CAPTURE_PRESETS[0][1])
        self._tag_edit.setMinimumHeight(30)
        self._tag_edit.setPlaceholderText("例如：點金石位置、延後按鈕、T15 換界石…")
        r2.addWidget(self._tag_edit, 1)
        cl.addLayout(r2)

        self._auto_next_cb = QCheckBox("F2 拍完自動跳下一個預設項目（逛一圈倉庫超快）")
        self._auto_next_cb.setChecked(True)
        cl.addWidget(self._auto_next_cb)
        lay.addWidget(cfg_card)

        # 快速動作列
        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        btn_shot = QPushButton("📸 無損截圖 [F2]")
        set_button_variant(btn_shot, "gold")
        btn_shot.setMinimumHeight(34)
        btn_shot.clicked.connect(self.action_capture_screenshot)
        act_row.addWidget(btn_shot, 1)

        btn_pt = QPushButton("🎯 記點位＋取色＋紅十字圖 [F3]")
        set_button_variant(btn_pt, "ghost")
        btn_pt.setMinimumHeight(34)
        btn_pt.clicked.connect(self.action_record_point)
        act_row.addWidget(btn_pt, 1)

        btn_item = QPushButton("📜 抓游標物品原文 [F4]")
        set_button_variant(btn_item, "ghost")
        btn_item.setMinimumHeight(34)
        btn_item.clicked.connect(self.action_capture_hovered_item)
        act_row.addWidget(btn_item, 1)

        btn_clip = QPushButton("📋 收錄剪貼簿")
        set_button_variant(btn_clip, "ghost")
        btn_clip.setMinimumHeight(34)
        btn_clip.clicked.connect(self.action_capture_existing_clipboard)
        act_row.addWidget(btn_clip)
        lay.addLayout(act_row)

        # 線上資料庫一鍵同步
        db_card = make_card("true")
        dl = QHBoxLayout(db_card)
        dl.setContentsMargins(12, 8, 12, 8)
        dl.setSpacing(8)
        dl.addWidget(make_label("🌐 新賽季資料庫同步：", "h2"))

        self._sync_mod_btn = QPushButton("🔄 更新官方繁中詞綴庫")
        set_button_variant(self._sync_mod_btn, "ghost")
        self._sync_mod_btn.clicked.connect(self._on_sync_mods)
        dl.addWidget(self._sync_mod_btn)

        self._sync_price_btn = QPushButton("💰 更新 poe2scout 市價")
        set_button_variant(self._sync_price_btn, "ghost")
        self._sync_price_btn.clicked.connect(self._on_sync_prices)
        dl.addWidget(self._sync_price_btn)

        self._db_status_lbl = make_label("就緒", "muted")
        dl.addWidget(self._db_status_lbl, 1)
        lay.addWidget(db_card)

        # 即時收集紀錄列表
        lay.addWidget(make_label("📋 素材收集紀錄（自動更新 manifest.md）", "h2"))
        self._log_list = QListWidget()
        self._log_list.setStyleSheet(
            "QListWidget { font-family: Consolas, 'Microsoft JhengHei'; font-size: 12px; }"
        )
        lay.addWidget(self._log_list, 1)
        self._append_feed(
            "就緒！切回 POE2 遊戲後按 F2（無損截圖）/ F3（依所在分頁校準或取色）/ F4（抓物品原文）。"
        )
        return page

    # ── 分頁與熱鍵路由 ────────────────────────────────────────────────

    def _on_tab_changed(self, idx: int) -> None:
        self._pending_2pt_key = None
        self._pending_2pt_first = None
        if idx == 0:
            self._hk_mode_lbl.setText("🎯 F3 作用中：校準目前選取的可變點位／網格")
            self._update_guide_banner()
        else:
            self._hk_mode_lbl.setText("📸 F3 作用中：記錄原始點位＋RGB/HSV 取色＋紅十字對照圖")

    def _active_capture_target(self) -> str:
        return str(self._mon_combo.currentData() or "auto")

    def _on_monitor_changed(self) -> None:
        self._calib_data["capture_monitor"] = self._active_capture_target()

    def _toggle_topmost(self, checked: bool) -> None:
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        self.show()

    def _poll_cursor_readout(self) -> None:
        if not self.isVisible():
            return
        x, y = get_cursor_pos()
        rect = resolve_capture_rect(
            self._active_capture_target(), game_keyword="Path of Exile"
        )
        x1080, y1080, _, _ = normalize_to_1080p(x, y, rect)
        self._cursor_lbl.setText(
            f"游標：({x}, {y}) → 1080p ({x1080}, {y1080}) [{rect['width']}×{rect['height']}]"
        )

    def _register_hotkeys(self) -> None:
        self._unregister_hotkeys()
        if not self._hk_enable_cb.isChecked():
            return
        try:
            import keyboard

            self._hotkeys_registered.append(
                keyboard.add_hotkey(
                    "f2",
                    lambda: self._dispatcher.post(self.action_capture_screenshot),
                    suppress=False,
                )
            )
            self._hotkeys_registered.append(
                keyboard.add_hotkey(
                    "f3",
                    lambda: self._dispatcher.post(self._on_f3_hotkey),
                    suppress=False,
                )
            )
            self._hotkeys_registered.append(
                keyboard.add_hotkey(
                    "f4",
                    lambda: self._dispatcher.post(self.action_capture_hovered_item),
                    suppress=False,
                )
            )
        except Exception as exc:
            self._append_feed(f"⚠ 全域熱鍵註冊失敗（請嘗試以系統管理員啟動）：{exc}")

    def _unregister_hotkeys(self) -> None:
        if not self._hotkeys_registered:
            return
        try:
            import keyboard

            for hk in self._hotkeys_registered:
                try:
                    keyboard.remove_hotkey(hk)
                except Exception:
                    pass
        except Exception:
            pass
        self._hotkeys_registered.clear()

    def _on_hk_toggle(self, checked: bool) -> None:
        if checked:
            self._register_hotkeys()
            self._append_feed("✓ 已啟用遊戲內全域熱鍵（F2 / F3 / F4）")
        else:
            self._unregister_hotkeys()
            self._append_feed("⏸ 已暫停全域熱鍵")

    def _on_f3_hotkey(self) -> None:
        if self._tabs.currentIndex() == 0:
            self.action_calibrate_selected()
        else:
            self.action_record_point()

    # ── Tab 1：跨電腦快速校準精靈邏輯 ─────────────────────────────────

    def _get_calib_value(self, spec: CalibrationItemSpec) -> tuple[Any, bool]:
        """回傳 (目前值, 是否為已校準自訂值)。"""
        if spec.kind == "point":
            pts = self._calib_data.get("points_1080") or {}
            if spec.key in pts and isinstance(pts[spec.key], (list, tuple)) and len(pts[spec.key]) >= 2:
                return (int(pts[spec.key][0]), int(pts[spec.key][1])), True
            return spec.default_value, False
        if spec.kind == "grid_2pt":
            gname = spec.key.split(".", 1)[1]
            grids = self._calib_data.get("grids_1080") or {}
            if gname in grids and isinstance(grids[gname], dict):
                return grids[gname], True
            return spec.default_value, False
        mm = self._calib_data.get("minimap_region")
        if isinstance(mm, dict) and all(k in mm for k in ("left", "top", "width", "height")):
            return mm, True
        return spec.default_value, False

    @staticmethod
    def _format_calib_value(spec: CalibrationItemSpec, val: Any) -> str:
        if spec.kind == "point" and isinstance(val, (list, tuple)):
            return f"({val[0]}, {val[1]})"
        if isinstance(val, dict):
            return f"x={val.get('left', 0)}, y={val.get('top', 0)}, {val.get('width', 0)}×{val.get('height', 0)}"
        return str(val)

    def _rebuild_calib_table(self) -> None:
        grp = str(self._group_combo.currentData() or "all")
        prev_key = self._selected_calib_key()
        items = [it for it in CALIBRATION_ITEMS if grp == "all" or it.group == grp]
        self._visible_calib_keys = [it.key for it in items]

        self._calib_table.blockSignals(True)
        try:
            self._calib_table.setRowCount(len(items))
            select_row = 0
            for row, spec in enumerate(items):
                val, is_custom = self._get_calib_value(spec)
                if spec.key == prev_key:
                    select_row = row

                c0 = QTableWidgetItem(spec.group_label)
                c1 = QTableWidgetItem(spec.title)
                c2 = QTableWidgetItem(self._format_calib_value(spec, val))
                c3 = QTableWidgetItem("✓ 已校準" if is_custom else "內建預設")
                c3.setForeground(QColor("#4ADE80" if is_custom else "#94A3B8"))
                self._calib_table.setItem(row, 0, c0)
                self._calib_table.setItem(row, 1, c1)
                self._calib_table.setItem(row, 2, c2)
                self._calib_table.setItem(row, 3, c3)
            if items:
                self._calib_table.selectRow(select_row)
                self._calib_table.setCurrentCell(select_row, 0)
        finally:
            self._calib_table.blockSignals(False)

        total_custom = sum(1 for it in CALIBRATION_ITEMS if self._get_calib_value(it)[1])
        self._calib_progress_lbl.setText(f"已校準 {total_custom} / {len(CALIBRATION_ITEMS)} 項")
        self._update_guide_banner()

    def _selected_calib_key(self) -> str | None:
        row = self._calib_table.currentRow()
        if 0 <= row < len(self._visible_calib_keys):
            return self._visible_calib_keys[row]
        return None

    def _on_calib_row_selected(self, *_args) -> None:
        key = self._selected_calib_key()
        if key != self._pending_2pt_key:
            self._pending_2pt_key = None
            self._pending_2pt_first = None
        self._update_guide_banner()

    def _update_guide_banner(self) -> None:
        key = self._selected_calib_key()
        if not key or key not in CALIBRATION_SPEC_MAP:
            self._guide_banner.setText("請點選下方任一校準項目，切回 POE2 後按 F3 錄入座標。")
            return
        spec = CALIBRATION_SPEC_MAP[key]
        if self._pending_2pt_key == key and self._pending_2pt_first is not None:
            self._guide_banner.setText(
                f"② 【{spec.title}】已記下第 1 點 {self._pending_2pt_first} — "
                "請把滑鼠移到「右下角最後一格／右下邊界」再按一次 F3 完成計算！"
            )
        else:
            mode_txt = "單點按 F3" if spec.kind == "point" else "兩點按 F3×2"
            self._guide_banner.setText(
                f"👉 目前待校準：【{spec.title}】（{mode_txt}）— {spec.hint}"
            )

    def action_calibrate_selected(self) -> None:
        key = self._selected_calib_key()
        if not key or key not in CALIBRATION_SPEC_MAP:
            return
        spec = CALIBRATION_SPEC_MAP[key]
        x, y = get_cursor_pos()
        rect = resolve_capture_rect(
            self._active_capture_target(), game_keyword="Path of Exile"
        )
        x1080, y1080, _, _ = normalize_to_1080p(x, y, rect)

        if spec.kind == "point":
            self._calib_data.setdefault("points_1080", {})[spec.key] = [x1080, y1080]
            play_switch_to_p2()
            self._env_result_lbl.setText(
                f"✓ 已校準【{spec.title}】→ 1080p ({x1080}, {y1080})（記得按「✅ 立即套用到本機」寫入生效）"
            )
            self._advance_calib_row_if_enabled()
            self._rebuild_calib_table()
            return

        # 兩點校準（grid_2pt 或 rect_2pt）
        if self._pending_2pt_key != key or self._pending_2pt_first is None:
            self._pending_2pt_key = key
            self._pending_2pt_first = (x1080, y1080)
            play_switch_to_p1()
            self._update_guide_banner()
            return

        pt1 = self._pending_2pt_first
        pt2 = (x1080, y1080)
        self._pending_2pt_key = None
        self._pending_2pt_first = None
        if spec.kind == "grid_2pt":
            gname = spec.key.split(".", 1)[1]
            grid_dict = compute_grid_1080_from_two_corners(pt1, pt2, spec.cols, spec.rows)
            self._calib_data.setdefault("grids_1080", {})[gname] = grid_dict
            self._env_result_lbl.setText(
                f"✓ 已兩點反推【{spec.title}】→ {self._format_calib_value(spec, grid_dict)}"
            )
        else:
            rect_dict = compute_rect_1080_from_two_corners(pt1, pt2)
            self._calib_data["minimap_region"] = rect_dict
            self._env_result_lbl.setText(
                f"✓ 已框選【{spec.title}】→ {self._format_calib_value(spec, rect_dict)}"
            )
        play_follow_on()
        self._advance_calib_row_if_enabled()
        self._rebuild_calib_table()

    def _advance_calib_row_if_enabled(self) -> None:
        if not self._calib_auto_next_cb.isChecked():
            return
        nxt = self._calib_table.currentRow() + 1
        if nxt < self._calib_table.rowCount():
            self._calib_table.selectRow(nxt)
            self._calib_table.setCurrentCell(nxt, 0)

    def action_apply_calibration(self) -> None:
        try:
            self._calib_data["capture_monitor"] = self._active_capture_target()
            rect = resolve_capture_rect(
                self._active_capture_target(), game_keyword="Path of Exile"
            )
            self._calib_data["machine_note"] = f"{rect['width']}x{rect['height']}"
            saved_p = save_machine_calibration(self._calib_data, self._calib_path)
            synced = apply_calibration_to_profile(self._calib_data)
            play_follow_on()
            msg = (
                f"✅ 已寫入本機校準檔：{saved_p.name}，並同步至 profiles.json"
                + (f"（{'、'.join(synced)}）" if synced else "")
                + "。直接啟動或重啟 Auto_POE2 即可生效！"
            )
            self._env_result_lbl.setText(msg)
            self._append_feed(msg)
        except Exception as exc:
            play_macro_off()
            QMessageBox.critical(self, "套用校準失敗", str(exc))

    def _on_reset_selected_calib(self) -> None:
        key = self._selected_calib_key()
        if not key or key not in CALIBRATION_SPEC_MAP:
            return
        spec = CALIBRATION_SPEC_MAP[key]
        if spec.kind == "point":
            (self._calib_data.get("points_1080") or {}).pop(spec.key, None)
        elif spec.kind == "grid_2pt":
            gname = spec.key.split(".", 1)[1]
            (self._calib_data.get("grids_1080") or {}).pop(gname, None)
        else:
            self._calib_data["minimap_region"] = None
        self._pending_2pt_key = None
        self._pending_2pt_first = None
        self._rebuild_calib_table()
        self._env_result_lbl.setText(f"↺ 已將【{spec.title}】還原回內建預設值（按套用後存檔）")

    def _on_reset_all_calib(self) -> None:
        ans = QMessageBox.question(
            self,
            "還原全部預設",
            "確定要清除所有自訂校準點位並還原回內建 1080p 預設值嗎？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._calib_data = empty_calibration_data()
        self._pending_2pt_key = None
        self._pending_2pt_first = None
        self._mon_combo.setCurrentIndex(0)
        self._rebuild_calib_table()
        self._env_result_lbl.setText("↺ 已清空所有自訂校準值，點「✅ 立即套用到本機」即可覆寫還原。")

    def _on_export_calib(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "匯出本機校準設定 JSON",
            str(_ROOT / "config" / "machine_calibration_export.json"),
            "JSON (*.json)",
        )
        if not path:
            return
        try:
            save_machine_calibration(self._calib_data, Path(path))
            self._env_result_lbl.setText(f"📤 已匯出校準檔至：{path}")
        except Exception as exc:
            QMessageBox.critical(self, "匯出失敗", str(exc))

    def _on_import_calib(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "匯入本機校準設定 JSON",
            str(_ROOT / "config"),
            "JSON (*.json)",
        )
        if not path:
            return
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("JSON 格式無效")
            self._calib_data = empty_calibration_data()
            self._calib_data.update(raw)
            mon = str(self._calib_data.get("capture_monitor") or "auto")
            idx = self._mon_combo.findData(mon)
            if idx >= 0:
                self._mon_combo.setCurrentIndex(idx)
            self._rebuild_calib_table()
            self._env_result_lbl.setText(
                f"📥 已匯入校準檔：{Path(path).name}（點擊「✅ 立即套用到本機」生效）"
            )
        except Exception as exc:
            QMessageBox.critical(self, "匯入失敗", str(exc))

    def _on_run_env_check(self) -> None:
        items = run_environment_diagnostics(game_window_keyword="Path of Exile")
        icon_map = {"ok": "✅", "warn": "⚠", "error": "❌"}
        parts = [f"{icon_map.get(i.status, '•')} {i.title}：{i.detail}" for i in items]
        self._env_result_lbl.setText("  |  ".join(parts))

    def _on_test_globes(self) -> None:
        try:
            rect = resolve_capture_rect(
                self._active_capture_target(), game_keyword="Path of Exile"
            )
            frame = self._capture.grab(rect)
            if frame.shape[1] != REF_SCREEN_W or frame.shape[0] != REF_SCREEN_H:
                frame_1080 = cv2.resize(
                    frame, (REF_SCREEN_W, REF_SCREEN_H), interpolation=cv2.INTER_AREA
                )
            else:
                frame_1080 = frame
            v0 = analyze_globe_in_frame(frame_1080, player_index=0)
            v1 = analyze_globe_in_frame(frame_1080, player_index=1)
            s0 = (
                f"P1 ✅ 血 {v0.life_pct:.0f}% / 盾 {v0.es_pct:.0f}%"
                if v0.hud_visible
                else "P1 ⚠ 未偵測到血球（請確認遊戲在前景且未開啟全螢幕介面）"
            )
            s1 = (
                f"P2 ✅ 血 {v1.life_pct:.0f}% / 盾 {v1.es_pct:.0f}%"
                if v1.hud_visible
                else "P2（單人或未見右血球）"
            )
            self._env_result_lbl.setText(
                f"🩸 血盾球實測（{rect['width']}×{rect['height']}）→ {s0}  |  {s1}"
            )
        except Exception as exc:
            self._env_result_lbl.setText(f"✕ 血盾球驗證失敗：{exc}")

    # ── Tab 2：新賽季素材收集邏輯 ─────────────────────────────────────

    def _current_cat_and_tag(self) -> tuple[str, str]:
        data = self._preset_combo.currentData()
        cat = str(data[0]) if isinstance(data, tuple) else "other"
        tag = self._tag_edit.text().strip() or (
            str(data[1]) if isinstance(data, tuple) else "sample"
        )
        return cat, tag

    def _on_preset_changed(self, idx: int) -> None:
        data = self._preset_combo.itemData(idx)
        if isinstance(data, tuple):
            self._tag_edit.setText(str(data[1]))

    def _copy_session_path(self) -> None:
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(str(self._session.root))
        self._append_feed(f"📋 已複製路徑：{self._session.root}")

    def _refresh_counts(self) -> None:
        s, p, i = self._session.counts
        self._counts_lbl.setText(f"截圖 {s} · 點位 {p} · 物品 {i}")

    def _append_feed(self, msg: str) -> None:
        self._log_list.insertItem(0, msg)
        while self._log_list.count() > 200:
            self._log_list.takeItem(self._log_list.count() - 1)

    def action_capture_screenshot(self) -> None:
        try:
            rect = resolve_capture_rect(
                self._active_capture_target(), game_keyword="Path of Exile"
            )
            frame = self._capture.grab(rect)
            cat, tag = self._current_cat_and_tag()
            res = self._session.save_screenshot(frame, category=cat, tag=tag)
            play_macro_on()
            self._refresh_counts()
            self._append_feed(
                f"[{res.timestamp}] 📸 已存無損截圖：{res.path.relative_to(self._session.root).as_posix()} ({res.width}×{res.height})"
            )
            if self._auto_next_cb.isChecked():
                nxt = self._preset_combo.currentIndex() + 1
                if nxt < self._preset_combo.count() - 1:
                    self._preset_combo.setCurrentIndex(nxt)
        except Exception as exc:
            play_macro_off()
            self._append_feed(f"✕ 截圖失敗：{exc}")

    def action_record_point(self) -> None:
        try:
            cursor_xy = get_cursor_pos()
            rect = resolve_capture_rect(
                self._active_capture_target(), game_keyword="Path of Exile"
            )
            frame = self._capture.grab(rect)
            cat, tag = self._current_cat_and_tag()
            res = self._session.record_point(
                frame,
                cursor_xy=cursor_xy,
                capture_rect=rect,
                category=cat,
                label=tag,
            )
            play_switch_to_p2()
            self._refresh_counts()
            self._append_feed(
                f"[{res.timestamp.split()[-1]}] 🎯 點位 #{res.index}「{res.label}」"
                f" 1080p={res.norm_1080_xy} RGB={res.rgb} HSV={res.hsv}"
            )
        except Exception as exc:
            play_macro_off()
            self._append_feed(f"✕ 記點位失敗：{exc}")

    def action_capture_hovered_item(self) -> None:
        def _worker() -> None:
            raw = _copy_hovered_poe2_item_text()
            self._dispatcher.post(lambda txt=raw: self._save_item_text(txt))

        threading.Thread(target=_worker, daemon=True, name="ItemClipGrabber").start()

    def action_capture_existing_clipboard(self) -> None:
        raw = get_clipboard_text(retries=3)
        self._save_item_text(raw)

    def _save_item_text(self, raw: str) -> None:
        if not raw or not raw.strip():
            play_macro_off()
            self._append_feed("⚠ 未讀到物品原文：請確認滑鼠停留在遊戲內物品上再按 F4。")
            return
        try:
            _, tag = self._current_cat_and_tag()
            res = self._session.record_item_text(raw, note=tag)
            self._refresh_counts()
            if res.duplicate:
                play_macro_off()
                self._append_feed(f"↺ 已略過重複物品：{res.name}（{res.rarity} · {res.item_class}）")
            else:
                play_follow_on()
                self._append_feed(
                    f"[{res.timestamp.split()[-1]}] 📜 收錄物品 #{res.index}：{res.name}（{res.rarity} · {res.item_class}）"
                )
        except Exception as exc:
            play_macro_off()
            self._append_feed(f"✕ 物品解析失敗：{exc}")

    def _on_sync_mods(self) -> None:
        if self._db_busy:
            return
        self._db_busy = True
        self._sync_mod_btn.setEnabled(False)
        self._db_status_lbl.setText("正在連線 pathofexile.tw 同步詞綴庫…")

        def _worker() -> None:
            try:
                db = Poe2ModDatabase()
                n = db.sync_from_online()
                self._dispatcher.post(
                    lambda cnt=n: self._finish_db_sync(f"✓ 詞綴庫已更新（共 {cnt} 條官方繁中詞綴）")
                )
            except Exception as exc:
                self._dispatcher.post(lambda e=str(exc): self._finish_db_sync(f"✕ 詞綴庫更新失敗：{e}"))

        threading.Thread(target=_worker, daemon=True, name="ModDbSync").start()

    def _on_sync_prices(self) -> None:
        if self._db_busy:
            return
        self._db_busy = True
        self._sync_price_btn.setEnabled(False)
        self._db_status_lbl.setText("正在連線 poe2scout 同步最新賽季物價…")

        def _worker() -> None:
            try:
                db = Poe2PriceDatabase()
                res = db.sync_from_online()
                msg = (
                    f"✓ 市價已同步（聯盟：{res.get('league', '?')} · "
                    f"共 {res.get('priced_count', 0)} 筆估價）"
                    if isinstance(res, dict)
                    else f"✓ 市價同步完成（{res}）"
                )
                self._dispatcher.post(lambda m=msg: self._finish_db_sync(m))
            except Exception as exc:
                self._dispatcher.post(lambda e=str(exc): self._finish_db_sync(f"✕ 市價同步失敗：{e}"))

        threading.Thread(target=_worker, daemon=True, name="PriceDbSync").start()

    def _finish_db_sync(self, msg: str) -> None:
        self._db_busy = False
        self._sync_mod_btn.setEnabled(True)
        self._sync_price_btn.setEnabled(True)
        self._db_status_lbl.setText(msg)
        self._append_feed(msg)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._cursor_timer.stop()
        self._unregister_hotkeys()
        self._capture.close()
        super().closeEvent(event)


def main() -> None:
    _enable_windows_dpi_awareness()
    app = QApplication(sys.argv)
    app.setApplicationName("Auto_POE2 跨電腦校準精靈")
    app.setStyleSheet(APP_STYLESHEET)
    win = AssetCollectorWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
