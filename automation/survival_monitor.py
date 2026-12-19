"""
automation/survival_monitor.py
副手智慧保命監控引擎（血量／護盾／魔力自動喝水與閃避）。

特性：
  - 預設自動監控「目前副手」（隨 F9 切換主控無縫切換監控 P2 或 P1），也可指定 P1 / P2 / 雙人同時。
  - 若 SharedFollowVision 正在執行，零額外截圖直接複用最新幀；
    未執行自動跟隨時，僅以 mss 擷取左下／右下極小 260×260 區域（單幀 < 0.5ms）。
  - 雙重防誤觸：HUD 中央金線存在驗證 + 連續低血確認幀（預設 2 幀），絕不在過場黑屏亂喝水。
  - 支援 CI（1 血純護盾流）與一般血盾流，並提供選配自動補魔。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

import cv2
import mss

from core.constants import BUTTON_NAME_TO_CONST, TRIGGER_BUTTON_NAMES
from core.display_utils import compute_globe_capture_regions, resolve_capture_rect
from core.gamepad_manager import GamepadManager
from core.screen_capture import mss_raw_to_bgr
from vision.shared_follow_vision import SharedFollowVision
from vision.vital_globe_detector import (
    P1_GLOBE_REGION,
    P2_GLOBE_REGION,
    PlayerVitals,
    analyze_globe_in_frame,
)

logger = logging.getLogger(__name__)

SURVIVAL_TARGET_LABELS: dict[str, str] = {
    "companion": "目前副手（隨 F9 自動切換）",
    "p1": "固定 P1（控制器 1）",
    "p2": "固定 P2（控制器 2）",
    "both": "P1 + P2 同時監控",
}

SURVIVAL_MODE_LABELS: dict[str, str] = {
    "life": "僅監控生命（紅血球）",
    "es": "僅監控護盾（適用 CI / 純盾流）",
    "life_or_es": "生命或護盾任一過低",
}


@dataclass(frozen=True)
class SurvivalSnapshot:
    """傳遞給 UI 與迷你 HUD 的即時生命／護盾／魔力快照。"""

    p1: PlayerVitals
    p2: PlayerVitals
    monitored_players: tuple[int, ...]
    life_triggers: int
    mana_triggers: int
    last_event: str
    alert_active: bool


class SurvivalMonitor:
    """背景監控 P1 / P2 球體狀態並在血量、護盾或魔力過低時自動觸發藥水／保命鍵。"""

    def __init__(
        self,
        manager: GamepadManager,
        *,
        get_active_player: Callable[[], int] | None = None,
    ) -> None:
        self._manager = manager
        self._get_active_player = get_active_player or (lambda: 0)
        self.shared_vision: Optional[SharedFollowVision] = None

        # 可即時熱更新參數
        self.target_mode: str = "companion"          # companion | p1 | p2 | both
        self.monitor_mode: str = "life"              # life | es | life_or_es
        self.life_threshold_pct: float = 55.0        # 低於此百分比觸發喝水
        self.es_threshold_pct: float = 45.0          # 低於此百分比觸發護盾保命
        self.flask_button: str = "D-PAD LEFT"        # POE2 預設生命藥水鍵
        self.flask_cooldown_sec: float = 3.5         # 喝水冷卻秒數
        self.confirm_frames: int = 2                 # 連續確認幀數（防閃黑誤觸）

        self.mana_enabled: bool = False
        self.mana_threshold_pct: float = 30.0
        self.mana_button: str = "D-PAD RIGHT"        # POE2 預設魔力藥水鍵
        self.mana_cooldown_sec: float = 4.0

        self.update_fps: float = 6.0
        self.press_duration_sec: float = 0.07
        self.capture_target: str = "auto"
        self.game_window_keyword: str = "Path of Exile"
        self._cached_screen_rect: Optional[dict[str, int]] = None
        self._last_rect_resolve_at: float = 0.0

        self.on_update: Optional[Callable[[SurvivalSnapshot], None]] = None

        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._external_paused: bool = False

        # 每位玩家的連續低血計數與冷卻時間戳
        self._low_life_streak: dict[int, int] = {0: 0, 1: 0}
        self._low_mana_streak: dict[int, int] = {0: 0, 1: 0}
        self._last_life_fire: dict[int, float] = {0: 0.0, 1: 0.0}
        self._last_mana_fire: dict[int, float] = {0: 0.0, 1: 0.0}
        self._life_triggers: int = 0
        self._mana_triggers: int = 0
        self._last_event: str = "尚無觸發紀錄"

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def set_external_pause(self, paused: bool) -> None:
        """供前景視窗保護在 Alt+Tab 切離遊戲時暫停監控，切回後無縫恢復。"""
        self._external_paused = bool(paused)
        if self._external_paused:
            self._low_life_streak = {0: 0, 1: 0}
            self._low_mana_streak = {0: 0, 1: 0}

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_evt.clear()
        self._low_life_streak = {0: 0, 1: 0}
        self._low_mana_streak = {0: 0, 1: 0}
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="SurvivalMonitor"
        )
        self._thread.start()
        logger.info("[SurvivalMonitor] 智慧保命監控已啟動。")

    def stop(self, *, join: bool = True) -> None:
        self._stop_evt.set()
        t = self._thread
        if join and t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        self._thread = None
        logger.info("[SurvivalMonitor] 智慧保命監控已停止。")

    def resolve_monitored_players(self) -> tuple[int, ...]:
        mode = self.target_mode
        if mode == "p1":
            return (0,)
        if mode == "p2":
            return (1,)
        if mode == "both":
            return (0, 1)
        # companion：隨 F9 主控動態決定副手
        active = 1 if int(self._get_active_player()) == 1 else 0
        return (1 - active,)

    def evaluate_vitals(
        self,
        p1: PlayerVitals,
        p2: PlayerVitals,
        *,
        now: float | None = None,
    ) -> SurvivalSnapshot:
        """
        評估雙人球體狀態並在達標時觸發藥水（純函式邏輯，供主迴圈與單元測試直接呼叫）。
        """
        ts = time.monotonic() if now is None else float(now)
        monitored = self.resolve_monitored_players()
        vitals_map = {0: p1, 1: p2}
        alert_active = False

        for pi in (0, 1):
            if pi not in monitored:
                self._low_life_streak[pi] = 0
                self._low_mana_streak[pi] = 0
                continue

            v = vitals_map[pi]
            if not v.hud_visible:
                self._low_life_streak[pi] = 0
                self._low_mana_streak[pi] = 0
                continue

            # 1. 血量 / 護盾條件判斷
            need_survival = False
            reason = ""
            if self.monitor_mode == "life":
                if not v.is_ci_globe and v.life_pct < self.life_threshold_pct:
                    need_survival = True
                    reason = f"生命 {v.life_pct:.0f}%"
            elif self.monitor_mode == "es":
                if v.es_pct < self.es_threshold_pct:
                    need_survival = True
                    reason = f"護盾 {v.es_pct:.0f}%"
            else:  # life_or_es
                if not v.is_ci_globe and v.life_pct < self.life_threshold_pct:
                    need_survival = True
                    reason = f"生命 {v.life_pct:.0f}%"
                elif v.has_es and v.es_pct < self.es_threshold_pct:
                    need_survival = True
                    reason = f"護盾 {v.es_pct:.0f}%"

            if need_survival:
                alert_active = True
                self._low_life_streak[pi] += 1
                if (
                    self._low_life_streak[pi] >= max(1, int(self.confirm_frames))
                    and (ts - self._last_life_fire[pi]) >= max(0.3, float(self.flask_cooldown_sec))
                ):
                    self._last_life_fire[pi] = ts
                    self._low_life_streak[pi] = 0
                    self._life_triggers += 1
                    self._press_virtual_button(pi, self.flask_button)
                    self._last_event = f"P{pi + 1} {reason} → {self.flask_button}"
                    logger.info("[SurvivalMonitor] 觸發保命：%s", self._last_event)
            else:
                self._low_life_streak[pi] = 0

            # 2. 選配：魔力藥水判斷
            if self.mana_enabled and v.mana_pct < self.mana_threshold_pct:
                self._low_mana_streak[pi] += 1
                if (
                    self._low_mana_streak[pi] >= max(1, int(self.confirm_frames))
                    and (ts - self._last_mana_fire[pi]) >= max(0.3, float(self.mana_cooldown_sec))
                ):
                    self._last_mana_fire[pi] = ts
                    self._low_mana_streak[pi] = 0
                    self._mana_triggers += 1
                    self._press_virtual_button(pi, self.mana_button)
                    self._last_event = f"P{pi + 1} 魔力 {v.mana_pct:.0f}% → {self.mana_button}"
                    logger.info("[SurvivalMonitor] 觸發補魔：%s", self._last_event)
            else:
                self._low_mana_streak[pi] = 0

        return SurvivalSnapshot(
            p1=p1,
            p2=p2,
            monitored_players=monitored,
            life_triggers=self._life_triggers,
            mana_triggers=self._mana_triggers,
            last_event=self._last_event,
            alert_active=alert_active,
        )

    def _press_virtual_button(self, controller_index: int, btn_name: str) -> None:
        if btn_name in TRIGGER_BUTTON_NAMES:
            side = TRIGGER_BUTTON_NAMES[btn_name]
            try:
                self._manager.set_trigger(controller_index, side, 255)
                if self.press_duration_sec > 0:
                    self._stop_evt.wait(self.press_duration_sec)
            finally:
                try:
                    self._manager.set_trigger(controller_index, side, 0)
                except Exception:
                    pass
            return

        btn_const = BUTTON_NAME_TO_CONST.get(btn_name)
        if btn_const is None:
            return
        try:
            self._manager.press_button(controller_index, btn_const)
            if self.press_duration_sec > 0:
                self._stop_evt.wait(self.press_duration_sec)
        finally:
            try:
                self._manager.release_button(controller_index, btn_const)
            except Exception:
                pass

    def _grab_both_vitals(self, sct: mss.mss) -> tuple[PlayerVitals, PlayerVitals]:
        # 僅在 SharedFollowVision 實際運行中且影格新鮮（< 1.0s）時複用，避免跟隨停止後讀到凍住的過期舊幀
        sv = self.shared_vision
        if sv is not None and sv.is_active and (time.monotonic() - sv.latest_timestamp) < 1.0:
            try:
                frame, _ = sv.get_latest(timeout=0.05)
                if frame is not None and frame.shape[0] >= 600 and frame.shape[1] >= 800:
                    return (
                        analyze_globe_in_frame(frame, player_index=0),
                        analyze_globe_in_frame(frame, player_index=1),
                    )
            except Exception:
                pass

        # 跟隨未啟動時，依目前螢幕／POE2 視窗解析度動態擷取左下與右下兩塊球體區域
        now_mono = time.monotonic()
        if (
            self._cached_screen_rect is None
            or (now_mono - self._last_rect_resolve_at) >= 2.0
        ):
            self._cached_screen_rect = resolve_capture_rect(
                self.capture_target, game_keyword=self.game_window_keyword
            )
            self._last_rect_resolve_at = now_mono

        p1_reg, p2_reg = compute_globe_capture_regions(self._cached_screen_rect)
        raw1 = mss_raw_to_bgr(sct.grab(p1_reg))
        raw2 = mss_raw_to_bgr(sct.grab(p2_reg))
        ref_w, ref_h = P1_GLOBE_REGION["width"], P1_GLOBE_REGION["height"]
        if raw1.shape[1] != ref_w or raw1.shape[0] != ref_h:
            interp = cv2.INTER_AREA if raw1.shape[0] > ref_h else cv2.INTER_LINEAR
            raw1 = cv2.resize(raw1, (ref_w, ref_h), interpolation=interp)
        if raw2.shape[1] != ref_w or raw2.shape[0] != ref_h:
            interp = cv2.INTER_AREA if raw2.shape[0] > ref_h else cv2.INTER_LINEAR
            raw2 = cv2.resize(raw2, (ref_w, ref_h), interpolation=interp)

        p1 = analyze_globe_in_frame(
            raw1,
            player_index=0,
            origin_x=P1_GLOBE_REGION["left"],
            origin_y=P1_GLOBE_REGION["top"],
        )
        p2 = analyze_globe_in_frame(
            raw2,
            player_index=1,
            origin_x=P2_GLOBE_REGION["left"],
            origin_y=P2_GLOBE_REGION["top"],
        )
        return p1, p2

    def _loop(self) -> None:
        sct = None
        try:
            sct = mss.mss()
            while not self._stop_evt.is_set():
                t0 = time.perf_counter()
                if not self._external_paused:
                    try:
                        p1, p2 = self._grab_both_vitals(sct)
                        snap = self.evaluate_vitals(p1, p2)
                        if self.on_update is not None:
                            try:
                                self.on_update(snap)
                            except Exception:
                                pass
                    except Exception as exc:
                        logger.warning("[SurvivalMonitor] 監控迴圈錯誤：%s", exc)

                sleep_t = (1.0 / max(1.0, float(self.update_fps))) - (time.perf_counter() - t0)
                if sleep_t > 0:
                    self._stop_evt.wait(sleep_t)
        finally:
            if sct is not None:
                try:
                    sct.close()
                except Exception:
                    pass
