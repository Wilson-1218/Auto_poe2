"""
ui/bug_report_dialog.py
一鍵 Bug 回報與崩潰診斷彈窗：
  - 自動偵測最新崩潰紀錄（logs/crash_*.log）並於頂部醒目提示
  - 讓使用者勾選要附帶的診斷項目（皆自動去敏隱藏本機使用者名稱與個人路徑）
  - 支援三種一鍵回報途徑：
      1. 📦 產生診斷包 (.zip) 並自動在檔案總管中選取
      2. 🌐 前往 GitHub Issue（自動預填版本、系統體檢與錯誤摘錄）
      3. 📋 複製文字摘要（方便直接貼給 Discord / 聊天室）
"""

from __future__ import annotations

import webbrowser
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.bug_report import (
    BUG_CATEGORIES,
    BugReportResult,
    build_github_issue_url,
    collect_system_summary,
    create_bug_report_bundle,
    format_markdown_summary,
    read_latest_crash_excerpt,
    read_recent_app_log,
    reveal_in_file_manager,
)
from core.logging_config import logs_dir
from ui.qt_utils import make_card, make_label, set_button_variant


def capture_widget_png(widget: QWidget | None) -> bytes | None:
    """只擷取指定 Qt 視窗本身畫面為 PNG bytes（不含使用者其他螢幕內容）。"""
    if widget is None:
        return None
    try:
        pix = widget.grab()
        if pix.isNull():
            return None
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        pix.save(buf, "PNG")
        return bytes(buf.data())
    except Exception:
        return None


class BugReportDialog(QDialog):
    """一鍵 Bug 回報與診斷打包彈窗。"""

    def __init__(
        self,
        *,
        active_page: str = "",
        sim_running: bool = False,
        profile_path: Path | None = None,
        game_window_keyword: str = "Path of Exile",
        capture_screenshot_fn: Callable[[], bytes | None] | None = None,
        crash_file: Path | None = None,
        crash_excerpt: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._active_page = active_page
        self._sim_running = sim_running
        self._profile_path = profile_path
        self._game_window_keyword = game_window_keyword
        self._capture_screenshot_fn = capture_screenshot_fn
        self._last_result: BugReportResult | None = None

        # 預先偵測最新崩潰檔案與系統資訊（只跑一次避免卡 UI）
        if crash_file is not None and crash_excerpt:
            self._crash_name: str | None = crash_file.name
            self._crash_excerpt = crash_excerpt
        else:
            self._crash_name, self._crash_excerpt = read_latest_crash_excerpt()
        self._recent_log = read_recent_app_log(max_lines=60)
        self._sys_info = collect_system_summary(
            game_window_keyword=self._game_window_keyword,
            active_page=self._active_page,
            sim_running=self._sim_running,
        )

        self.setWindowTitle("🐛 回報問題 / 產生診斷包 — Auto_POE2")
        self.setMinimumSize(700, 620)
        self.resize(740, 660)
        self._build_ui(from_live_crash=crash_file is not None)
        self._refresh_preview()

    def _build_ui(self, *, from_live_crash: bool) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        # ── 頂部標題 ──
        hdr = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label("🐛 問題回報與診斷打包", "h1"))
        tcol.addWidget(
            make_label(
                "所有日誌與設定檔皆自動隱藏本機使用者名稱，不會在未經確認下自動上傳任何資料。",
                "muted",
            )
        )
        hdr.addLayout(tcol, 1)

        open_logs_btn = QPushButton("📂 開啟 logs 資料夾")
        set_button_variant(open_logs_btn, "ghost")
        open_logs_btn.setToolTip("查看本地自動輪替日誌（logs/app.log）與崩潰紀錄（logs/crash_*.log）")
        open_logs_btn.clicked.connect(self._open_logs_folder)
        hdr.addWidget(open_logs_btn)
        root.addLayout(hdr)

        # ── 若偵測到崩潰紀錄，顯示醒目提示橫幅 ──
        if self._crash_name:
            banner = QLabel(
                f"⚠ 偵測到{'剛剛發生的' if from_live_crash else '最近的'}異常崩潰紀錄："
                f" logs/{self._crash_name}（已自動納入下方摘要與診斷包）"
            )
            banner.setWordWrap(True)
            banner.setStyleSheet(
                "background: rgba(239,68,68,38); color: #FCA5A5; "
                "border: 1px solid rgba(248,113,113,120); border-radius: 7px; "
                "padding: 8px 12px; font-weight: 600; font-size: 12px;"
            )
            root.addWidget(banner)

        # ── 表單卡：分類 + 標題 + 描述 ──
        form_card = make_card("true")
        fl = QVBoxLayout(form_card)
        fl.setContentsMargins(14, 12, 14, 12)
        fl.setSpacing(10)

        r1 = QHBoxLayout()
        r1.setSpacing(8)
        r1.addWidget(make_label("問題分類：", "muted"))
        self._cat_combo = QComboBox()
        self._cat_combo.setMinimumWidth(190)
        self._cat_combo.setMinimumHeight(30)
        for key, label in BUG_CATEGORIES:
            self._cat_combo.addItem(label, key)
        if from_live_crash:
            idx = self._cat_combo.findData("crash")
            if idx >= 0:
                self._cat_combo.setCurrentIndex(idx)
        self._cat_combo.currentIndexChanged.connect(self._refresh_preview)
        r1.addWidget(self._cat_combo)

        r1.addWidget(make_label("簡短標題：", "muted"))
        self._title_edit = QLineEdit()
        self._title_edit.setMinimumHeight(30)
        self._title_edit.setPlaceholderText("例如：拖曳時間軸卡頓、自動跟隨失靈、祭祀沒買預兆…")
        if from_live_crash:
            self._title_edit.setText("執行期間發生未預期例外崩潰")
        self._title_edit.textChanged.connect(self._refresh_preview)
        r1.addWidget(self._title_edit, 1)
        fl.addLayout(r1)

        fl.addWidget(make_label("問題描述與重現步驟（越具體越快修好）：", "muted"))
        self._desc_edit = QPlainTextEdit()
        self._desc_edit.setFixedHeight(88)
        self._desc_edit.setPlaceholderText(
            "1. 我當時在哪個分頁／按了什麼按鈕？\n"
            "2. 預期發生什麼 vs 實際發生什麼？\n"
            "3. 是否每次必現？"
        )
        self._desc_edit.textChanged.connect(self._refresh_preview)
        fl.addWidget(self._desc_edit)
        root.addWidget(form_card)

        # ── 附帶項目勾選卡（隱私透明）──
        opt_card = make_card("true")
        ol = QVBoxLayout(opt_card)
        ol.setContentsMargins(14, 10, 14, 10)
        ol.setSpacing(6)
        ol.addWidget(make_label("📦 診斷包 (.zip) 附帶項目（全部自動去敏）", "h2"))

        self._cb_logs = QCheckBox("附帶程式輪替日誌（logs/app.log）與最新崩潰堆疊（建議保留）")
        self._cb_logs.setChecked(True)
        self._cb_logs.toggled.connect(self._refresh_preview)
        ol.addWidget(self._cb_logs)

        self._cb_profile = QCheckBox("附帶去敏後的設定檔（profiles_sanitized.json，自動隱藏本機使用者名稱）")
        self._cb_profile.setChecked(True)
        ol.addWidget(self._cb_profile)

        self._cb_shot = QCheckBox("附帶目前 Auto_POE2 主視窗截圖（僅擷取程式視窗，不含其他螢幕畫面）")
        self._cb_shot.setChecked(False)
        ol.addWidget(self._cb_shot)

        self._cb_follow = QCheckBox("附帶最近一份自動跟隨回報紀錄（reports/ 內最新 10 個檔案）")
        self._cb_follow.setChecked(False)
        ol.addWidget(self._cb_follow)
        root.addWidget(opt_card)

        # ── 預覽區 ──
        prev_hdr = QHBoxLayout()
        prev_hdr.addWidget(make_label("👁 將附上的文字摘要預覽（已去敏）", "muted"))
        prev_hdr.addStretch()
        self._status_lbl = make_label("", "gold")
        prev_hdr.addWidget(self._status_lbl)
        root.addLayout(prev_hdr)

        self._preview = QPlainTextEdit()
        self._preview.setReadOnly(True)
        self._preview.setMinimumHeight(130)
        self._preview.setStyleSheet(
            "QPlainTextEdit { font-family: Consolas, 'Microsoft JhengHei'; font-size: 11px; }"
        )
        root.addWidget(self._preview, 1)

        # ── 底部操作按鈕列 ──
        btns = QHBoxLayout()
        btns.setSpacing(8)

        zip_btn = QPushButton("📦 產生診斷包 (.zip)")
        set_button_variant(zip_btn, "gold")
        zip_btn.setMinimumHeight(34)
        zip_btn.setToolTip("於 bug_reports/ 打包去敏 .zip 並直接打開資料夾")
        zip_btn.clicked.connect(self._on_create_zip)
        btns.addWidget(zip_btn)

        gh_btn = QPushButton("🌐 前往 GitHub 回報")
        set_button_variant(gh_btn, "ghost")
        gh_btn.setMinimumHeight(34)
        gh_btn.setToolTip("開啟瀏覽器並自動預填版本、環境與錯誤摘要到 GitHub Issue")
        gh_btn.clicked.connect(self._on_open_github)
        btns.addWidget(gh_btn)

        copy_btn = QPushButton("📋 複製摘要（貼 Discord）")
        set_button_variant(copy_btn, "ghost")
        copy_btn.setMinimumHeight(34)
        copy_btn.setToolTip("將上方去敏 Markdown 摘要複製到剪貼簿，可直接貼到 Discord／聊天室")
        copy_btn.clicked.connect(self._on_copy_summary)
        btns.addWidget(copy_btn)

        btns.addStretch()
        close_btn = QPushButton("關閉")
        set_button_variant(close_btn, "ghost")
        close_btn.setMinimumHeight(34)
        close_btn.clicked.connect(self.close)
        btns.addWidget(close_btn)
        root.addLayout(btns)

    def _current_category(self) -> str:
        return str(self._cat_combo.currentData() or "bug")

    def _build_current_summary(self, *, zip_filename: str | None = None) -> str:
        inc_logs = self._cb_logs.isChecked()
        return format_markdown_summary(
            category=self._current_category(),
            title=self._title_edit.text(),
            description=self._desc_edit.toPlainText(),
            system_info=self._sys_info,
            crash_filename=self._crash_name if inc_logs else None,
            crash_excerpt=self._crash_excerpt if inc_logs else "",
            recent_log_excerpt=self._recent_log if inc_logs else "",
            zip_filename=zip_filename,
        )

    def _refresh_preview(self) -> None:
        zip_name = self._last_result.zip_path.name if self._last_result is not None else None
        self._preview.setPlainText(self._build_current_summary(zip_filename=zip_name))

    def _on_create_zip(self) -> None:
        shot_png: bytes | None = None
        if self._cb_shot.isChecked() and self._capture_screenshot_fn is not None:
            shot_png = self._capture_screenshot_fn()

        try:
            res = create_bug_report_bundle(
                category=self._current_category(),
                title=self._title_edit.text(),
                description=self._desc_edit.toPlainText(),
                active_page=self._active_page,
                sim_running=self._sim_running,
                game_window_keyword=self._game_window_keyword,
                include_logs=self._cb_logs.isChecked(),
                include_profile=self._cb_profile.isChecked(),
                include_screenshot=self._cb_shot.isChecked(),
                include_follow_report=self._cb_follow.isChecked(),
                profile_path=self._profile_path,
                screenshot_png=shot_png,
                diagnostics=None,
            )
            self._last_result = res
            self._preview.setPlainText(res.markdown_summary)
            self._status_lbl.setText(
                f"✓ 已建立 {res.zip_path.name}（含 {len(res.included_files)} 個檔案）"
            )
            reveal_in_file_manager(res.zip_path)
        except Exception as exc:
            QMessageBox.critical(self, "診斷包建立失敗", str(exc))

    def _on_open_github(self) -> None:
        summary = self._build_current_summary(
            zip_filename=self._last_result.zip_path.name if self._last_result else None
        )
        url = build_github_issue_url(
            title=self._title_edit.text(),
            body=summary,
            category=self._current_category(),
        )
        webbrowser.open(url)
        if self._last_result is not None:
            self._status_lbl.setText(
                f"已開啟 GitHub Issue，請將 {self._last_result.zip_path.name} 拖曳附加！"
            )
        else:
            self._status_lbl.setText("已開啟 GitHub Issue 預填頁面")

    def _on_copy_summary(self) -> None:
        summary = self._preview.toPlainText()
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(summary)
        self._status_lbl.setText("✓ 已複製去敏摘要至剪貼簿，可直接貼至 Discord／聊天室！")

    @staticmethod
    def _open_logs_folder() -> None:
        d = logs_dir()
        d.mkdir(parents=True, exist_ok=True)
        reveal_in_file_manager(d)
