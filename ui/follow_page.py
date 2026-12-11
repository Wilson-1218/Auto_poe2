"""
ui/follow_page.py
PySide6 Qt6 自動跟隨 v2 頁面（單一統一跟隨槽 + 隨 F9 主控自動切換方向）。

特性：
  - 不再區分「跟隨 1 / 跟隨 2」：目前主控為 P1 時自動執行 P2→P1（控制器 2）；
    按切換主控熱鍵（如 F9）切至 P2 時，即時無縫轉為 P1→P2（控制器 1）
  - 巨集作用於目前副手控制器時短暫禮讓，巨集週期結束後自動恢復跟隨
  - 保留 1080p 零改檔雙訊號融合、小地圖配色（MinimapPalette）、一鍵校準與偵錯窗
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from automation.follow_controller import (
    FOLLOW_STANCE_LABELS,
    STATUS_COLOR,
    STATUS_TEXT,
    FollowController,
    FollowState,
)
from automation.follow_reporter import FollowReporter
from core.controller_gate import ControllerGate
from core.display_utils import desktop_region_to_normalized_1080, resolve_capture_rect
from core.feedback_sound import play_follow_off, play_follow_on
from core.gamepad_manager import GamepadManager
from core.hotkey_capture import KeyboardCaptureSession
from core.hotkey_manager import HotkeyManager
from core.hotkey_spec import (
    format_hotkey_display,
    is_pad_hotkey,
    normalize_hotkey_spec,
    pad_hotkey_dropdown_items,
)
from core.hotkey_validator import find_hotkey_conflicts
from core.profile_manager import ProfileManager
from ui.capture_region_picker import CaptureRegionPickerDialog, grab_virtual_desktop_bgr
from ui.follow_calibration_dialog import FollowCalibrationDialog
from ui.follow_debug_window import FollowDebugWindow
from ui.follow_preview import follow_preview_needs_decoded_bgr
from ui.follow_ui_constants import PREVIEW_FRAME_STRIDE
from ui.qt_utils import (
    MainThreadDispatcher,
    bgr_to_qpixmap,
    make_card,
    make_label,
    repolish,
    set_button_variant,
)
from vision.follow_types import DEFAULT_MINIMAP_REGION
from vision.minimap_palettes import DEFAULT_PALETTE_KEY, list_minimap_palettes
from vision.shared_follow_vision import SharedFollowVision

logger = logging.getLogger(__name__)

_BLINK_BUTTON_CHOICES: tuple[str, ...] = ("A", "B", "X", "Y")
_BODY_UNIT_PX_1080 = 100.0
_MINIMAP_WALL_TO_BODY = 8.5 / _BODY_UNIT_PX_1080


def format_screen_body_dist(
    px: int | float, *, with_tier: bool = False, with_screen_pct: bool = False
) -> str:
    """將 1080p 像素距離換算為直觀的「身位」（1 身位 ≈ 1 個角色高度 = 100px）。"""
    v = float(px)
    bodies = v / _BODY_UNIT_PX_1080
    if with_tier:
        tag = "貼身" if v <= 80 else ("近距" if v <= 170 else ("中距" if v <= 260 else "遠距"))
        return f"{bodies:.1f} 身位 ({tag})"
    if with_screen_pct:
        pct = int(round(v / 1080.0 * 100.0))
        return f"{bodies:.1f} 身位 ({pct}%屏)"
    return f"{bodies:.1f} 身位"


def format_wall_margin_body(mm_px: int) -> str:
    """將小地圖軟牆安全距換算為直觀文字＋等效身位。"""
    if mm_px <= 0:
        return "貼牆 (0)"
    bodies = mm_px * _MINIMAP_WALL_TO_BODY
    tag = "窄距" if mm_px <= 5 else ("標準" if mm_px <= 11 else "寬鬆")
    return f"{tag} ({bodies:.1f}身位)"


class FollowSlotWidget(QWidget):
    """單一統一自動跟隨控制與參數面板（方向由目前主控 P1/P2 自動決定）。"""

    _PREV_W = 264
    _PREV_H = 192

    def __init__(
        self,
        *,
        profile_manager: ProfileManager,
        get_manager: Callable[[], Optional[GamepadManager]],
        hotkey_manager: HotkeyManager,
        dispatcher: MainThreadDispatcher,
        is_visible_fn: Callable[[], bool],
        controller_gate: Optional[ControllerGate],
        on_status_changed: Optional[Callable[[], None]] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._slot_index = 0
        self._profiles = profile_manager
        self._get_manager = get_manager
        self._hotkey_manager = hotkey_manager
        self._dispatcher = dispatcher
        self._is_visible_fn = is_visible_fn
        self._controller_gate = controller_gate
        self._on_status_changed = on_status_changed
        self.on_state_sample: Optional[Callable[[FollowState], None]] = None

        self._active_player: int = 0
        self._ctrl: Optional[FollowController] = None
        self._shared_vision: Optional[SharedFollowVision] = None
        self._reporter: Optional[FollowReporter] = None
        self._debug_win: Optional[FollowDebugWindow] = None
        self._hk_session: Optional[KeyboardCaptureSession] = None
        self._macro_pause_owners: set[str] = set()
        self._was_running_before_macro: bool = False
        self._preview_counter: int = 0
        self._loading: bool = False
        self._last_state: Optional[FollowState] = None
        self._last_badge_key: tuple[str, str] = ("", "")
        self._last_parent_notify_at: float = 0.0
        self._last_notified_status: str = ""

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(350)
        self._save_timer.timeout.connect(lambda: self._save_settings(persist=True))

        self._palettes = list_minimap_palettes()
        self._minimap_region: dict[str, int] = dict(DEFAULT_MINIMAP_REGION)
        self._hotkey_str: str = "f6"

        self._build_ui()
        self.reload_ui_from_profile()
        self._refresh_direction_ui()

    # ── 公開屬性與生命週期 ────────────────────────────────────────────

    @property
    def active_player(self) -> int:
        return self._active_player

    @property
    def controller_index(self) -> int:
        """目前跟隨副手所控制的虛擬手把索引（主控 P1→控制 1；主控 P2→控制 0）。"""
        return 1 - self._active_player

    @property
    def follow_role(self) -> str:
        return "p2_follows_p1" if self._active_player == 0 else "p1_follows_p2"

    @property
    def direction_short(self) -> str:
        return "P2→P1" if self._active_player == 0 else "P1→P2"

    @property
    def is_follow_running(self) -> bool:
        return self._ctrl is not None and self._ctrl.is_running

    @property
    def is_paused_for_macro(self) -> bool:
        return self._was_running_before_macro

    @property
    def hotkey_spec(self) -> str:
        return self._hotkey_str

    @property
    def hotkey_display(self) -> str:
        return format_hotkey_display(self._hotkey_str)

    def set_hotkey_remark(self, text: str | None) -> None:
        if text:
            self._hk_remark_lbl.setText(f"🎮 {text}")
            self._hk_remark_lbl.setVisible(True)
        else:
            self._hk_remark_lbl.setText("")
            self._hk_remark_lbl.setVisible(False)

    @property
    def last_state(self) -> Optional[FollowState]:
        return self._last_state

    def status_summary_line(self) -> str:
        if not self.is_follow_running:
            return f"○ 待命 · {self.direction_short}（控制器 {self.controller_index + 1}）"
        if self._macro_pause_owners:
            if "__focus__" in self._macro_pause_owners:
                return f"⏸ {self.direction_short} · 非遊戲視窗暫停中（切回即續）"
            return f"⏸ {self.direction_short} · 巨集暫時禮讓中（播完即續）"
        st = self._last_state
        if st is None:
            return f"● {self.direction_short} · 啟動中…"
        txt = STATUS_TEXT.get(st.status, st.status)
        return f"● {self.direction_short} · {txt} · {st.source.upper()} · {st.distance / _BODY_UNIT_PX_1080:.1f} 身位"

    def set_shared_vision(self, shared: Optional[SharedFollowVision]) -> None:
        self._shared_vision = shared
        if self._ctrl is not None:
            self._ctrl.shared_vision = shared

    def on_active_player_changed(self, active_player: int) -> None:
        """主控在 P1(0) / P2(1) 之間切換時，即時無縫切換跟隨方向與目標虛擬手把。"""
        old_ctrl = self.controller_index
        self._active_player = 1 if int(active_player) == 1 else 0
        new_ctrl = self.controller_index
        new_role = self.follow_role
        self._refresh_direction_ui()

        if self._ctrl is not None:
            if self._ctrl.is_running:
                if self._controller_gate is not None:
                    self._controller_gate.release(old_ctrl, "follow", "follow_0")
                    self._controller_gate.claim(new_ctrl, "follow", "follow_0")
                self._ctrl.switch_role(follow_role=new_role, controller=new_ctrl)
            else:
                self._ctrl.follow_role = new_role
                self._ctrl.controller = new_ctrl
        self._notify_parent()

    def pause_for_macro(self, owner_id: str) -> None:
        """
        當巨集輪次或前景保護需要短暫讓路時，直接設定零延遲外部暫停旗標
        （不停止執行緒、不重建視覺擷取，杜絕快速連發巨集造成跟隨意外中止）。
        """
        if self._ctrl is None or not self._ctrl.is_running:
            return
        self._macro_pause_owners.add(owner_id)
        reason = "paused_focus" if "__focus__" in self._macro_pause_owners else "paused_macro"
        self._ctrl.set_external_pause(True, reason=reason)
        if self._controller_gate is not None:
            self._controller_gate.release(self.controller_index, "follow", "follow_0")
        self._set_status_badge(reason)
        self._notify_parent()

    def resume_after_macro(self, owner_id: str) -> None:
        """當所有禮讓來源（巨集／前景保護）皆解除後，即時於下一幀恢復跟隨。"""
        if owner_id not in self._macro_pause_owners:
            return
        self._macro_pause_owners.discard(owner_id)
        if self._ctrl is None or not self._ctrl.is_running:
            return
        if not self._macro_pause_owners:
            if self._controller_gate is not None:
                self._controller_gate.claim(self.controller_index, "follow", "follow_0")
            self._ctrl.set_external_pause(False)
            self._notify_parent()
        else:
            reason = "paused_focus" if "__focus__" in self._macro_pause_owners else "paused_macro"
            self._ctrl.set_external_pause(True, reason=reason)
            self._set_status_badge(reason)
            self._notify_parent()

    def clear_macro_pauses(self) -> None:
        """急停所有巨集時清除全部巨集禮讓旗標（保留前景保護狀態），避免殘留鎖定。"""
        had_focus = "__focus__" in self._macro_pause_owners
        self._macro_pause_owners = {"__focus__"} if had_focus else set()
        if self._ctrl is not None and self._ctrl.is_running:
            if not self._macro_pause_owners:
                if self._controller_gate is not None:
                    self._controller_gate.claim(self.controller_index, "follow", "follow_0")
                self._ctrl.set_external_pause(False)
            else:
                self._ctrl.set_external_pause(True, reason="paused_focus")
                self._set_status_badge("paused_focus")
            self._notify_parent()

    def on_simulation_start(self) -> None:
        mgr = self._get_manager()
        if mgr is None:
            return
        self._macro_pause_owners.clear()
        self._was_running_before_macro = False
        self._ctrl = FollowController(mgr)
        self._apply_to_controller(self._ctrl)
        self._ctrl.shared_vision = self._shared_vision
        self._ctrl.on_update = lambda s: self._dispatcher.post(
            lambda st=s: self._on_follow_update(st)
        )
        self._ctrl.on_finished = lambda: self._dispatcher.post(self._on_follow_finished)
        self._ctrl.on_error = lambda msg: self._dispatcher.post(
            lambda m=msg: self._on_follow_error(m)
        )

        self.reregister_follow_hotkey_if_active()
        self._start_btn.setEnabled(True)
        self._refresh_start_btn()

    def on_simulation_stop(self) -> None:
        self._macro_pause_owners.clear()
        self._was_running_before_macro = False
        self._close_debug_win()
        if self._ctrl is not None:
            if self._ctrl.is_running:
                self._ctrl.stop(join=True)
            self._ctrl = None
        if self._controller_gate is not None:
            self._controller_gate.release(0, "follow", "follow_0")
            self._controller_gate.release(1, "follow", "follow_0")
        self._last_state = None
        self._start_btn.setEnabled(False)
        self._refresh_start_btn()
        self._set_status_badge("stopped")
        self._notify_parent()

    def reregister_follow_hotkey_if_active(self) -> None:
        if self._ctrl is None or not self._hotkey_str:
            return
        try:
            self._hotkey_manager.register(
                self._hotkey_str,
                lambda: self._dispatcher.post(self.toggle_follow),
            )
        except Exception as exc:
            logger.warning("註冊跟隨熱鍵 %s 失敗：%s", self._hotkey_str, exc)

    def flush_pending_save(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._save_settings(persist=True)

    def toggle_follow(self) -> None:
        if self._ctrl is None:
            return
        if self._was_running_before_macro:
            # 使用者在巨集禮讓期間主動按下停止 → 取消自動恢復
            self._was_running_before_macro = False
            self._macro_pause_owners.clear()
            self._refresh_start_btn()
            self._set_status_badge("stopped")
            play_follow_off()
            self._notify_parent()
            return
        if self._ctrl.is_running:
            self._stop_follow(play_sound=True)
        else:
            self._start_follow(play_sound=True)

    # ── UI 建構 ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        body = QWidget()
        scroll.setWidget(body)
        grid = QGridLayout(body)
        grid.setContentsMargins(0, 4, 4, 8)
        grid.setSpacing(12)

        # ── 左欄：控制、連動方向、熱鍵、滑桿、脫困與閃現 ──
        left_col = QVBoxLayout()
        left_col.setSpacing(12)

        # 1. 狀態與自動連動方向／熱鍵卡
        top_card = make_card("true")
        tl = QVBoxLayout(top_card)
        tl.setContentsMargins(14, 12, 14, 12)
        tl.setSpacing(10)

        r1 = QHBoxLayout()
        self._start_btn = QPushButton("▶ 開始跟隨")
        set_button_variant(self._start_btn, "success")
        self._start_btn.setEnabled(False)
        self._start_btn.setMinimumWidth(120)
        self._start_btn.clicked.connect(self.toggle_follow)
        r1.addWidget(self._start_btn)

        self._status_badge = QLabel(" 已停止 ")
        self._status_badge.setStyleSheet(
            "background: #4A2020; color: #FFFFFF; border-radius: 5px; padding: 3px 10px; font-weight: 700;"
        )
        r1.addWidget(self._status_badge)

        self._source_lbl = make_label("訊號：—", "mono")
        r1.addWidget(self._source_lbl)
        r1.addStretch()
        tl.addLayout(r1)

        # 自動連動方向提示列（取代舊版手動方向／控制器下拉）
        dir_card = make_card("elev")
        dl = QHBoxLayout(dir_card)
        dl.setContentsMargins(10, 8, 10, 8)
        dl.setSpacing(8)
        self._dir_from_lbl = make_label("P2", "p2_badge")
        self._dir_to_lbl = make_label("P1", "p1_badge")
        dl.addWidget(self._dir_from_lbl)
        dl.addWidget(make_label("→", "muted"))
        dl.addWidget(self._dir_to_lbl)
        self._dir_text_lbl = make_label("", "muted")
        self._dir_text_lbl.setWordWrap(True)
        dl.addWidget(self._dir_text_lbl, 1)
        tl.addWidget(dir_card)

        # 熱鍵列
        r3 = QHBoxLayout()
        r3.setSpacing(8)
        r3.addWidget(make_label("跟隨熱鍵：", "muted"))
        self._hk_btn = QPushButton("[F6]")
        self._hk_btn.setMinimumWidth(92)
        self._hk_btn.clicked.connect(self._start_hk_capture)
        r3.addWidget(self._hk_btn)

        reset_hk = QPushButton("還原預設")
        set_button_variant(reset_hk, "ghost")
        reset_hk.clicked.connect(self._reset_default_hotkey)
        r3.addWidget(reset_hk)

        self._hk_remark_lbl = make_label("", "gold")
        self._hk_remark_lbl.setVisible(False)
        r3.addWidget(self._hk_remark_lbl)

        r3.addWidget(make_label("手把：", "muted"))
        self._pad_hk_combo = QComboBox()
        self._pad_hk_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._pad_hk_combo.setMinimumContentsLength(8)
        for spec_val, disp in pad_hotkey_dropdown_items():
            self._pad_hk_combo.addItem(disp, spec_val)
        self._pad_hk_combo.currentIndexChanged.connect(self._on_pad_hk_changed)
        r3.addWidget(self._pad_hk_combo, 1)
        tl.addLayout(r3)
        left_col.addWidget(top_card)

        # 2. 移動與尋路滑桿卡
        slider_card = make_card("true")
        sl = QVBoxLayout(slider_card)
        sl.setContentsMargins(14, 12, 14, 12)
        sl.setSpacing(8)
        sl.addWidget(make_label("移動、站位與尋路參數", "h2"))
        sl.addWidget(
            make_label("1080p 基準：1 身位 ≈ 1 個角色高度（100px），半個畫面約 5.4 身位", "muted")
        )

        stance_row = QHBoxLayout()
        stance_row.setSpacing(8)
        stance_row.addWidget(make_label("跟隨站位模式：", "muted"))
        self._stance_combo = QComboBox()
        for k, v in FOLLOW_STANCE_LABELS.items():
            self._stance_combo.addItem(v, k)
        self._stance_combo.currentIndexChanged.connect(self._on_stance_changed)
        stance_row.addWidget(self._stance_combo, 1)
        sl.addLayout(stance_row)

        self._sliders: dict[str, tuple[QSlider, QLabel, Callable[[int], str]]] = {}
        self._add_slider(
            sl, "stop_dist", "停步距離（身位）", 40, 350, 130,
            lambda v: format_screen_body_dist(v, with_tier=True),
        )
        self._sliders["stop_dist"][0].setToolTip("副手距離主控小於此身位即停步（1 身位 ≈ 1 角色高度 = 100px）")
        self._add_slider(
            sl, "stance_off", "後方安全偏移距離", 80, 360, 180,
            lambda v: format_screen_body_dist(v, with_screen_pct=True),
        )
        self._sliders["stance_off"][0].setToolTip("「後方安全站位」模式下，副手與主控拉開的身後偏移距離")
        self._add_slider(sl, "fps", "跟隨刷新率（Hz）", 5, 20, 12, lambda v: f"{v} Hz")
        self._add_slider(sl, "mag", "左搖桿推桿幅度", 30, 100, 100, lambda v: f"{v/100:.2f}")
        self._add_slider(sl, "smooth", "方向平滑時間（秒）", 0, 25, 8, lambda v: f"{v/100:.2f} s")
        self._add_slider(
            sl, "margin", "A* 軟牆避障安全距", 0, 18, 8,
            format_wall_margin_body,
        )
        self._sliders["margin"][0].setToolTip("繞牆尋路時與牆壁保持的最小間距（值越大越不容易卡牆角，但窄門通過較保守）")
        self._add_slider(
            sl, "coast", "雙源失明維持", 0, 15, 8,
            lambda v: f"{v/10:.1f} s" if v > 0 else "關閉",
        )
        self._add_slider(
            sl, "timeout", "失追自動停止逾時", 0, 120, 0,
            lambda v: f"{v} s" if v > 0 else "關閉（永不自停）",
        )
        self._sliders["timeout"][0].setToolTip(
            "建議設為 0（關閉）：短暫失追時僅歸零搖桿待命，重見角色立刻自動恢復；若設 >0 秒則連續失追超過該秒數後會自動停止跟隨"
        )
        left_col.addWidget(slider_card)

        # 3. 實戰保護、閃現與偵錯卡
        opt_card = make_card("true")
        ol = QVBoxLayout(opt_card)
        ol.setContentsMargins(14, 12, 14, 12)
        ol.setSpacing(8)
        ol.addWidget(make_label("實戰脫困、閃現與偵錯", "h2"))

        cb_row = QHBoxLayout()
        self._stuck_cb = QCheckBox("卡牆自動側移脫困")
        self._stuck_cb.setToolTip("偵測到副手持續移動卻未拉近距離時，自動往側邊繞行脫困")
        self._stuck_cb.toggled.connect(lambda _: self._on_ui_changed())
        cb_row.addWidget(self._stuck_cb)

        self._invert_cb = QCheckBox("反轉 Y 軸")
        self._invert_cb.setToolTip("若副手上下移動方向相反時勾選（一般保持關閉）")
        self._invert_cb.toggled.connect(lambda _: self._on_ui_changed())
        cb_row.addWidget(self._invert_cb)

        self._debug_cb = QCheckBox("置頂偵錯窗")
        self._debug_cb.setToolTip("顯示小地圖即時紅／藍定位框與向量，方便調參或排查小地圖配色")
        self._debug_cb.toggled.connect(self._on_debug_toggled)
        cb_row.addWidget(self._debug_cb)

        self._report_cb = QCheckBox("回報模式")
        self._report_cb.setToolTip("於終端輸出詳細偵測數值紀錄（平常關閉以節省效能）")
        self._report_cb.toggled.connect(lambda _: self._on_ui_changed())
        cb_row.addWidget(self._report_cb)
        cb_row.addStretch()
        ol.addLayout(cb_row)

        menu_row = QHBoxLayout()
        self._menu_pause_cb = QCheckBox("開啟全螢幕介面（倉庫／天賦／輿圖／過場）自動暫停跟隨")
        self._menu_pause_cb.setToolTip("偵測不到小地圖時自動放開左搖桿，避免開倉庫或讀取畫面時人物亂走")
        self._menu_pause_cb.toggled.connect(lambda _: self._on_ui_changed())
        menu_row.addWidget(self._menu_pause_cb)
        menu_row.addStretch()
        ol.addLayout(menu_row)

        blink_row = QHBoxLayout()
        self._blink_cb = QCheckBox("路徑感知遠距閃現")
        self._blink_cb.setToolTip("副手與主控距離超過右側門檻且前方暢通時，自動按指定位移技追上")
        self._blink_cb.toggled.connect(lambda _: self._on_ui_changed())
        blink_row.addWidget(self._blink_cb)

        blink_row.addWidget(make_label("按鍵：", "muted"))
        self._blink_btn_combo = QComboBox()
        self._blink_btn_combo.addItems(list(_BLINK_BUTTON_CHOICES))
        self._blink_btn_combo.currentTextChanged.connect(lambda _: self._on_ui_changed())
        blink_row.addWidget(self._blink_btn_combo)

        blink_row.addWidget(make_label("門檻：", "muted"))
        self._blink_dist_sl = QSlider(Qt.Orientation.Horizontal)
        self._blink_dist_sl.setRange(250, 800)
        self._blink_dist_sl.setValue(450)
        self._blink_dist_sl.setToolTip("副手與主控距離超過此身位（約畫面比例）且前方無牆時觸發閃現追趕")
        self._blink_dist_lbl = make_label(format_screen_body_dist(450, with_screen_pct=True), "mono")
        self._blink_dist_lbl.setMinimumWidth(116)
        self._blink_dist_sl.valueChanged.connect(self._on_blink_slider)
        blink_row.addWidget(self._blink_dist_sl, 1)
        blink_row.addWidget(self._blink_dist_lbl)

        blink_row.addWidget(make_label("冷卻：", "muted"))
        self._blink_cd_sl = QSlider(Qt.Orientation.Horizontal)
        self._blink_cd_sl.setRange(5, 80)
        self._blink_cd_sl.setValue(20)
        self._blink_cd_lbl = make_label("2.0s", "mono")
        self._blink_cd_sl.valueChanged.connect(self._on_blink_slider)
        blink_row.addWidget(self._blink_cd_sl, 1)
        blink_row.addWidget(self._blink_cd_lbl)
        ol.addLayout(blink_row)

        left_col.addWidget(opt_card)
        left_col.addStretch()
        grid.addLayout(left_col, 0, 0)

        # ── 右欄：即時視覺預覽 + 小地圖配色 + 一鍵校準 ──
        vis_card = make_card("true")
        vl = QVBoxLayout(vis_card)
        vl.setContentsMargins(14, 12, 14, 12)
        vl.setSpacing(10)

        vh = QHBoxLayout()
        vh.addWidget(make_label("即時視覺監控", "h2"))
        vh.addStretch()
        self._stats_lbl = make_label("FPS: — | 距離: —", "mono")
        vh.addWidget(self._stats_lbl)
        vl.addLayout(vh)

        self._preview_lbl = QLabel("啟動跟隨後顯示即時小地圖疊圖與路徑")
        self._preview_lbl.setFixedSize(self._PREV_W, self._PREV_H)
        self._preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_lbl.setStyleSheet(
            "background: #090B0E; border: 1px solid #252B37; border-radius: 8px; color: #64748B;"
        )
        vl.addWidget(self._preview_lbl, alignment=Qt.AlignmentFlag.AlignCenter)

        pal_row = QHBoxLayout()
        pal_row.addWidget(make_label("小地圖配色：", "muted"))
        self._palette_combo = QComboBox()
        self._palette_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._palette_combo.setMinimumContentsLength(10)
        self._palette_combo.addItems([p.label for p in self._palettes.values()])
        self._palette_combo.currentIndexChanged.connect(lambda _: self._on_ui_changed())
        pal_row.addWidget(self._palette_combo, 1)
        vl.addLayout(pal_row)

        self._region_lbl = make_label("", "mono")
        vl.addWidget(self._region_lbl)

        btn_grid = QGridLayout()
        btn_grid.setSpacing(8)
        cal_btn = QPushButton("🎯 一鍵校準（全解析度）")
        set_button_variant(cal_btn, "gold")
        cal_btn.clicked.connect(self._open_calibration)
        btn_grid.addWidget(cal_btn, 0, 0, 1, 2)

        pick_btn = QPushButton("框選小地圖區域…")
        pick_btn.clicked.connect(self._pick_minimap_region)
        btn_grid.addWidget(pick_btn, 1, 0)

        reset_r = QPushButton("重設自動右緣預設")
        set_button_variant(reset_r, "ghost")
        reset_r.clicked.connect(self._reset_default_region)
        btn_grid.addWidget(reset_r, 1, 1)
        vl.addLayout(btn_grid)
        vl.addStretch()

        grid.addWidget(vis_card, 0, 1)
        grid.setColumnStretch(0, 6)
        grid.setColumnStretch(1, 5)

    def _refresh_direction_ui(self) -> None:
        if self._active_player == 0:
            self._dir_from_lbl.setText("P2")
            self._dir_from_lbl.setProperty("role", "p2_badge")
            self._dir_to_lbl.setText("P1")
            self._dir_to_lbl.setProperty("role", "p1_badge")
            self._dir_text_lbl.setText(
                "目前主控：P1 → 自動由控制器 2 執行 P2 跟隨 P1（切換主控熱鍵可即時互換）"
            )
        else:
            self._dir_from_lbl.setText("P1")
            self._dir_from_lbl.setProperty("role", "p1_badge")
            self._dir_to_lbl.setText("P2")
            self._dir_to_lbl.setProperty("role", "p2_badge")
            self._dir_text_lbl.setText(
                "目前主控：P2 → 自動由控制器 1 執行 P1 跟隨 P2（切換主控熱鍵可即時互換）"
            )
        repolish(self._dir_from_lbl)
        repolish(self._dir_to_lbl)

    def _add_slider(
        self,
        parent_layout: QVBoxLayout,
        key: str,
        label: str,
        lo: int,
        hi: int,
        val: int,
        fmt: Callable[[int], str],
    ) -> None:
        row = QHBoxLayout()
        lbl = make_label(label, "muted")
        lbl.setFixedWidth(138)
        row.addWidget(lbl)
        sl = QSlider(Qt.Orientation.Horizontal)
        sl.setRange(lo, hi)
        sl.setValue(val)
        val_lbl = make_label(fmt(val), "mono")
        val_lbl.setFixedWidth(124)
        val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        sl.valueChanged.connect(lambda v, k=key: self._on_slider_val(k, v))
        row.addWidget(sl, 1)
        row.addWidget(val_lbl)
        parent_layout.addLayout(row)
        self._sliders[key] = (sl, val_lbl, fmt)

    def _on_slider_val(self, key: str, value: int) -> None:
        _, lbl, fmt = self._sliders[key]
        lbl.setText(fmt(value))
        if not self._loading:
            self._schedule_save()

    def _on_blink_slider(self) -> None:
        self._blink_dist_lbl.setText(
            format_screen_body_dist(self._blink_dist_sl.value(), with_screen_pct=True)
        )
        self._blink_cd_lbl.setText(f"{self._blink_cd_sl.value() / 10:.1f}s")
        if not self._loading:
            self._schedule_save()

    # ── 設定讀寫 ──────────────────────────────────────────────────────

    def _selected_palette_key(self) -> str:
        label = self._palette_combo.currentText()
        for key, pal in self._palettes.items():
            if pal.label == label:
                return key
        return DEFAULT_PALETTE_KEY

    def reload_ui_from_profile(self) -> None:
        self._loading = True
        try:
            cfg = self._profiles.get_follow_settings(0)
            self._hotkey_str = str(cfg.get("follow_hotkey", "f6"))
            self._refresh_hk_ui()

            self._minimap_region = dict(cfg.get("minimap_region") or DEFAULT_MINIMAP_REGION)
            self._refresh_region_lbl()

            self._palettes = list_minimap_palettes()
            self._palette_combo.clear()
            self._palette_combo.addItems([p.label for p in self._palettes.values()])
            pk = str(cfg.get("minimap_palette") or DEFAULT_PALETTE_KEY)
            if pk in self._palettes:
                self._palette_combo.setCurrentText(self._palettes[pk].label)

            stance = str(cfg.get("follow_stance", "tight"))
            for i in range(self._stance_combo.count()):
                if self._stance_combo.itemData(i) == stance:
                    self._stance_combo.setCurrentIndex(i)
                    break
            self._sliders["stop_dist"][0].setValue(int(round(float(cfg.get("stop_distance_px", 130.0)))))
            self._sliders["stance_off"][0].setValue(int(round(float(cfg.get("stance_offset_px", 180.0)))))
            self._sliders["stance_off"][0].setEnabled(stance == "safe_behind")
            self._sliders["fps"][0].setValue(int(round(float(cfg.get("follow_update_fps", 12.0)))))
            self._sliders["mag"][0].setValue(int(round(float(cfg.get("stick_magnitude", 1.0)) * 100)))
            self._sliders["smooth"][0].setValue(int(round(float(cfg.get("stick_smoothing_sec", 0.08)) * 100)))
            self._sliders["margin"][0].setValue(int(cfg.get("wall_margin_px", 8)))
            self._sliders["coast"][0].setValue(int(round(float(cfg.get("coast_stick_sec", 0.8)) * 10)))
            self._sliders["timeout"][0].setValue(int(cfg.get("lost_timeout_sec", 0)))

            self._stuck_cb.setChecked(bool(cfg.get("stuck_recovery_enabled", True)))
            self._invert_cb.setChecked(bool(cfg.get("invert_y", False)))
            self._debug_cb.setChecked(bool(cfg.get("debug_mode", False)))
            self._report_cb.setChecked(bool(cfg.get("follow_report_enabled", False)))
            self._menu_pause_cb.setChecked(bool(cfg.get("auto_pause_on_menu", False)))
            self._blink_cb.setChecked(bool(cfg.get("blink_enabled", False)))
            self._blink_btn_combo.setCurrentText(str(cfg.get("blink_button", "B")))
            self._blink_dist_sl.setValue(int(round(float(cfg.get("blink_min_distance_px", 450.0)))))
            self._blink_cd_sl.setValue(int(round(float(cfg.get("blink_cooldown_sec", 2.0)) * 10)))
            self._on_blink_slider()
        finally:
            self._loading = False

    def _collect_settings(self) -> dict:
        cfg = dict(self._profiles.get_follow_settings(0))
        cfg.update(
            {
                "follow_role": self.follow_role,
                "controller": self.controller_index,
                "follow_hotkey": self._hotkey_str,
                "minimap_region": dict(self._minimap_region),
                "minimap_palette": self._selected_palette_key(),
                "stop_distance_px": float(self._sliders["stop_dist"][0].value()),
                "follow_stance": str(self._stance_combo.currentData() or "tight"),
                "stance_offset_px": float(self._sliders["stance_off"][0].value()),
                "follow_update_fps": float(self._sliders["fps"][0].value()),
                "stick_magnitude": round(self._sliders["mag"][0].value() / 100.0, 2),
                "stick_smoothing_sec": round(self._sliders["smooth"][0].value() / 100.0, 3),
                "wall_margin_px": int(self._sliders["margin"][0].value()),
                "coast_stick_sec": round(self._sliders["coast"][0].value() / 10.0, 2),
                "lost_timeout_sec": int(self._sliders["timeout"][0].value()),
                "stuck_recovery_enabled": self._stuck_cb.isChecked(),
                "invert_y": self._invert_cb.isChecked(),
                "debug_mode": self._debug_cb.isChecked(),
                "follow_report_enabled": self._report_cb.isChecked(),
                "auto_pause_on_menu": self._menu_pause_cb.isChecked(),
                "blink_enabled": self._blink_cb.isChecked(),
                "blink_button": self._blink_btn_combo.currentText(),
                "blink_min_distance_px": float(self._blink_dist_sl.value()),
                "blink_cooldown_sec": round(self._blink_cd_sl.value() / 10.0, 2),
            }
        )
        return cfg

    def _on_ui_changed(self) -> None:
        if not self._loading:
            self._save_settings(persist=True)

    def _on_stance_changed(self, _idx: int) -> None:
        is_safe = self._stance_combo.currentData() == "safe_behind"
        self._sliders["stance_off"][0].setEnabled(is_safe)
        if not self._loading:
            self._save_settings(persist=True)

    def _schedule_save(self) -> None:
        self._save_settings(persist=False)
        self._save_timer.start()

    def _save_settings(self, *, persist: bool = True) -> None:
        cfg = self._collect_settings()
        self._profiles.set_follow_settings(cfg, 0, persist=persist)
        if self._ctrl is not None:
            self._apply_to_controller(self._ctrl)
        if self._shared_vision is not None:
            self._shared_vision.set_minimap_region(self._minimap_region)
            self._shared_vision.set_minimap_palette(self._selected_palette_key())
            self._shared_vision.set_target_fps(float(cfg["follow_update_fps"]))
        self._notify_parent()

    def _apply_to_controller(self, ctrl: FollowController) -> None:
        cfg = self._collect_settings()
        ctrl.follow_role = self.follow_role
        ctrl.controller = self.controller_index
        ctrl.minimap_region = dict(cfg["minimap_region"])
        ctrl.minimap_palette = str(cfg.get("minimap_palette") or DEFAULT_PALETTE_KEY)
        ctrl.stop_distance_px = float(cfg["stop_distance_px"])
        ctrl.follow_stance = str(cfg.get("follow_stance", "tight"))
        ctrl.stance_offset_px = float(cfg.get("stance_offset_px", 180.0))
        ctrl.resume_hysteresis_px = float(cfg.get("resume_hysteresis_px", 65.0))
        ctrl.update_fps = float(cfg["follow_update_fps"])
        ctrl.stick_magnitude = float(cfg["stick_magnitude"])
        ctrl.stick_smoothing_sec = float(cfg["stick_smoothing_sec"])
        ctrl.wall_margin_px = int(cfg["wall_margin_px"])
        ctrl.lookahead_px = int(cfg.get("lookahead_px", 18))
        ctrl.lost_timeout_sec = float(cfg["lost_timeout_sec"])
        ctrl.coast_stick_sec = float(cfg["coast_stick_sec"])
        ctrl.auto_pause_on_menu = bool(cfg.get("auto_pause_on_menu", False))
        ctrl.invert_y = bool(cfg["invert_y"])
        ctrl.stuck_recovery_enabled = bool(cfg["stuck_recovery_enabled"])
        ctrl.blink_enabled = bool(cfg["blink_enabled"])
        ctrl.blink_button = str(cfg["blink_button"])
        ctrl.blink_min_distance_px = float(cfg["blink_min_distance_px"])
        ctrl.blink_cooldown_sec = float(cfg["blink_cooldown_sec"])

    # ── 熱鍵處理 ──────────────────────────────────────────────────────

    def _refresh_hk_ui(self) -> None:
        self._hk_btn.setText(f"[{format_hotkey_display(self._hotkey_str)}]")
        set_button_variant(self._hk_btn, "")
        self._pad_hk_combo.blockSignals(True)
        try:
            norm = normalize_hotkey_spec(self._hotkey_str)
            matched = 0
            if is_pad_hotkey(norm):
                for i in range(self._pad_hk_combo.count()):
                    if self._pad_hk_combo.itemData(i) == norm:
                        matched = i
                        break
            self._pad_hk_combo.setCurrentIndex(matched)
        finally:
            self._pad_hk_combo.blockSignals(False)

    def _start_hk_capture(self) -> None:
        if self._hk_session is not None and self._hk_session.active:
            return
        set_button_variant(self._hk_btn, "capture")
        self._hk_btn.setText("請按任意鍵…")
        self._hk_session = KeyboardCaptureSession(
            on_key=self._finalize_hotkey,
            schedule=self._dispatcher.post,
        )
        self._hk_session.start()

    def _reset_default_hotkey(self) -> None:
        self._finalize_hotkey(ProfileManager._FOLLOW_DEFAULTS["follow_hotkey"])

    def _on_pad_hk_changed(self, _idx: int) -> None:
        if self._loading:
            return
        spec = self._pad_hk_combo.currentData()
        if not spec:
            if is_pad_hotkey(self._hotkey_str):
                self._reset_default_hotkey()
            return
        self._finalize_hotkey(str(spec))

    def _finalize_hotkey(self, spec: str) -> None:
        norm = normalize_hotkey_spec(spec.strip())
        if not norm:
            self._refresh_hk_ui()
            return

        old = self._hotkey_str
        if old:
            self._hotkey_manager.unregister(old)
        self._hotkey_str = norm
        self._save_settings(persist=True)
        self.reregister_follow_hotkey_if_active()
        self._refresh_hk_ui()

        my_label = "follow_0"
        cross = [
            (a, b, sp)
            for a, b, sp in find_hotkey_conflicts(self._profiles)
            if my_label in (a, b)
        ]
        if cross:
            others = ", ".join(b if a == my_label else a for a, b, _ in cross)
            QMessageBox.warning(
                self,
                "熱鍵衝突提醒",
                f"熱鍵 [{format_hotkey_display(norm)}] 與以下功能重複：{others}",
            )

    # ── 校準、框選與啟停 ──────────────────────────────────────────────

    def _refresh_region_lbl(self) -> None:
        r = self._minimap_region
        self._region_lbl.setText(
            f"小地圖：left={r['left']} top={r['top']} ({r['width']}×{r['height']})"
        )

    def _open_calibration(self) -> None:
        def _on_saved() -> None:
            if self._shared_vision is not None:
                self._shared_vision.reload_templates()

        app_cfg = self._profiles.get_app_settings()
        dlg = FollowCalibrationDialog(
            self,
            minimap_region=self._minimap_region,
            minimap_palette=self._selected_palette_key(),
            capture_target=str(app_cfg.get("capture_monitor", "auto") or "auto"),
            game_window_keyword=str(
                app_cfg.get("game_window_keyword", "Path of Exile") or "Path of Exile"
            ),
            on_saved=_on_saved,
        )
        dlg.exec()

    def _pick_minimap_region(self) -> None:
        try:
            bgr, m_left, m_top, _, _ = grab_virtual_desktop_bgr()
        except Exception as exc:
            QMessageBox.critical(self, "擷取失敗", str(exc))
            return
        dlg = CaptureRegionPickerDialog(self, bgr, m_left, m_top)
        if dlg.exec() and dlg.selected_region is not None:
            app_cfg = self._profiles.get_app_settings()
            scr_rect = resolve_capture_rect(
                str(app_cfg.get("capture_monitor", "auto") or "auto"),
                game_keyword=str(
                    app_cfg.get("game_window_keyword", "Path of Exile") or "Path of Exile"
                ),
            )
            self._minimap_region = desktop_region_to_normalized_1080(
                dlg.selected_region, scr_rect
            )
            self._refresh_region_lbl()
            self._save_settings(persist=True)

    def _reset_default_region(self) -> None:
        self._minimap_region = dict(DEFAULT_MINIMAP_REGION)
        self._refresh_region_lbl()
        self._save_settings(persist=True)

    def _on_debug_toggled(self, checked: bool) -> None:
        if not self._loading:
            self._save_settings(persist=True)
        if checked and self.is_follow_running:
            self._open_debug_win()
        elif not checked:
            self._close_debug_win()

    def _open_debug_win(self) -> None:
        if self._debug_win is None:
            self._debug_win = FollowDebugWindow(
                0,
                on_stop_requested=lambda: self._stop_follow(play_sound=True),
            )
        self._debug_win.show()
        self._debug_win.raise_()

    def _close_debug_win(self) -> None:
        if self._debug_win is not None:
            self._debug_win.hide()

    def _start_follow(self, *, play_sound: bool = True) -> None:
        if self._ctrl is None:
            return
        self._save_settings(persist=True)
        self._apply_to_controller(self._ctrl)
        self._ctrl.shared_vision = self._shared_vision

        if self._controller_gate is not None:
            self._controller_gate.claim(
                self.controller_index,
                "follow",
                "follow_0",
            )

        if self._report_cb.isChecked():
            cfg = self._collect_settings()
            self._reporter = FollowReporter(
                slot_index=0,
                output_dir=str(cfg.get("follow_report_output_dir", "reports")),
                interval_sec=float(cfg.get("follow_report_interval_sec", 5.0)),
                events_enabled=bool(cfg.get("follow_report_events_enabled", True)),
            )
            self._reporter.start_session(cfg)
            self._ctrl.reporter = self._reporter
        else:
            self._reporter = None
            self._ctrl.reporter = None

        self._macro_pause_owners.clear()
        self._was_running_before_macro = False
        self._ctrl.set_external_pause(False)
        self._preview_counter = 0
        self._ctrl.include_preview_frame = True
        self._ctrl.start(controller=self.controller_index)
        if self._debug_cb.isChecked():
            self._open_debug_win()
        self._refresh_start_btn()
        if play_sound:
            play_follow_on()
        self._notify_parent()

    def _stop_follow(self, *, play_sound: bool = True) -> None:
        self._was_running_before_macro = False
        self._macro_pause_owners.clear()
        if self._ctrl is not None and self._ctrl.is_running:
            self._ctrl.stop()
        if self._controller_gate is not None:
            self._controller_gate.release(0, "follow", "follow_0")
            self._controller_gate.release(1, "follow", "follow_0")
        self._close_debug_win()
        self._refresh_start_btn()
        self._set_status_badge("stopped")
        if play_sound:
            play_follow_off()
        self._notify_parent()

    def _refresh_start_btn(self) -> None:
        if self._ctrl is None:
            self._start_btn.setText("▶ 開始跟隨")
            self._start_btn.setEnabled(False)
            set_button_variant(self._start_btn, "success")
            return
        self._start_btn.setEnabled(True)
        if self._ctrl.is_running or self._was_running_before_macro:
            self._start_btn.setText("⏹ 停止跟隨")
            set_button_variant(self._start_btn, "danger")
        else:
            self._start_btn.setText("▶ 開始跟隨")
            set_button_variant(self._start_btn, "success")

    def _set_status_badge(self, status: str, extra: str = "") -> None:
        key = (status, extra)
        if key == self._last_badge_key:
            return
        self._last_badge_key = key
        txt = STATUS_TEXT.get(status, status) + extra
        bg = STATUS_COLOR.get(status, STATUS_COLOR["stopped"])[0]
        self._status_badge.setText(f" {txt} ")
        self._status_badge.setStyleSheet(
            f"background: {bg}; color: #FFFFFF; border-radius: 5px; padding: 3px 10px; font-weight: 700;"
        )

    def _on_follow_update(self, state: FollowState) -> None:
        self._last_state = state
        if self.on_state_sample is not None:
            self.on_state_sample(state)
        dbg_open = self._debug_win is not None and self._debug_win.isVisible()
        tab_vis = self._is_visible_fn()
        if self._ctrl is not None:
            self._ctrl.include_preview_frame = bool(tab_vis or dbg_open)

        if tab_vis:
            self._set_status_badge(state.status)
            self._source_lbl.setText(f"訊號：{state.source.upper()}")
            self._stats_lbl.setText(
                f"FPS: {state.fps:.1f} | {state.distance / _BODY_UNIT_PX_1080:.1f} 身位 | {state.analyze_ms:.1f}ms"
            )

        self._preview_counter += 1
        if state.frame_bgr is not None and follow_preview_needs_decoded_bgr(
            dbg_open, tab_vis, self._preview_counter, PREVIEW_FRAME_STRIDE
        ):
            if tab_vis:
                self._preview_lbl.setPixmap(
                    bgr_to_qpixmap(state.frame_bgr, self._PREV_W, self._PREV_H)
                )
            if dbg_open and self._debug_win is not None:
                self._debug_win.update_state(state)

        # 狀態切換即時通知；穩定跟隨中節流至 4 Hz 減少主執行緒重繪開銷
        now_m = time.monotonic()
        if state.status != self._last_notified_status or (now_m - self._last_parent_notify_at) >= 0.25:
            self._last_notified_status = state.status
            self._last_parent_notify_at = now_m
            self._notify_parent()

    def _on_follow_finished(self) -> None:
        self._macro_pause_owners.clear()
        self._was_running_before_macro = False
        self._refresh_start_btn()
        if self._last_state is not None and self._last_state.status == "lost_timeout":
            self._set_status_badge("lost_timeout")
        else:
            self._set_status_badge("stopped")
        self._notify_parent()

    def _on_follow_error(self, message: str) -> None:
        logger.error("跟隨引擎錯誤：%s", message)
        self._set_status_badge("error")
        self._notify_parent()

    def _notify_parent(self) -> None:
        if self._on_status_changed is not None:
            self._on_status_changed()


class FollowPage(QWidget):
    """單一統一自動跟隨 v2 主頁（隨目前主控 P1/P2 自動切換方向）。"""

    def __init__(
        self,
        *,
        profile_manager: ProfileManager,
        get_manager: Callable[[], Optional[GamepadManager]],
        hotkey_manager: HotkeyManager,
        dispatcher: MainThreadDispatcher,
        controller_gate: Optional[ControllerGate],
        on_status_changed: Optional[Callable[[], None]] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 14)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(make_label("自動跟隨 v2（統一智能跟隨）", "h1"))
        tcol.addWidget(
            make_label(
                "按切換主控熱鍵（如 F9）自動互換實體手把與跟隨方向 · 原版 1080p 零改檔",
                "muted",
            )
        )
        hdr.addLayout(tcol)
        hdr.addStretch()

        self._hdr_badge = make_label("主控 P1 · 跟隨 P2→P1", "p1_badge")
        hdr.addWidget(self._hdr_badge)
        root.addLayout(hdr)

        self._slot = FollowSlotWidget(
            profile_manager=profile_manager,
            get_manager=get_manager,
            hotkey_manager=hotkey_manager,
            dispatcher=dispatcher,
            is_visible_fn=self.isVisible,
            controller_gate=controller_gate,
            on_status_changed=on_status_changed,
        )
        self.slots: list[FollowSlotWidget] = [self._slot]
        root.addWidget(self._slot, 1)

    @property
    def slot(self) -> FollowSlotWidget:
        return self._slot

    def on_active_player_changed(self, active_player: int) -> None:
        if active_player == 1:
            self._hdr_badge.setText("主控 P2 · 跟隨 P1→P2")
            self._hdr_badge.setProperty("role", "p2_badge")
        else:
            self._hdr_badge.setText("主控 P1 · 跟隨 P2→P1")
            self._hdr_badge.setProperty("role", "p1_badge")
        repolish(self._hdr_badge)
        self._slot.on_active_player_changed(active_player)

    def pause_for_macro(self, owner_id: str) -> None:
        self._slot.pause_for_macro(owner_id)

    def resume_after_macro(self, owner_id: str) -> None:
        self._slot.resume_after_macro(owner_id)

    def clear_macro_pauses(self) -> None:
        self._slot.clear_macro_pauses()

    def toggle_follow(self) -> None:
        self._slot.toggle_follow()
