"""
ui/dashboard_page.py
Auto_POE2 2.0 戰情總覽儀表板頁面。

整合：
  - 一鍵切換主控（P1 ↔ P2，同步切換實體手把與自動跟隨方向）
  - 單一統一自動跟隨狀態卡（自動連動目前主控方向）
  - 快速巨集槽（顯示目標標籤、觸發模式與週期倒數）
  - 全局熱鍵速查
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ui.qt_utils import make_card, make_divider, make_label, repolish, set_button_variant

_TARGET_BADGE: dict[str, tuple[str, str]] = {
    "p1": ("P1", "p1_badge"),
    "p2": ("P2", "p2_badge"),
    "both": ("P1+P2", "gold"),
    "active": ("主控", "gold"),
    "companion": ("副手", "keycap"),
}

_MODE_SHORT: dict[str, str] = {
    "once": "單次",
    "toggle_loop": "循環",
    "hold": "按住",
    "interval": "定時",
    "on_active_input": "⚔ 連動",
}


class DashboardPage(QWidget):
    """戰情總覽儀表板：一眼掌握主控角色、統一自動跟隨、雙軌巨集與熱鍵速查。"""

    def __init__(
        self,
        *,
        on_navigate: Callable[[str], None],
        on_toggle_active_player: Callable[[], None],
        on_stop_all: Callable[[], None],
        on_toggle_follow: Callable[[], None],
        on_toggle_macro: Callable[[int], None],
        on_toggle_survival: Callable[[], None] | None = None,
        on_open_remarks: Callable[[], None] | None = None,
        on_open_season_memo: Callable[[], None] | None = None,
        on_reset_stats: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_navigate = on_navigate
        self._on_toggle_follow = on_toggle_follow
        self._on_toggle_macro = on_toggle_macro
        self._on_open_remarks = on_open_remarks
        self._on_open_season_memo = on_open_season_memo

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

        # ── 頂部標題與快捷動作列 ──
        hdr = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(make_label("戰情總覽儀表板", "h1"))
        title_col.addWidget(
            make_label("1080p 原版 POE2 雙人同屏 · 主控／跟隨自動連動指揮中心", "muted")
        )
        hdr.addLayout(title_col)
        hdr.addStretch()

        memo_btn = QPushButton("📋 新賽季備忘")
        set_button_variant(memo_btn, "ghost")
        memo_btn.setToolTip("開啟新賽季更新檢查清單與自由記事本（更新詞綴庫、物價、倉庫點位與評分配置）")
        if on_open_season_memo is not None:
            memo_btn.clicked.connect(on_open_season_memo)
        hdr.addWidget(memo_btn)

        self._route_btn = QPushButton("⇄ 主控 P1")
        self._route_btn.setToolTip("切換實體手把主控權（P1 ↔ P2），同時自動反轉跟隨方向（熱鍵 F9）")
        self._route_btn.clicked.connect(on_toggle_active_player)
        hdr.addWidget(self._route_btn)

        self._survival_btn = QPushButton("🛡 保命 OFF")
        self._survival_btn.setEnabled(False)
        self._survival_btn.setToolTip("一鍵開關智慧血量／護盾保命監控（啟動模擬後可用）")
        if on_toggle_survival is not None:
            self._survival_btn.clicked.connect(on_toggle_survival)
        else:
            self._survival_btn.clicked.connect(lambda: self._on_navigate("survival"))
        hdr.addWidget(self._survival_btn)

        stop_btn = QPushButton("⏹ 急停巨集")
        set_button_variant(stop_btn, "danger")
        stop_btn.setToolTip("立即停止所有執行中的巨集與自動化動作（全域熱鍵 F12）")
        stop_btn.clicked.connect(on_stop_all)
        hdr.addWidget(stop_btn)
        root.addLayout(hdr)

        # ── P1 / P2 虛擬控制器卡片 ──
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(12)

        self._p1_owner = QLabel("待命")
        self._p1_meta = make_label("載入中…", "muted")
        ctrl_row.addWidget(
            self._build_player_card(
                "p1", "P1", "p1_badge", "虛擬控制器 1", self._p1_owner, self._p1_meta, "controllers"
            ),
            1,
        )

        self._p2_owner = QLabel("待命")
        self._p2_meta = make_label("載入中…", "muted")
        ctrl_row.addWidget(
            self._build_player_card(
                "p2", "P2", "p2_badge", "虛擬控制器 2", self._p2_owner, self._p2_meta, "follow"
            ),
            1,
        )
        root.addLayout(ctrl_row)

        # ── 單一統一自動跟隨狀態卡 ──
        fcard = make_card("true")
        fl = QVBoxLayout(fcard)
        fl.setContentsMargins(16, 14, 16, 14)
        fl.setSpacing(10)

        fhdr = QHBoxLayout()
        fhdr.addWidget(make_label("🧭 自動跟隨 v2（隨主控自動切換方向）", "h2"))
        fhdr.addStretch()
        go_f = QPushButton("前往設定 →")
        set_button_variant(go_f, "ghost")
        go_f.clicked.connect(lambda: self._on_navigate("follow"))
        fhdr.addWidget(go_f)
        fl.addLayout(fhdr)

        sub = make_card("elev")
        sl = QHBoxLayout(sub)
        sl.setContentsMargins(14, 12, 14, 12)
        sl.setSpacing(12)

        fleft = QVBoxLayout()
        fleft.setSpacing(5)
        top_l = QHBoxLayout()
        top_l.setSpacing(6)
        self._follow_from_badge = make_label("P2", "p2_badge")
        self._follow_to_badge = make_label("P1", "p1_badge")
        self._follow_hk_lbl = make_label("F6", "keycap")
        top_l.addWidget(self._follow_from_badge)
        top_l.addWidget(make_label("→", "muted"))
        top_l.addWidget(self._follow_to_badge)
        self._follow_dir_desc = make_label("副手自動跟隨主控", "muted")
        top_l.addWidget(self._follow_dir_desc)
        top_l.addWidget(self._follow_hk_lbl)
        top_l.addStretch()
        fleft.addLayout(top_l)

        self._follow_info_lbl = make_label("○ 待命（啟動模擬後可用）", "mono")
        fleft.addWidget(self._follow_info_lbl)
        sl.addLayout(fleft, 1)

        self._follow_btn = QPushButton("▶ 開始跟隨")
        set_button_variant(self._follow_btn, "success")
        self._follow_btn.setMinimumWidth(116)
        self._follow_btn.setEnabled(False)
        self._follow_btn.clicked.connect(self._on_toggle_follow)
        sl.addWidget(self._follow_btn)

        fl.addWidget(sub)
        root.addWidget(fcard)

        # ── 下半部：快速巨集槽 + 全局熱鍵速查 ──
        bot = QGridLayout()
        bot.setSpacing(12)

        mcard = make_card("true")
        ml = QVBoxLayout(mcard)
        ml.setContentsMargins(16, 14, 16, 14)
        ml.setSpacing(8)
        mhdr = QHBoxLayout()
        mhdr.addWidget(make_label("🎬 快速巨集槽（雙軌 v2）", "h2"))
        mhdr.addStretch()
        go_m = QPushButton("巨集中心與雙軌編輯器 →")
        set_button_variant(go_m, "ghost")
        go_m.clicked.connect(lambda: self._on_navigate("macros"))
        mhdr.addWidget(go_m)
        ml.addLayout(mhdr)

        self._macro_list_layout = QVBoxLayout()
        self._macro_list_layout.setSpacing(6)
        ml.addLayout(self._macro_list_layout)
        ml.addStretch()
        bot.addWidget(mcard, 0, 0)

        hkcard = make_card("true")
        hkl = QVBoxLayout(hkcard)
        hkl.setContentsMargins(16, 14, 16, 14)
        hkl.setSpacing(8)
        hkhdr = QHBoxLayout()
        hkhdr.addWidget(make_label("⌨ 熱鍵速查 & 手把備忘", "h2"))
        hkhdr.addStretch()
        edit_rem_btn = QPushButton("📝 編輯")
        set_button_variant(edit_rem_btn, "ghost")
        edit_rem_btn.clicked.connect(
            lambda: self._on_open_remarks()
            if self._on_open_remarks
            else self._on_navigate("controllers")
        )
        hkhdr.addWidget(edit_rem_btn)
        hkl.addLayout(hkhdr)

        self._hk_grid = QGridLayout()
        self._hk_grid.setVerticalSpacing(6)
        self._hk_grid.setHorizontalSpacing(8)
        hkl.addLayout(self._hk_grid)

        hkl.addWidget(make_divider())
        hkl.addWidget(make_label("📝 實體手把外鍵備忘", "muted"))
        self._remarks_layout = QVBoxLayout()
        self._remarks_layout.setSpacing(4)
        hkl.addLayout(self._remarks_layout)
        hkl.addStretch()
        bot.addWidget(hkcard, 0, 1)

        bot.setColumnStretch(0, 6)
        bot.setColumnStretch(1, 5)
        root.addLayout(bot)

        # ── 底部精簡條：本次實戰統計 + 前景保護狀態 ──
        stat_card = make_card("true")
        stl = QHBoxLayout(stat_card)
        stl.setContentsMargins(14, 9, 14, 9)
        stl.setSpacing(10)
        stl.addWidget(make_label("📊 實戰統計", "gold"))
        self._stats_summary_lbl = make_label(
            "⏱ 00:00 · 🧭 — · 🔓 脫困 0 · 🧪 保命 0 · 🤸 同步閃避 0 · 🎬 巨集 0",
            "mono",
        )
        stl.addWidget(self._stats_summary_lbl, 1)

        self._focus_badge = make_label("⏸ 非遊戲視窗（已靜默）", "gold")
        self._focus_badge.setVisible(False)
        stl.addWidget(self._focus_badge)

        rst_btn = QPushButton("重置")
        set_button_variant(rst_btn, "ghost")
        if on_reset_stats is not None:
            rst_btn.clicked.connect(on_reset_stats)
        stl.addWidget(rst_btn)
        root.addWidget(stat_card)
        root.addStretch()

    def _build_player_card(
        self,
        card_kind: str,
        badge: str,
        badge_role: str,
        title: str,
        owner_lbl: QLabel,
        meta_lbl: QLabel,
        target_page: str,
    ) -> QWidget:
        card = make_card(card_kind)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        row1 = QHBoxLayout()
        row1.addWidget(make_label(badge, badge_role))
        row1.addWidget(make_label(title, "h2"))
        row1.addStretch()
        owner_lbl.setStyleSheet(
            "background: #1C212C; color: #CBD5E1; border: 1px solid #2E3646;"
            "border-radius: 5px; padding: 2px 8px; font-size: 12px; font-weight: 700;"
        )
        row1.addWidget(owner_lbl)
        lay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(meta_lbl)
        row2.addStretch()
        link = QPushButton("調整 →")
        set_button_variant(link, "ghost")
        link.clicked.connect(lambda: self._on_navigate(target_page))
        row2.addWidget(link)
        lay.addLayout(row2)
        return card

    # ── 即時刷新 API ────────────────────────────────────────────────────

    def update_controllers(
        self,
        *,
        p1_owner: str,
        p2_owner: str,
        p1_meta: str,
        p2_meta: str,
        active_player: int,
        route_hotkey_text: str,
        sim_running: bool,
    ) -> None:
        self._p1_owner.setText(p1_owner)
        self._p2_owner.setText(p2_owner)
        self._p1_meta.setText(p1_meta)
        self._p2_meta.setText(p2_meta)
        self._route_btn.setEnabled(sim_running)
        hk_part = f" [{route_hotkey_text}]" if route_hotkey_text else ""
        if active_player == 1:
            self._route_btn.setText(f"⇄ 主控 P2{hk_part}")
            set_button_variant(self._route_btn, "gold")
        else:
            self._route_btn.setText(f"⇄ 主控 P1{hk_part}")
            set_button_variant(self._route_btn, "")

    def update_follow_card(
        self,
        *,
        sim_running: bool,
        running: bool,
        paused_for_macro: bool,
        active_player: int,
        info_text: str,
        hotkey_text: str,
    ) -> None:
        if active_player == 0:
            self._follow_from_badge.setText("P2")
            self._follow_from_badge.setProperty("role", "p2_badge")
            self._follow_to_badge.setText("P1")
            self._follow_to_badge.setProperty("role", "p1_badge")
            self._follow_dir_desc.setText("主控 P1 · 自動操作控制器 2 跟隨")
        else:
            self._follow_from_badge.setText("P1")
            self._follow_from_badge.setProperty("role", "p1_badge")
            self._follow_to_badge.setText("P2")
            self._follow_to_badge.setProperty("role", "p2_badge")
            self._follow_dir_desc.setText("主控 P2 · 自動操作控制器 1 跟隨")
        repolish(self._follow_from_badge)
        repolish(self._follow_to_badge)

        self._follow_hk_lbl.setText(hotkey_text)
        self._follow_info_lbl.setText(info_text)
        self._follow_btn.setEnabled(sim_running)
        if running or paused_for_macro:
            self._follow_btn.setText("⏹ 停止跟隨")
            set_button_variant(self._follow_btn, "danger")
        else:
            self._follow_btn.setText("▶ 開始跟隨")
            set_button_variant(self._follow_btn, "success")

    def update_survival_status(
        self,
        *,
        sim_running: bool,
        monitoring: bool,
        summary_text: str,
        alert_active: bool,
    ) -> None:
        self._survival_btn.setEnabled(sim_running)
        if not monitoring:
            self._survival_btn.setText("🛡 保命：OFF")
            set_button_variant(self._survival_btn, "")
        elif alert_active:
            self._survival_btn.setText(summary_text or "🛡 血量過低！")
            set_button_variant(self._survival_btn, "danger")
        else:
            self._survival_btn.setText(summary_text or "🛡 保命：ON")
            set_button_variant(self._survival_btn, "success")

    def update_session_stats(self, text: str, *, focus_paused: bool = False) -> None:
        self._stats_summary_lbl.setText(text)
        self._focus_badge.setVisible(bool(focus_paused))

    def update_macro_summary(
        self,
        items: list[dict],
        *,
        sim_running: bool,
    ) -> None:
        while self._macro_list_layout.count():
            child = self._macro_list_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not items:
            self._macro_list_layout.addWidget(make_label("尚未新增巨集槽位", "muted"))
            return

        for item in items:
            row_card = make_card("elev")
            rl = QHBoxLayout(row_card)
            rl.setContentsMargins(10, 7, 10, 7)
            rl.setSpacing(8)
            rl.addWidget(make_label(item["hotkey"], "keycap"))
            name_col = QVBoxLayout()
            name_col.setSpacing(1)
            name_col.addWidget(QLabel(item["name"]))
            if item.get("remark"):
                name_col.addWidget(make_label(f"🎮 {item['remark']}", "gold"))
            rl.addLayout(name_col, 1)

            tgt = str(item.get("target", "p1"))
            t_txt, t_role = _TARGET_BADGE.get(tgt, ("P1", "p1_badge"))
            rl.addWidget(make_label(t_txt, t_role))

            cd = float(item.get("countdown", 0.0))
            mode = str(item.get("mode", "once"))
            if item["running"] and item.get("armed"):
                rl.addWidget(make_label("⚔ 待命中", "gold"))
            elif item["running"] and cd > 0.0:
                rl.addWidget(make_label(f"⏱ {cd:.0f}s", "gold"))
            else:
                rl.addWidget(make_label(_MODE_SHORT.get(mode, mode), "muted"))

            btn = QPushButton("⏹ 停止" if item["running"] else "▶ 播放")
            set_button_variant(btn, "danger" if item["running"] else "gold")
            btn.setEnabled(sim_running and item["has_script"])
            idx = item["index"]
            btn.clicked.connect(lambda _c=False, i=idx: self._on_toggle_macro(i))
            rl.addWidget(btn)
            self._macro_list_layout.addWidget(row_card)

    def update_hotkey_cheat_sheet(
        self, rows: list[tuple[str, str] | tuple[str, str, str]]
    ) -> None:
        while self._hk_grid.count():
            child = self._hk_grid.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for r, entry in enumerate(rows):
            label = entry[0]
            spec = entry[1]
            remark = entry[2] if len(entry) >= 3 else ""
            self._hk_grid.addWidget(make_label(label, "muted"), r, 0)
            key_txt = f"{spec} · 🎮{remark}" if (spec and remark) else (spec or "未設定")
            lbl = make_label(key_txt, "keycap")
            lbl.setWordWrap(True)
            self._hk_grid.addWidget(lbl, r, 1)
        self._hk_grid.setColumnStretch(0, 0)
        self._hk_grid.setColumnStretch(1, 1)

    def update_hardware_remarks(self, remarks: list[dict[str, str]]) -> None:
        while self._remarks_layout.count():
            child = self._remarks_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        if not remarks:
            empty = make_label("尚未記錄（點右上角「編輯」可記下背鍵/特殊鍵對應）", "muted")
            empty.setWordWrap(True)
            self._remarks_layout.addWidget(empty)
            return
        for item in remarks:
            note_part = f" · {item['note']}" if item.get("note") else ""
            row_lbl = QLabel(
                f"<span style='color:#D8A956;font-weight:700;'>🎮 {item['physical']}</span>"
                f" <span style='color:#8B96AD;'>=</span> "
                f"<span style='color:#E5E7EB;font-family:Consolas;font-weight:700;'>[{item['key'].upper()}]</span>"
                f"<span style='color:#8B96AD;'>{note_part}</span>"
            )
            row_lbl.setWordWrap(True)
            self._remarks_layout.addWidget(row_lbl)
