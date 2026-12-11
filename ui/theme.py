"""
ui/theme.py
Auto_POE2 2.0 — POE2 暗金戰情指揮中心 Design System 與 Qt6 QSS 樣式表。

色彩語意：
  - 深黑曜石底色（#0D0F13）+ 炭灰分層卡片（#161A22 / #1C212C）
  - POE2 古銅曜金主色（#D8A956）
  - 雙人同屏角色專屬識別色：P1 暖橘（#F59E0B）、P2 青藍（#38BDF8）
"""

from __future__ import annotations

import sys
from pathlib import Path

from core.paths import app_base_dir


def _qss_asset_url(filename: str) -> str:
    """解析 assets/ 內 PNG 圖示路徑並轉為 Qt QSS 可用的正斜線絕對路徑。"""
    candidates = [app_base_dir() / "assets" / filename]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / filename)
    candidates.append(Path(__file__).resolve().parent.parent / "assets" / filename)
    for p in candidates:
        if p.is_file():
            return p.resolve().as_posix()
    return ""

# ── 色彩常數（供 QPainter / 動態狀態徽章共用）──────────────────────────

BG_APP = "#0D0F13"
BG_RAIL = "#11141B"
BG_CARD = "#161A22"
BG_ELEV = "#1C212C"
BORDER_SUBTLE = "#252B37"
BORDER_STRONG = "#343D4F"

TEXT_PRIMARY = "#E8ECF4"
TEXT_SECONDARY = "#94A0B8"
TEXT_MUTED = "#687389"

GOLD = "#D8A956"
GOLD_LIGHT = "#F3D18E"
GOLD_DARK = "#B28233"

P1_AMBER = "#F59E0B"
P1_AMBER_LIGHT = "#FBBF24"
P2_CYAN = "#38BDF8"
P2_CYAN_LIGHT = "#7DD3FC"

SUCCESS = "#22C55E"
SUCCESS_TEXT = "#4ADE80"
DANGER = "#EF4444"
DANGER_TEXT = "#FCA5A5"
WARNING = "#F59E0B"
TEAL = "#2DD4BF"

# ── 全局 Qt6 QSS 樣式表 ────────────────────────────────────────────────

APP_STYLESHEET = (
    """
QMainWindow, QDialog, QMessageBox {
    background-color: #0D0F13;
    color: #E8ECF4;
    font-family: "Microsoft JhengHei UI", "Microsoft JhengHei", "Segoe UI", sans-serif;
    font-size: 13px;
}

QMenu {
    background-color: #161A22;
    color: #E8ECF4;
    border: 1px solid #343D4F;
    border-radius: 8px;
    padding: 5px;
}

QMenu::item {
    background-color: transparent;
    color: #E8ECF4;
    padding: 7px 18px 7px 14px;
    border-radius: 5px;
    font-size: 13px;
}

QMenu::item:selected {
    background-color: rgba(216, 169, 86, 55);
    color: #F3D18E;
}

QMenu::item:disabled {
    color: #5E687D;
}

QMenu::separator {
    height: 1px;
    background-color: #262E3E;
    margin: 5px 8px;
}

QToolTip {
    background-color: #161A22;
    color: #E8ECF4;
    border: 1px solid #D8A956;
    border-radius: 5px;
    padding: 5px 8px;
    font-size: 12px;
}

QWidget {
    color: #E8ECF4;
    font-family: "Microsoft JhengHei UI", "Microsoft JhengHei", "Segoe UI", sans-serif;
}

QLabel {
    background: transparent;
    border: none;
}

QLabel[role="h1"] {
    font-size: 20px;
    font-weight: 700;
    color: #F4F7FC;
}

QLabel[role="h2"] {
    font-size: 15px;
    font-weight: 700;
    color: #EAEFF8;
}

QLabel[role="muted"] {
    font-size: 12px;
    color: #8B96AD;
}

QLabel[role="gold"] {
    font-size: 12px;
    font-weight: 700;
    color: #D8A956;
}

QLabel[role="mono"] {
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 12px;
    color: #CBD5E1;
}

QLabel[role="keycap"] {
    background-color: #1E2430;
    border: 1px solid #3A4356;
    border-bottom: 2px solid #2A3242;
    border-radius: 5px;
    padding: 2px 8px;
    font-family: "Consolas", monospace;
    font-size: 12px;
    font-weight: 700;
    color: #F1F5F9;
}

QLabel[role="p1_badge"] {
    background-color: rgba(245, 158, 11, 36);
    border: 1px solid rgba(245, 158, 11, 100);
    border-radius: 5px;
    padding: 2px 8px;
    font-size: 12px;
    font-weight: 700;
    color: #FBBF24;
}

QLabel[role="p2_badge"] {
    background-color: rgba(56, 189, 248, 36);
    border: 1px solid rgba(56, 189, 248, 100);
    border-radius: 5px;
    padding: 2px 8px;
    font-size: 12px;
    font-weight: 700;
    color: #7DD3FC;
}

/* ── 側邊導覽列與卡片層級 ── */

QFrame#NavRail {
    background-color: #11141B;
    border-right: 1px solid #222733;
}

QFrame[card="true"] {
    background-color: #161A22;
    border: 1px solid #252B37;
    border-radius: 11px;
}

QFrame[card="elev"] {
    background-color: #1C212C;
    border: 1px solid #2E3646;
    border-radius: 8px;
}

QFrame[card="p1"] {
    background-color: #161A22;
    border: 1px solid #252B37;
    border-left: 4px solid #F59E0B;
    border-radius: 11px;
}

QFrame[card="p2"] {
    background-color: #161A22;
    border: 1px solid #252B37;
    border-left: 4px solid #38BDF8;
    border-radius: 11px;
}

QFrame[divider="true"] {
    background-color: #232936;
    max-height: 1px;
    min-height: 1px;
    border: none;
}

/* ── 導覽按鈕 ── */

QPushButton[nav="true"] {
    background-color: transparent;
    color: #94A0B8;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 6px;
    padding: 8px 14px;
    text-align: left;
    font-size: 13px;
    font-weight: 600;
}

QPushButton[nav="true"]:hover {
    background-color: #1A1F2A;
    color: #E8ECF4;
}

QPushButton[nav="true"][active="true"] {
    background-color: rgba(216, 169, 86, 36);
    color: #F3D18E;
    border-left: 3px solid #D8A956;
}

/* ── 分段切換按鈕（取代雙層 Tabview）── */

QFrame[segwrap="true"] {
    background-color: #11141B;
    border: 1px solid #252B37;
    border-radius: 8px;
}

QPushButton[seg="true"] {
    background-color: transparent;
    color: #94A0B8;
    border: none;
    border-radius: 6px;
    padding: 6px 14px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton[seg="true"]:hover {
    color: #E8ECF4;
}

QPushButton[seg="true"][active="true"] {
    background-color: #D8A956;
    color: #0D0F13;
    font-weight: 700;
}

/* ── 通用按鈕 ── */

QPushButton {
    background-color: #202634;
    color: #E8ECF4;
    border: 1px solid #323B4D;
    border-radius: 7px;
    padding: 6px 14px;
    font-size: 13px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #283042;
    border-color: #495670;
}

QPushButton:pressed {
    background-color: #1A1F2B;
}

QPushButton:disabled {
    background-color: #171B24;
    color: #545E72;
    border-color: #222733;
}

QPushButton[variant="gold"] {
    background-color: #D8A956;
    color: #0D0F13;
    border: 1px solid #E5BC72;
    font-weight: 700;
}

QPushButton[variant="gold"]:hover {
    background-color: #E5B968;
}

QPushButton[variant="success"] {
    background-color: #1F7A3A;
    color: #FFFFFF;
    border: 1px solid #2A964A;
    font-weight: 700;
}

QPushButton[variant="success"]:hover {
    background-color: #258F44;
}

QPushButton[variant="danger"] {
    background-color: #9E2A2B;
    color: #FFFFFF;
    border: 1px solid #BE3839;
    font-weight: 700;
}

QPushButton[variant="danger"]:hover {
    background-color: #B63233;
}

QPushButton[variant="ghost"] {
    background-color: transparent;
    color: #94A0B8;
    border: 1px solid #2D3546;
}

QPushButton[variant="ghost"]:hover {
    background-color: #1A1F2A;
    color: #E8ECF4;
    border-color: #47546D;
}

QPushButton[variant="icon"] {
    background-color: #1A1F2B;
    color: #D8E0EE;
    border: 1px solid #353F52;
    border-radius: 7px;
    padding: 0px;
    font-size: 14px;
    font-weight: 700;
}

QPushButton[variant="icon"]:hover {
    background-color: #252C3D;
    color: #F3D18E;
    border-color: #D8A956;
}

QPushButton[variant="icon"]:pressed {
    background-color: #151923;
}

QPushButton[variant="icon"]:disabled {
    background-color: #141821;
    color: #5E687D;
    border-color: #252B37;
}

QPushButton[variant="capture"] {
    background-color: #7A4400;
    color: #FEF3C7;
    border: 1px solid #D97706;
}

/* ── 輸入與下拉選單 ── */

QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {
    background-color: #11141B;
    color: #E8ECF4;
    border: 1px solid #2E3646;
    border-radius: 6px;
    padding: 5px 10px;
    min-height: 22px;
}

QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {
    border-color: #D8A956;
}

QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    background-color: #0E1117;
    color: #556075;
    border-color: #1F2530;
}

QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 24px;
    border-left: 1px solid #262D3B;
    border-top-right-radius: 5px;
    border-bottom-right-radius: 5px;
    background-color: #171C26;
}

QComboBox::drop-down:hover {
    background-color: #222938;
}

QComboBox::down-arrow {
    image: url(__ARROW_DOWN__);
    width: 11px;
    height: 11px;
}

QSpinBox, QDoubleSpinBox {
    padding-right: 26px;
}

QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
    background-color: #1A202C;
    border-left: 1px solid #2E3646;
    border-bottom: 1px solid #252C3A;
    border-top-right-radius: 5px;
}

QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 22px;
    background-color: #1A202C;
    border-left: 1px solid #2E3646;
    border-bottom-right-radius: 5px;
}

QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background-color: #273042;
}

QSpinBox::up-button:pressed, QDoubleSpinBox::up-button:pressed,
QSpinBox::down-button:pressed, QDoubleSpinBox::down-button:pressed {
    background-color: #141822;
}

QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
    image: url(__ARROW_UP__);
    width: 10px;
    height: 10px;
}

QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    image: url(__ARROW_DOWN__);
    width: 10px;
    height: 10px;
}

QComboBox QAbstractItemView {
    background-color: #161A22;
    color: #E8ECF4;
    border: 1px solid #343D4F;
    selection-background-color: rgba(216, 169, 86, 65);
    selection-color: #FFFFFF;
    outline: 0;
}

/* ── 滑桿 ── */

QSlider::groove:horizontal {
    height: 6px;
    background: #10131A;
    border: 1px solid #252B37;
    border-radius: 3px;
}

QSlider::sub-page:horizontal {
    background: #D8A956;
    border-radius: 3px;
}

QSlider::handle:horizontal {
    background: #F3D18E;
    border: 1px solid #8A6520;
    width: 15px;
    height: 15px;
    margin: -5px 0;
    border-radius: 8px;
}

QSlider::handle:horizontal:hover {
    background: #FFFFFF;
}

/* ── 勾選框 ── */

QCheckBox {
    spacing: 8px;
    color: #DCE2EE;
    font-size: 13px;
}

QCheckBox:disabled {
    color: #556075;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #3C465A;
    background: #11141B;
}

QCheckBox::indicator:hover {
    border-color: #D8A956;
}

QCheckBox::indicator:checked {
    background: #D8A956;
    border-color: #E5BC72;
    image: url(__CHECK_DARK__);
}

QCheckBox::indicator:disabled {
    background: #0D1016;
    border-color: #252B37;
}

QCheckBox::indicator:checked:disabled {
    background: #4A3E2A;
    border-color: #5C4E35;
    image: url(__CHECK_DARK__);
}

/* ── 進度條 ── */

QProgressBar {
    background-color: #10131A;
    border: 1px solid #252B37;
    border-radius: 4px;
    height: 8px;
    text-align: center;
}

QProgressBar::chunk {
    background-color: #D8A956;
    border-radius: 3px;
}

/* ── 捲軸與列表 ── */

QStackedWidget, QStackedWidget > QWidget {
    background-color: #0D0F13;
}

QScrollArea {
    background-color: #0D0F13;
    border: none;
}

QScrollArea > QWidget > QWidget {
    background-color: #0D0F13;
}

QListWidget {
    background-color: #11141B;
    border: 1px solid #252B37;
    border-radius: 8px;
    padding: 4px;
    outline: 0;
}

QListWidget::item {
    border-radius: 6px;
    margin: 2px 0;
}

QListWidget::item:selected {
    background-color: rgba(216, 169, 86, 40);
}

QTableWidget, QTableView {
    background-color: #10131A;
    alternate-background-color: #141822;
    color: #E2E8F0;
    gridline-color: #232936;
    border: 1px solid #252B37;
    border-radius: 8px;
    selection-background-color: rgba(216, 169, 86, 45);
    selection-color: #F8FAFC;
    outline: 0;
}

QTableWidget::item {
    padding: 5px 8px;
    border: none;
}

QTableWidget::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #495670;
    background: #11141B;
}

QTableWidget::indicator:hover {
    border-color: #D8A956;
}

QTableWidget::indicator:checked {
    background: #D8A956;
    border-color: #E5BC72;
    image: url(__CHECK_DARK__);
}

QHeaderView::section {
    background-color: #181D27;
    color: #94A0B8;
    border: none;
    border-right: 1px solid #232936;
    border-bottom: 1px solid #2B3344;
    padding: 6px 8px;
    font-size: 12px;
    font-weight: 700;
}

QTableCornerButton::section {
    background-color: #181D27;
    border: none;
}

QScrollBar:vertical {
    background: #0E1117;
    width: 8px;
    border-radius: 4px;
}

QScrollBar::handle:vertical {
    background: #2C3445;
    min-height: 28px;
    border-radius: 4px;
}

QScrollBar::handle:vertical:hover {
    background: #445069;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
"""
    .replace("__ARROW_UP__", _qss_asset_url("arrow_up.png"))
    .replace("__ARROW_DOWN__", _qss_asset_url("arrow_down.png"))
    .replace("__CHECK_DARK__", _qss_asset_url("check_dark.png"))
)
