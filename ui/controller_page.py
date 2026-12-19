"""
ui/controller_page.py
PySide6 Qt6 控制器按鍵映射頁：
  - 頂部 P1（控制器 1・橘金）/ P2（控制器 2・青藍）分段切換
  - 「實體手把互動映射」（整合 InteractiveGamepadWidget + 預設管理）與「鍵盤映射」子切換
"""

from __future__ import annotations

import threading
import webbrowser
from typing import Callable

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.constants import (
    BUTTON_NAMES,
    PHYSICAL_BUTTON_DISPLAY,
)
from core.gamepad_preset_manager import GamepadPresetManager
from core.hidhide_manager import (
    HIDHIDE_RELEASES_PAGE,
    HIDHIDE_VERSION,
    HidDeviceInfo,
    apply_hide_for_poe2,
    detect_poe2_exe_paths,
    disable_hidhide_cloak,
    download_and_install_hidhide,
    get_hidhide_status,
)
from core.hotkey_capture import KeyboardCaptureSession
from core.profile_manager import CONTROLLER_COUNT, ProfileManager
from ui.gamepad_diagram import InteractiveGamepadWidget
from ui.qt_utils import (
    MainThreadDispatcher,
    make_card,
    make_divider,
    make_label,
    repolish,
    set_button_variant,
)


class ControllerPage(QWidget):
    """P1 / P2 控制器映射設定頁（互動手把圖 + 鍵盤綁定清單）。"""

    def __init__(
        self,
        *,
        profile_manager: ProfileManager,
        dispatcher: MainThreadDispatcher,
        on_bindings_changed: Callable[[], None],
        on_capture_start: Callable[[], None],
        on_capture_end: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._profiles = profile_manager
        self._dispatcher = dispatcher
        self._on_bindings_changed = on_bindings_changed
        self._on_capture_start = on_capture_start
        self._on_capture_end = on_capture_end
        self._preset_mgr = GamepadPresetManager()

        self._ctrl_index: int = 0
        self._selected_phys_code: str = "BTN_SOUTH"
        self._captured_key: str | None = None
        self._kb_session: KeyboardCaptureSession | None = None
        self._rem_session: KeyboardCaptureSession | None = None
        self._preset_list: list[dict] = []
        self._slot_texts: list[str] = [f"控制器 {i + 1}" for i in range(CONTROLLER_COUNT)]
        self._hidhide_loaded: bool = False
        self._hidhide_busy: bool = False
        self._hidhide_dev_cbs: list[tuple[QCheckBox, HidDeviceInfo]] = []

        self._build_ui()
        self.reload_from_profile()

    # ── UI 建構 ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        # 頂部標題 + P1/P2 分段切換
        hdr = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label("控制器按鍵映射", "h1"))
        tcol.addWidget(
            make_label(
                "點擊互動式手把圖（含背鍵 P1/P2）即時重綁，或切換鍵盤按鍵映射",
                "muted",
            )
        )
        hdr.addLayout(tcol)
        hdr.addStretch()

        self._slot_pill = make_label("控制器 1", "p1_badge")
        hdr.addWidget(self._slot_pill)

        seg = QWidget()
        seg.setProperty("segwrap", "true")
        sl = QHBoxLayout(seg)
        sl.setContentsMargins(4, 4, 4, 4)
        sl.setSpacing(4)
        self._ctrl_seg_btns: list[QPushButton] = []
        for i in range(CONTROLLER_COUNT):
            btn = QPushButton(f"控制器 {i + 1}（P{i + 1}）")
            btn.setProperty("seg", "true")
            btn.clicked.connect(lambda _c=False, ci=i: self._select_controller(ci))
            sl.addWidget(btn)
            self._ctrl_seg_btns.append(btn)
        hdr.addWidget(seg)
        root.addLayout(hdr)

        # 子模式切換（實體手把互動圖 / 鍵盤映射）
        sub_row = QHBoxLayout()
        sub_seg = QWidget()
        sub_seg.setProperty("segwrap", "true")
        sub_l = QHBoxLayout(sub_seg)
        sub_l.setContentsMargins(4, 4, 4, 4)
        sub_l.setSpacing(4)

        self._sub_phys_btn = QPushButton("🎮 實體手把互動映射")
        self._sub_phys_btn.setProperty("seg", "true")
        self._sub_phys_btn.clicked.connect(lambda: self._select_sub_mode(0))
        sub_l.addWidget(self._sub_phys_btn)

        self._sub_kb_btn = QPushButton("⌨ 鍵盤按鍵映射")
        self._sub_kb_btn.setProperty("seg", "true")
        self._sub_kb_btn.clicked.connect(lambda: self._select_sub_mode(1))
        sub_l.addWidget(self._sub_kb_btn)

        self._sub_rem_btn = QPushButton("📝 手把外鍵備忘")
        self._sub_rem_btn.setProperty("seg", "true")
        self._sub_rem_btn.clicked.connect(lambda: self._select_sub_mode(2))
        sub_l.addWidget(self._sub_rem_btn)

        self._sub_hide_btn = QPushButton("🙈 對 POE2 隱藏手把")
        self._sub_hide_btn.setProperty("seg", "true")
        self._sub_hide_btn.setToolTip(
            "透過官方 HidHide 核心過濾驅動，僅對 POE2 隱藏實體手把（Auto_POE2 與其他遊戲不受影響）"
        )
        self._sub_hide_btn.clicked.connect(lambda: self._select_sub_mode(3))
        sub_l.addWidget(self._sub_hide_btn)
        sub_row.addWidget(sub_seg)
        sub_row.addStretch()
        root.addLayout(sub_row)

        self._sub_stack = QStackedWidget()
        self._sub_stack.addWidget(self._build_physical_view())
        self._sub_stack.addWidget(self._build_keyboard_view())
        self._sub_stack.addWidget(self._build_remarks_view())
        self._sub_stack.addWidget(self._build_hidhide_view())
        root.addWidget(self._sub_stack, 1)

        self._select_controller(0)
        self._select_sub_mode(0)

    def _build_physical_view(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        # 左側：互動向量手把圖卡片
        left_card = make_card("true")
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(16, 14, 16, 14)
        ll.setSpacing(8)
        top_l = QHBoxLayout()
        top_l.addWidget(make_label("點擊手把按鍵選擇映射目標（實體按壓即時發光）", "muted"))
        top_l.addStretch()
        top_l.addWidget(make_label("XInput / SDL HID", "gold"))
        ll.addLayout(top_l)

        self._gamepad_diagram = InteractiveGamepadWidget()
        self._gamepad_diagram.button_selected.connect(self._on_diagram_button_selected)
        ll.addWidget(self._gamepad_diagram, 1)
        lay.addWidget(left_card, 7)

        # 右側：選取鍵檢查器 + 預設管理
        right_card = make_card("true")
        rl = QVBoxLayout(right_card)
        rl.setContentsMargins(16, 14, 16, 14)
        rl.setSpacing(10)

        rl.addWidget(make_label("已選取實體按鍵", "muted"))
        self._phys_code_lbl = make_label("BTN_SOUTH", "keycap")
        rl.addWidget(self._phys_code_lbl)
        self._phys_desc_lbl = make_label(
            PHYSICAL_BUTTON_DISPLAY.get("BTN_SOUTH", "BTN_SOUTH"), "muted"
        )
        rl.addWidget(self._phys_desc_lbl)

        rl.addWidget(make_divider())

        rl.addWidget(make_label("映射至虛擬 Xbox 360 按鈕：", "h2"))
        self._phys_vbtn_combo = QComboBox()
        self._phys_vbtn_combo.addItem("（未綁定）")
        for name in BUTTON_NAMES:
            if not name.startswith("LS "):
                self._phys_vbtn_combo.addItem(name)
        rl.addWidget(self._phys_vbtn_combo)

        btn_row = QHBoxLayout()
        apply_btn = QPushButton("✓ 套用映射")
        set_button_variant(apply_btn, "gold")
        apply_btn.clicked.connect(self._apply_physical_binding)
        btn_row.addWidget(apply_btn)

        clear_btn = QPushButton("清除此鍵")
        set_button_variant(clear_btn, "ghost")
        clear_btn.clicked.connect(self._clear_physical_binding)
        btn_row.addWidget(clear_btn)
        rl.addLayout(btn_row)

        rl.addWidget(make_divider())

        rl.addWidget(make_label("手把預設配置（presets）", "h2"))
        self._preset_combo = QComboBox()
        rl.addWidget(self._preset_combo)

        pbtn_row = QHBoxLayout()
        load_p = QPushButton("套用預設")
        load_p.clicked.connect(self._apply_selected_preset)
        pbtn_row.addWidget(load_p)

        save_p = QPushButton("另存自訂…")
        set_button_variant(save_p, "ghost")
        save_p.clicked.connect(self._save_custom_preset)
        pbtn_row.addWidget(save_p)

        del_p = QPushButton("刪除自訂")
        set_button_variant(del_p, "ghost")
        del_p.clicked.connect(self._delete_custom_preset)
        pbtn_row.addWidget(del_p)
        rl.addLayout(pbtn_row)

        self._phys_count_lbl = make_label("目前綁定：0 條", "mono")
        rl.addWidget(self._phys_count_lbl)
        rl.addStretch()

        lay.addWidget(right_card, 5)
        return page

    def _build_keyboard_view(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        # 新增鍵盤綁定卡
        add_card = make_card("true")
        al = QHBoxLayout(add_card)
        al.setContentsMargins(16, 12, 16, 12)
        al.setSpacing(10)

        al.addWidget(make_label("鍵盤按鍵：", "muted"))
        self._kb_cap_btn = QPushButton("點擊後按任意鍵")
        self._kb_cap_btn.setMinimumWidth(160)
        self._kb_cap_btn.clicked.connect(self._start_kb_capture)
        al.addWidget(self._kb_cap_btn)

        al.addWidget(make_label("→ 虛擬輸出：", "muted"))
        self._kb_vbtn_combo = QComboBox()
        self._kb_vbtn_combo.addItems(BUTTON_NAMES)
        self._kb_vbtn_combo.setMinimumWidth(140)
        al.addWidget(self._kb_vbtn_combo)

        add_btn = QPushButton("+ 新增／更新綁定")
        set_button_variant(add_btn, "gold")
        add_btn.clicked.connect(self._add_keyboard_binding)
        al.addWidget(add_btn)
        al.addStretch()
        lay.addWidget(add_card)

        # 目前鍵盤綁定清單
        list_card = make_card("true")
        ll = QVBoxLayout(list_card)
        ll.setContentsMargins(14, 12, 14, 12)
        ll.addWidget(make_label("目前已設定的鍵盤綁定", "h2"))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self._kb_list_layout = QVBoxLayout(body)
        self._kb_list_layout.setContentsMargins(2, 4, 2, 4)
        self._kb_list_layout.setSpacing(6)
        self._kb_list_layout.addStretch()
        scroll.setWidget(body)
        ll.addWidget(scroll, 1)

        lay.addWidget(list_card, 1)
        return page

    def _build_remarks_view(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        # 說明提示卡
        tip_card = make_card("elev")
        tl = QVBoxLayout(tip_card)
        tl.setContentsMargins(14, 10, 14, 10)
        tl.setSpacing(4)
        tl.addWidget(make_label("💡 為什麼需要手把外鍵備忘？", "gold"))
        tip_lbl = make_label(
            "XInput 模式受限於 Windows 協定，背鍵（L4/R4）與 Home 旁特殊鍵無法由程式直接讀取，"
            "通常需在手把原廠軟體（如 GameSir Connect）設為鍵盤熱鍵（例如 F9、F10）。\n"
            "在此記錄後，程式會自動在「總覽儀表板」「巨集中心」「自動跟隨」的對應熱鍵旁顯示備註標籤，方便隨時查閱！",
            "muted",
        )
        tip_lbl.setWordWrap(True)
        tl.addWidget(tip_lbl)
        lay.addWidget(tip_card)

        # 新增備忘列
        add_card = make_card("true")
        al = QHBoxLayout(add_card)
        al.setContentsMargins(14, 12, 14, 12)
        al.setSpacing(8)

        al.addWidget(make_label("實體按鍵：", "muted"))
        self._rem_phys_edit = QLineEdit()
        self._rem_phys_edit.setPlaceholderText("例如：左背鍵 (L4) / Home 左側鍵")
        al.addWidget(self._rem_phys_edit, 2)

        al.addWidget(make_label("對應鍵盤鍵：", "muted"))
        self._rem_key_edit = QLineEdit()
        self._rem_key_edit.setPlaceholderText("F9 / F10")
        self._rem_key_edit.setFixedWidth(84)
        al.addWidget(self._rem_key_edit)

        self._rem_cap_btn = QPushButton("捕獲")
        set_button_variant(self._rem_cap_btn, "ghost")
        self._rem_cap_btn.setToolTip("點擊後直接按手把背鍵或鍵盤鍵自動填入")
        self._rem_cap_btn.clicked.connect(self._start_remark_key_capture)
        al.addWidget(self._rem_cap_btn)

        al.addWidget(make_label("用途備註：", "muted"))
        self._rem_note_edit = QLineEdit()
        self._rem_note_edit.setPlaceholderText("選填，如：切換主控 P1↔P2 / 副手 Buff")
        al.addWidget(self._rem_note_edit, 2)

        add_btn = QPushButton("+ 新增備忘")
        set_button_variant(add_btn, "gold")
        add_btn.clicked.connect(self._add_hardware_remark)
        al.addWidget(add_btn)
        lay.addWidget(add_card)

        # 已儲存備忘清單
        list_card = make_card("true")
        ll = QVBoxLayout(list_card)
        ll.setContentsMargins(14, 12, 14, 12)
        ll.addWidget(make_label("目前已記錄的實體手把外鍵備忘（全域共用）", "h2"))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self._rem_list_layout = QVBoxLayout(body)
        self._rem_list_layout.setContentsMargins(2, 4, 2, 4)
        self._rem_list_layout.setSpacing(6)
        self._rem_list_layout.addStretch()
        scroll.setWidget(body)
        ll.addWidget(scroll, 1)

        lay.addWidget(list_card, 1)
        return page

    # ── 切換與外部同步 API ────────────────────────────────────────────

    def _select_controller(self, idx: int) -> None:
        self._ctrl_index = idx
        for i, btn in enumerate(self._ctrl_seg_btns):
            btn.setProperty("active", "true" if i == idx else "false")
            repolish(btn)
        self._slot_pill.setProperty("role", "p1_badge" if idx == 0 else "p2_badge")
        self._slot_pill.setText(self._slot_texts[idx])
        repolish(self._slot_pill)
        self._refresh_current_controller_ui()

    def _select_sub_mode(self, sub_idx: int) -> None:
        self._sub_stack.setCurrentIndex(sub_idx)
        self._sub_phys_btn.setProperty("active", "true" if sub_idx == 0 else "false")
        self._sub_kb_btn.setProperty("active", "true" if sub_idx == 1 else "false")
        self._sub_rem_btn.setProperty("active", "true" if sub_idx == 2 else "false")
        self._sub_hide_btn.setProperty("active", "true" if sub_idx == 3 else "false")
        repolish(self._sub_phys_btn)
        repolish(self._sub_kb_btn)
        repolish(self._sub_rem_btn)
        repolish(self._sub_hide_btn)
        if sub_idx == 3 and not self._hidhide_loaded:
            self._refresh_hidhide_ui()

    def open_remarks_tab(self) -> None:
        """從外部（如總覽儀表板）直接跳轉至手把外鍵備忘分頁。"""
        self._select_sub_mode(2)

    def update_slot_label(self, controller_index: int, text: str) -> None:
        if 0 <= controller_index < len(self._slot_texts):
            self._slot_texts[controller_index] = text
            if controller_index == self._ctrl_index:
                self._slot_pill.setText(text)

    def set_live_physical_press(self, code: str, pressed: bool) -> None:
        self._gamepad_diagram.set_live_pressed(code, pressed)

    def reload_from_profile(self) -> None:
        self._reload_presets()
        self._refresh_current_controller_ui()
        self._refresh_remarks_list()

    def force_cancel_capture(self) -> None:
        if self._kb_session is not None:
            self._kb_session.cancel()
            self._kb_session = None
            set_button_variant(self._kb_cap_btn, "")
            self._kb_cap_btn.setText(self._captured_key or "點擊後按任意鍵")
            self._on_capture_end()
        if self._rem_session is not None:
            self._rem_session.cancel()
            self._rem_session = None
            set_button_variant(self._rem_cap_btn, "ghost")
            self._rem_cap_btn.setText("捕獲")
            self._on_capture_end()

    # ── 實體手把互動邏輯 ──────────────────────────────────────────────

    def _refresh_current_controller_ui(self) -> None:
        phys = self._profiles.get_physical_bindings(self._ctrl_index)
        pmap = {b["physical_button"]: b["button"] for b in phys}
        self._gamepad_diagram.set_bindings(pmap)
        self._phys_count_lbl.setText(f"目前實體綁定：{len(pmap)} 條")
        self._on_diagram_button_selected(self._selected_phys_code)
        self._refresh_keyboard_list()

    def _on_diagram_button_selected(self, code: str) -> None:
        self._selected_phys_code = code
        self._gamepad_diagram.set_selected_code(code)
        self._phys_code_lbl.setText(code)
        self._phys_desc_lbl.setText(PHYSICAL_BUTTON_DISPLAY.get(code, code))

        phys = self._profiles.get_physical_bindings(self._ctrl_index)
        mapped = next(
            (b["button"] for b in phys if b["physical_button"] == code),
            "（未綁定）",
        )
        idx = self._phys_vbtn_combo.findText(mapped)
        self._phys_vbtn_combo.setCurrentIndex(max(0, idx))

    def _apply_physical_binding(self) -> None:
        target = self._phys_vbtn_combo.currentText()
        if target == "（未綁定）":
            self._clear_physical_binding()
            return
        phys = [
            b
            for b in self._profiles.get_physical_bindings(self._ctrl_index)
            if b["physical_button"] != self._selected_phys_code
        ]
        phys.append({"physical_button": self._selected_phys_code, "button": target})
        self._profiles.set_physical_bindings(self._ctrl_index, phys)
        self._on_bindings_changed()
        self._refresh_current_controller_ui()

    def _clear_physical_binding(self) -> None:
        phys = [
            b
            for b in self._profiles.get_physical_bindings(self._ctrl_index)
            if b["physical_button"] != self._selected_phys_code
        ]
        self._profiles.set_physical_bindings(self._ctrl_index, phys)
        self._on_bindings_changed()
        self._refresh_current_controller_ui()

    def _reload_presets(self) -> None:
        self._preset_list = self._preset_mgr.list_all()
        self._preset_combo.clear()
        for p in self._preset_list:
            tag = "內建" if p.get("is_builtin") else "自訂"
            self._preset_combo.addItem(f"[{tag}] {p['name']}")

    def _apply_selected_preset(self) -> None:
        idx = self._preset_combo.currentIndex()
        if not (0 <= idx < len(self._preset_list)):
            return
        preset = self._preset_list[idx]
        bindings = self._preset_mgr.load(preset["path"])
        self._profiles.set_physical_bindings(self._ctrl_index, bindings)
        self._on_bindings_changed()
        self._refresh_current_controller_ui()

    def _save_custom_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "儲存自訂預設", "請輸入預設名稱：")
        if not ok or not name.strip():
            return
        phys = self._profiles.get_physical_bindings(self._ctrl_index)
        try:
            self._preset_mgr.save_user(name.strip(), "", phys)
        except Exception as exc:
            QMessageBox.critical(self, "儲存失敗", str(exc))
            return
        self._reload_presets()

    def _delete_custom_preset(self) -> None:
        idx = self._preset_combo.currentIndex()
        if not (0 <= idx < len(self._preset_list)):
            return
        preset = self._preset_list[idx]
        if preset.get("is_builtin"):
            QMessageBox.information(self, "無法刪除", "內建預設不可刪除。")
            return
        self._preset_mgr.delete_user(preset["path"])
        self._reload_presets()

    # ── 鍵盤映射邏輯 ──────────────────────────────────────────────────

    def _start_kb_capture(self) -> None:
        if self._kb_session is not None and self._kb_session.active:
            self.force_cancel_capture()
            return
        self._on_capture_start()
        set_button_variant(self._kb_cap_btn, "capture")
        self._kb_cap_btn.setText("請按任意鍵…")
        self._kb_session = KeyboardCaptureSession(
            on_key=self._on_kb_captured,
            schedule=self._dispatcher.post,
        )
        self._kb_session.start()

    def _on_kb_captured(self, key: str) -> None:
        self._kb_session = None
        self._captured_key = key.strip().lower()
        set_button_variant(self._kb_cap_btn, "")
        self._kb_cap_btn.setText(f"[{self._captured_key.upper()}]")
        self._on_capture_end()

    def _add_keyboard_binding(self) -> None:
        if not self._captured_key:
            QMessageBox.information(self, "提示", "請先點擊按鈕捕獲一個鍵盤按鍵。")
            return
        vbtn = self._kb_vbtn_combo.currentText()
        kb = [
            b
            for b in self._profiles.get_bindings(self._ctrl_index)
            if b["key"].lower() != self._captured_key
        ]
        kb.append({"key": self._captured_key, "button": vbtn})
        self._profiles.set_bindings(self._ctrl_index, kb)
        self._on_bindings_changed()
        self._refresh_keyboard_list()

    def _delete_keyboard_binding(self, key: str) -> None:
        kb = [
            b
            for b in self._profiles.get_bindings(self._ctrl_index)
            if b["key"].lower() != key.lower()
        ]
        self._profiles.set_bindings(self._ctrl_index, kb)
        self._on_bindings_changed()
        self._refresh_keyboard_list()

    def _refresh_keyboard_list(self) -> None:
        while self._kb_list_layout.count() > 1:
            child = self._kb_list_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        bindings = self._profiles.get_bindings(self._ctrl_index)
        if not bindings:
            self._kb_list_layout.insertWidget(
                0, make_label("此控制器尚未設定鍵盤綁定", "muted")
            )
            return

        for idx, item in enumerate(bindings):
            row_card = make_card("elev")
            rl = QHBoxLayout(row_card)
            rl.setContentsMargins(12, 7, 12, 7)
            rl.addWidget(make_label(item["key"].upper(), "keycap"))
            rl.addWidget(make_label("→", "muted"))
            rl.addWidget(QLabel(item["button"]))
            rl.addStretch()
            del_btn = QPushButton("刪除")
            set_button_variant(del_btn, "ghost")
            k = item["key"]
            del_btn.clicked.connect(lambda _c=False, key=k: self._delete_keyboard_binding(key))
            rl.addWidget(del_btn)
            self._kb_list_layout.insertWidget(idx, row_card)

    # ── 實體手把外鍵備忘（Remarks）邏輯 ───────────────────────────────

    def _start_remark_key_capture(self) -> None:
        if self._rem_session is not None and self._rem_session.active:
            self.force_cancel_capture()
            return
        self._on_capture_start()
        set_button_variant(self._rem_cap_btn, "capture")
        self._rem_cap_btn.setText("請按鍵…")
        self._rem_session = KeyboardCaptureSession(
            on_key=self._on_remark_key_captured,
            schedule=self._dispatcher.post,
        )
        self._rem_session.start()

    def _on_remark_key_captured(self, key: str) -> None:
        self._rem_session = None
        self._rem_key_edit.setText(key.strip().upper())
        set_button_variant(self._rem_cap_btn, "ghost")
        self._rem_cap_btn.setText("捕獲")
        self._on_capture_end()

    def _add_hardware_remark(self) -> None:
        phys = self._rem_phys_edit.text().strip()
        key = self._rem_key_edit.text().strip().lower()
        note = self._rem_note_edit.text().strip()
        if not phys or not key:
            QMessageBox.information(
                self, "請填寫完整", "請至少輸入「實體按鍵名稱」與「對應鍵盤鍵」（例如 F9、F10）。"
            )
            return
        remarks = self._profiles.get_hardware_remarks()
        remarks.append({"physical": phys, "key": key, "note": note})
        self._profiles.set_hardware_remarks(remarks)
        self._rem_phys_edit.clear()
        self._rem_key_edit.clear()
        self._rem_note_edit.clear()
        self._refresh_remarks_list()
        self._on_bindings_changed()

    def _delete_hardware_remark(self, idx: int) -> None:
        remarks = self._profiles.get_hardware_remarks()
        if 0 <= idx < len(remarks):
            remarks.pop(idx)
            self._profiles.set_hardware_remarks(remarks)
            self._refresh_remarks_list()
            self._on_bindings_changed()

    def _refresh_remarks_list(self) -> None:
        while self._rem_list_layout.count() > 1:
            child = self._rem_list_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        remarks = self._profiles.get_hardware_remarks()
        if not remarks:
            self._rem_list_layout.insertWidget(
                0,
                make_label(
                    "尚未新增任何備忘。可於上方記錄手把原廠軟體設定的鍵盤熱鍵（例如 左背鍵 → F10）。",
                    "muted",
                ),
            )
            return

        for idx, item in enumerate(remarks):
            row_card = make_card("elev")
            rl = QHBoxLayout(row_card)
            rl.setContentsMargins(12, 8, 12, 8)
            rl.setSpacing(8)

            rl.addWidget(make_label(f"🎮 {item['physical']}", "gold"))
            rl.addWidget(make_label("=", "muted"))
            rl.addWidget(make_label(item["key"].upper(), "keycap"))
            if item.get("note"):
                rl.addWidget(make_label(f"· {item['note']}", "muted"), 1)
            else:
                rl.addStretch()

            del_btn = QPushButton("刪除")
            set_button_variant(del_btn, "ghost")
            del_btn.clicked.connect(
                lambda _c=False, i=idx: self._delete_hardware_remark(i)
            )
            rl.addWidget(del_btn)
            self._rem_list_layout.insertWidget(idx, row_card)

    # ── HidHide：僅對 POE2 隱藏實體手把 ───────────────────────────────

    def _build_hidhide_view(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        # 1. 狀態與驅動安裝卡
        st_card = make_card("true")
        sl = QVBoxLayout(st_card)
        sl.setContentsMargins(16, 14, 16, 14)
        sl.setSpacing(8)

        sh = QHBoxLayout()
        sh.setSpacing(8)
        sh.addWidget(make_label("🙈 對 POE2 隱藏實體手把（官方 Nefarius HidHide）", "h2"))
        sh.addStretch()

        self._hh_install_btn = QPushButton(f"⚡ 一鍵安裝 HidHide v{HIDHIDE_VERSION}")
        set_button_variant(self._hh_install_btn, "gold")
        self._hh_install_btn.setToolTip(
            "下載並以系統管理員身分安裝官方開源過濾驅動 HidHide（與 ViGEmBus 同作者，首次安裝需重開機一次）"
        )
        self._hh_install_btn.clicked.connect(self._on_install_hidhide)
        sh.addWidget(self._hh_install_btn)

        dl_page_btn = QPushButton("🌐 官方頁面")
        set_button_variant(dl_page_btn, "ghost")
        dl_page_btn.clicked.connect(lambda: webbrowser.open(HIDHIDE_RELEASES_PAGE))
        sh.addWidget(dl_page_btn)

        refresh_btn = QPushButton("🔄 重新掃描")
        set_button_variant(refresh_btn, "ghost")
        refresh_btn.clicked.connect(self._refresh_hidhide_ui)
        sh.addWidget(refresh_btn)
        sl.addLayout(sh)

        self._hh_status_lbl = make_label("正在偵測本機 HidHide 狀態…", "muted")
        self._hh_status_lbl.setWordWrap(True)
        sl.addWidget(self._hh_status_lbl)

        desc = make_label(
            "原理：透過 Windows 核心 HID 過濾驅動 HidHide（反向黑名單模式 --inv-on），只對 Path of Exile 2 "
            "隱藏實體手把，POE2 就只會看到 Auto_POE2 建立的 P1/P2 虛擬手把；Auto_POE2 與其他遊戲完全不受影響。",
            "muted",
        )
        desc.setWordWrap(True)
        sl.addWidget(desc)
        lay.addWidget(st_card)

        # 2. 隱藏模式與 POE2 主程式路徑設定卡
        cfg_card = make_card("true")
        cl = QVBoxLayout(cfg_card)
        cl.setContentsMargins(16, 12, 16, 12)
        cl.setSpacing(10)

        m_row = QHBoxLayout()
        m_row.setSpacing(8)
        m_row.addWidget(make_label("隱藏策略：", "muted"))
        self._hh_mode_combo = QComboBox()
        self._hh_mode_combo.setMinimumHeight(30)
        self._hh_mode_combo.addItem(
            "僅對 POE2 隱藏（推薦 · 反向黑名單，不影響 Auto_POE2 與其他遊戲）", True
        )
        self._hh_mode_combo.addItem(
            "對全部程式隱藏，僅放行 Auto_POE2（標準白名單）", False
        )
        m_row.addWidget(self._hh_mode_combo, 1)
        cl.addLayout(m_row)

        p_row = QHBoxLayout()
        p_row.setSpacing(8)
        p_row.addWidget(make_label("POE2 主程式：", "muted"))
        self._hh_poe_edit = QLineEdit()
        self._hh_poe_edit.setMinimumHeight(30)
        self._hh_poe_edit.setPlaceholderText(
            r"例如：C:\Program Files (x86)\Steam\steamapps\common\Path of Exile 2\PathOfExileSteam.exe"
        )
        p_row.addWidget(self._hh_poe_edit, 1)

        auto_poe_btn = QPushButton("🔍 自動偵測")
        set_button_variant(auto_poe_btn, "ghost")
        auto_poe_btn.setToolTip("自動掃描正在執行的 POE2 遊戲行程或常見 Steam／官方安裝路徑")
        auto_poe_btn.clicked.connect(self._on_detect_poe2_exe)
        p_row.addWidget(auto_poe_btn)

        browse_poe_btn = QPushButton("📂 瀏覽…")
        set_button_variant(browse_poe_btn, "ghost")
        browse_poe_btn.clicked.connect(self._on_browse_poe2_exe)
        p_row.addWidget(browse_poe_btn)
        cl.addLayout(p_row)
        lay.addWidget(cfg_card)

        # 3. 實體手把裝置勾選清單
        dev_card = make_card("true")
        dl = QVBoxLayout(dev_card)
        dl.setContentsMargins(16, 12, 16, 12)
        dl.setSpacing(8)
        dl.addWidget(make_label("🎮 選擇要對 POE2 隱藏的實體手把（請勿勾選 ViGEm 虛擬手把）", "h2"))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self._hh_dev_layout = QVBoxLayout(body)
        self._hh_dev_layout.setContentsMargins(4, 4, 4, 4)
        self._hh_dev_layout.setSpacing(6)
        self._hh_dev_layout.addStretch()
        scroll.setWidget(body)
        dl.addWidget(scroll, 1)

        act_row = QHBoxLayout()
        act_row.setSpacing(10)
        self._hh_apply_btn = QPushButton("🙈 一鍵對 POE2 隱藏勾選手把")
        set_button_variant(self._hh_apply_btn, "gold")
        self._hh_apply_btn.setMinimumHeight(34)
        self._hh_apply_btn.clicked.connect(self._on_apply_hidhide)
        act_row.addWidget(self._hh_apply_btn)

        self._hh_disable_btn = QPushButton("👁 取消隱藏（恢復全部可見）")
        set_button_variant(self._hh_disable_btn, "ghost")
        self._hh_disable_btn.setMinimumHeight(34)
        self._hh_disable_btn.clicked.connect(self._on_disable_hidhide)
        act_row.addWidget(self._hh_disable_btn)
        act_row.addStretch()
        dl.addLayout(act_row)

        dl.addWidget(
            make_label(
                "提示：套用或取消隱藏後，若 POE2 正在執行中，請重插一次實體手把（或重開 POE2）即生效。",
                "muted",
            )
        )
        lay.addWidget(dev_card, 1)
        return page

    def _clear_hh_dev_list(self) -> None:
        self._hidhide_dev_cbs.clear()
        while self._hh_dev_layout.count() > 1:
            child = self._hh_dev_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _refresh_hidhide_ui(self) -> None:
        self._hidhide_loaded = True
        st = get_hidhide_status()
        self._clear_hh_dev_list()

        if not self._hh_poe_edit.text().strip():
            # 先從已註冊清單抓，再自動偵測本機 POE2
            reg_poe = [p for p in st.registered_apps if "pathofexile" in p.lower()]
            if reg_poe:
                self._hh_poe_edit.setText(reg_poe[0])
            else:
                detected = detect_poe2_exe_paths()
                if detected:
                    self._hh_poe_edit.setText(detected[0])

        if not st.installed:
            self._hh_status_lbl.setText(
                "⚠ 尚未安裝 HidHide 驅動。點擊右上「⚡ 一鍵安裝 HidHide」即可自動下載並安裝（首次安裝後需重開機一次）。"
            )
            self._hh_install_btn.setVisible(True)
            self._hh_apply_btn.setEnabled(False)
            self._hh_disable_btn.setEnabled(False)
            self._hh_dev_layout.insertWidget(
                0,
                make_label("安裝 HidHide 驅動並重開機後，此處會自動列出你接上的實體手把。", "muted"),
            )
            return

        self._hh_install_btn.setVisible(False)
        self._hh_apply_btn.setEnabled(st.service_running)
        self._hh_disable_btn.setEnabled(st.service_running)

        if not st.service_running:
            self._hh_status_lbl.setText(
                f"⚠ 已找到 HidHideCLI，但 HidHide 核心服務尚未運行（{st.error or '請重開機完成驅動載入'}）。"
            )
        elif st.error:
            self._hh_status_lbl.setText(f"⚠ {st.error}")
        elif st.cloak_on:
            mode_txt = "僅對 POE2 隱藏（反向模式）" if st.inverse_mode else "白名單模式"
            self._hh_status_lbl.setText(
                f"✅ HidHide 運行中 · 目前狀態：🙈 已啟用隱藏（{mode_txt}，共隱藏 {len(st.hidden_devices)} 個裝置）"
            )
        else:
            self._hh_status_lbl.setText(
                "✅ HidHide 驅動已就緒 · 目前狀態：👁 尚未啟用隱藏（勾選下方實體手把後點「一鍵隱藏」即可）"
            )

        if not st.gaming_devices:
            self._hh_dev_layout.insertWidget(
                0,
                make_label("尚未偵測到遊戲手把裝置，請插上實體手把後按「🔄 重新掃描」。", "muted"),
            )
            return

        for idx, dev in enumerate(st.gaming_devices):
            tag = " [虛擬手把 · 勿隱藏]" if dev.is_likely_virtual else (" [已隱藏]" if dev.is_hidden else "")
            state_txt = "" if dev.present else "（目前未連接／休眠）"
            sub_cnt = len(dev.all_instance_paths)
            path_preview = (
                f"{dev.instance_path}（＋{sub_cnt - 1} 個子介面）"
                if sub_cnt > 1
                else dev.instance_path
            )
            label = f"{dev.friendly_name}{tag}{state_txt}  —  {path_preview}"
            cb = QCheckBox(label)
            cb.setToolTip("將同時隱藏以下裝置介面：\n" + "\n".join(dev.all_instance_paths))
            cb.setChecked(dev.is_hidden or (dev.present and not dev.is_likely_virtual))
            if dev.is_likely_virtual:
                cb.setChecked(False)
            self._hh_dev_layout.insertWidget(idx, cb)
            self._hidhide_dev_cbs.append((cb, dev))

    def _on_detect_poe2_exe(self) -> None:
        detected = detect_poe2_exe_paths()
        if not detected:
            QMessageBox.information(
                self,
                "未自動偵測到 POE2",
                "請先開啟 Path of Exile 2 遊戲再按一次「🔍 自動偵測」，\n"
                "或點擊「📂 瀏覽…」手動選擇 PathOfExileSteam.exe / PathOfExile.exe。",
            )
            return
        self._hh_poe_edit.setText(detected[0])

    def _on_browse_poe2_exe(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "選擇 Path of Exile 2 主程式（PathOfExile*.exe）",
            self._hh_poe_edit.text().strip() or r"C:\Program Files (x86)\Steam\steamapps\common",
            "執行檔 (*.exe)",
        )
        if path:
            self._hh_poe_edit.setText(path)

    def _on_apply_hidhide(self) -> None:
        chosen: list[str] = []
        seen: set[str] = set()
        for cb, dev in self._hidhide_dev_cbs:
            if not cb.isChecked():
                continue
            for p in dev.all_instance_paths:
                if p.upper() not in seen:
                    seen.add(p.upper())
                    chosen.append(p)
        inv_mode = bool(self._hh_mode_combo.currentData())
        poe_exe = self._hh_poe_edit.text().strip()
        res = apply_hide_for_poe2(
            device_instances=chosen,
            poe2_exe_paths=[poe_exe] if poe_exe else [],
            inverse_only_poe2=inv_mode,
        )
        if res.ok:
            QMessageBox.information(self, "HidHide 隱藏已啟用", res.message)
        else:
            QMessageBox.warning(self, "套用失敗", res.message)
        self._refresh_hidhide_ui()

    def _on_disable_hidhide(self) -> None:
        res = disable_hidhide_cloak()
        if res.ok:
            QMessageBox.information(self, "已取消隱藏", res.message)
        else:
            QMessageBox.warning(self, "操作失敗", res.message)
        self._refresh_hidhide_ui()

    def _on_install_hidhide(self) -> None:
        if self._hidhide_busy:
            return
        self._hidhide_busy = True
        self._hh_install_btn.setEnabled(False)
        self._hh_status_lbl.setText("正在準備下載官方 HidHide 安裝程式…")

        def _worker() -> None:
            res = download_and_install_hidhide(
                on_progress=lambda msg: self._dispatcher.post(
                    lambda m=msg: self._hh_status_lbl.setText(m)
                )
            )
            self._dispatcher.post(lambda r=res: self._finish_hidhide_install(r))

        threading.Thread(target=_worker, daemon=True, name="HidHideInstaller").start()

    def _finish_hidhide_install(self, res) -> None:
        self._hidhide_busy = False
        self._hh_install_btn.setEnabled(True)
        if res.ok:
            QMessageBox.information(self, "HidHide 安裝完成", res.message)
        elif not res.cancelled:
            QMessageBox.warning(self, "HidHide 安裝未完成", res.message)
        self._refresh_hidhide_ui()
