"""
automation/craft_bot.py
POE2 通貨倉半自動做裝引擎（右鍵通貨 → 左鍵中央格 → Ctrl+Alt+C 詞綴與階層判讀 → 命中立即停手）。

核心安全機制：
  - 每次動手前必先讀取目標裝備：若已腐化、空槽或「已命中目標詞綴」則 0 消耗立刻停手。
  - 內建最大消耗顆數防燒光上限（max_attempts），並偵測連續未變化（通貨用盡）自動停止。
  - 完整整合三重安全閥（F12 急停、離開 POE2 前景自動停、手動晃動滑鼠立刻中止）。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable, Optional

from core.display_utils import resolve_capture_rect
from core.feedback_sound import play_follow_on
from core.grid_layout import CURRENCY_TAB_SLOTS_1080, scale_point_to_screen
from core.item_parser import ItemRule, ModCondition, ParsedItem, parse_poe2_item
from core.mk_automation import MKAutomationController, SafetyAbortError

logger = logging.getLogger(__name__)

CRAFT_WORKFLOW_LABELS: dict[str, str] = {
    "chaos_spam": "混沌洗詞（對稀有裝重複上混沌石）",
    "magic_to_rare": "白→藍→黃漸進（蛻變→增幅→富豪→崇高）",
    "single_orb": "指定單一通貨連點（自選通貨）",
}

ORB_LABELS: dict[str, str] = {
    "chaos_1": "混沌石（普通）",
    "chaos_2": "強效混沌石 (II)",
    "chaos_3": "完美混沌石 (III)",
    "exalted_1": "崇高石（普通）",
    "exalted_2": "強效崇高石 (II)",
    "exalted_3": "完美崇高石 (III)",
    "regal_1": "富豪石（普通）",
    "regal_2": "強效富豪石 (II)",
    "regal_3": "完美富豪石 (III)",
    "transmute_1": "蛻變石（普通）",
    "transmute_2": "強效蛻變石 (II)",
    "augment_1": "增幅石（普通）",
    "augment_2": "強效增幅石 (II)",
    "alchemy": "點金石",
    "annul": "無效石",
    "divine": "神聖石",
    "vaal": "瓦爾寶珠",
}


@dataclass
class CraftBotConfig:
    """半自動做裝引擎設定。"""

    workflow: str = "chaos_spam"            # chaos_spam | magic_to_rare | single_orb
    primary_orb: str = "chaos_1"            # single_orb / chaos_spam 主力通貨鍵
    orb_tier: int = 1                       # magic_to_rare 使用的通貨階級 (1/2/3)
    chaos_when_full: bool = False           # magic_to_rare 若滿 6 詞是否改點混沌繼續洗
    max_attempts: int = 10                  # 最大消耗通貨顆數（防燒光）
    dry_run: bool = True                    # 安全試讀：僅讀取解析中央格並比對規則，不點擊通貨
    conditions: tuple[ModCondition, ...] = ()
    match_all: bool = True                  # True=全部命中(AND), False=至少命中 min_match_count 條
    min_match_count: int = 1
    forbid_mods: tuple[ModCondition, ...] = ()
    capture_target: str = "auto"
    game_window_keyword: str = "Path of Exile"
    require_game_focus: bool = True
    failsafe_move_px: float = 40.0
    step_delay_sec: float = 0.14


@dataclass(frozen=True)
class CraftStepLog:
    """單步做裝操作紀錄。"""

    step: int
    orb_used: str
    item: ParsedItem
    matched: bool
    note: str


@dataclass
class CraftRunReport:
    """做裝執行結果摘要。"""

    hit_target: bool = False
    orbs_used: int = 0
    final_item: Optional[ParsedItem] = None
    stop_reason: str = ""
    aborted_reason: str = ""
    steps: list[CraftStepLog] = field(default_factory=list)


def build_craft_target_rule(config: CraftBotConfig) -> ItemRule:
    """依使用者條件建立目標停手 ItemRule。"""
    if config.match_all:
        return ItemRule(
            id="craft_target",
            label="做裝目標條件",
            action="stop_craft",
            all_mods=config.conditions,
            forbid_mods=config.forbid_mods,
        )
    return ItemRule(
        id="craft_target",
        label="做裝目標條件",
        action="stop_craft",
        any_mods=config.conditions,
        any_mods_min_count=max(1, int(config.min_match_count)),
        forbid_mods=config.forbid_mods,
    )


def decide_next_orb(item: ParsedItem, config: CraftBotConfig) -> Optional[str]:
    """
    依當前裝備狀態與做裝流程決定下一顆要點擊的通貨鍵名（對應 CURRENCY_TAB_SLOTS_1080）。
    回傳 None 代表不應再繼續點擊（例如已腐化、無法適用或已滿詞）。
    """
    if item.corrupted or item.unidentified:
        return None
    tier = max(1, min(3, int(config.orb_tier)))
    t_aug = min(2, tier)  # 增幅／蛻變依通貨倉對應 1/2/3

    if config.workflow == "single_orb":
        return config.primary_orb if config.primary_orb in CURRENCY_TAB_SLOTS_1080 else None

    if config.workflow == "chaos_spam":
        if item.rarity == "normal":
            return "alchemy"
        if item.rarity == "magic":
            return f"regal_{tier}"
        if item.rarity == "rare":
            return config.primary_orb if config.primary_orb.startswith("chaos_") else "chaos_1"
        return None

    # magic_to_rare 漸進做裝
    if item.rarity == "normal":
        return f"transmute_{tier}"
    if item.rarity == "magic":
        total_affixes = (
            (item.prefix_count + item.suffix_count)
            if item.has_detailed_tiers
            else len(item.mods)
        )
        if total_affixes < 2:
            return f"augment_{t_aug}"
        return f"regal_{tier}"
    if item.rarity == "rare":
        if item.has_detailed_tiers:
            if item.open_prefixes > 0 or item.open_suffixes > 0:
                return f"exalted_{tier}"
        elif len(item.mods) < 6:
            return f"exalted_{tier}"
        return f"chaos_{tier}" if config.chaos_when_full else None

    return None


class CraftBot:
    """POE2 通貨倉半自動做裝控制器。"""

    def __init__(
        self,
        *,
        config: CraftBotConfig,
        stop_event: Optional[threading.Event] = None,
        on_status: Optional[Callable[[str], None]] = None,
        on_step: Optional[Callable[[CraftStepLog], None]] = None,
        mk_controller: Optional[MKAutomationController] = None,
    ) -> None:
        self.config = config
        self.stop_event = stop_event or threading.Event()
        self._on_status = on_status
        self._on_step = on_step
        self._mk = mk_controller or MKAutomationController(
            stop_event=self.stop_event,
            require_game_focus=config.require_game_focus,
            game_window_keyword=config.game_window_keyword,
            failsafe_move_px=config.failsafe_move_px,
        )

    def _emit(self, msg: str) -> None:
        if self._on_status is not None:
            self._on_status(msg)

    def _record_step(self, report: CraftRunReport, log: CraftStepLog) -> None:
        report.steps.append(log)
        if self._on_step is not None:
            self._on_step(log)

    def run(self) -> CraftRunReport:
        report = CraftRunReport()
        self._mk.reset_session()
        rule = build_craft_target_rule(self.config)
        has_conditions = bool(self.config.conditions or self.config.forbid_mods)

        screen_rect = resolve_capture_rect(
            self.config.capture_target,
            game_keyword=self.config.game_window_keyword,
        )
        craft_pt = scale_point_to_screen(
            CURRENCY_TAB_SLOTS_1080["craft_slot"], screen_rect, anchor="left"
        )

        try:
            self._mk.check_safety()
            self._emit("正在讀取通貨倉中央格裝備詞綴…")
            raw = self._mk.copy_item_at(craft_pt[0], craft_pt[1], detailed=True, retries=3)
            if not raw:
                report.stop_reason = "中央做裝格未偵測到裝備（請確認已開啟通貨倉並放上裝備）。"
                self._emit(f"⚠ {report.stop_reason}")
                return report

            item = parse_poe2_item(raw)
            if item is None:
                report.stop_reason = "剪貼簿內容非有效 POE2 裝備格式。"
                self._emit(f"⚠ {report.stop_reason}")
                return report

            report.final_item = item
            already_hit = has_conditions and rule.matches(item)
            next_orb = decide_next_orb(item, self.config)
            init_note = (
                "已符合目標條件！"
                if already_hit
                else (f"下一步預定：{ORB_LABELS.get(next_orb, next_orb)}" if next_orb else "無法再施加通貨")
            )
            self._record_step(
                report,
                CraftStepLog(step=0, orb_used="初始檢視", item=item, matched=already_hit, note=init_note),
            )

            if self.config.dry_run:
                report.hit_target = already_hit
                report.stop_reason = f"安全試讀完成（{init_note}，未消耗任何通貨）。"
                self._emit(f"✓ {report.stop_reason}")
                return report

            if already_hit:
                report.hit_target = True
                report.stop_reason = "裝備原本即符合目標條件，0 消耗停手！"
                play_follow_on()
                self._emit(f"🎉 {report.stop_reason}")
                return report

            if item.corrupted:
                report.stop_reason = "裝備已腐化，無法加工。"
                self._emit(f"⚠ {report.stop_reason}")
                return report

            if not has_conditions and self.config.max_attempts > 1:
                report.stop_reason = "未設定任何目標詞綴條件，為避免白燒通貨已自動中止（單點請設上限=1）。"
                self._emit(f"⚠ {report.stop_reason}")
                return report

            no_change_streak = 0
            limit = max(1, int(self.config.max_attempts))

            for step_i in range(1, limit + 1):
                self._mk.check_safety()
                orb_key = decide_next_orb(item, self.config)
                if not orb_key or orb_key not in CURRENCY_TAB_SLOTS_1080:
                    report.stop_reason = "裝備已滿詞或無適用的下一步通貨，安全停手。"
                    self._emit(f"ℹ {report.stop_reason}")
                    break

                orb_label = ORB_LABELS.get(orb_key, orb_key)
                orb_pt = scale_point_to_screen(
                    CURRENCY_TAB_SLOTS_1080[orb_key], screen_rect, anchor="left"
                )
                self._emit(f"第 {step_i}/{limit} 次：右鍵 {orb_label} → 左鍵中央格…")
                self._mk.click(orb_pt[0], orb_pt[1], button="right")
                self._mk.sleep_jitter(self.config.step_delay_sec)
                self._mk.click(craft_pt[0], craft_pt[1], button="left")
                self._mk.sleep_jitter(max(0.12, self.config.step_delay_sec))

                prev_fp = item.fingerprint
                new_raw = self._mk.copy_item_at(craft_pt[0], craft_pt[1], detailed=True, retries=3)
                if not new_raw:
                    report.stop_reason = "施加通貨後無法重新讀取裝備，安全停手。"
                    self._emit(f"⚠ {report.stop_reason}")
                    break
                new_item = parse_poe2_item(new_raw)
                if new_item is None:
                    report.stop_reason = "解析更新後的裝備失敗，安全停手。"
                    self._emit(f"⚠ {report.stop_reason}")
                    break

                if new_item.fingerprint == prev_fp:
                    no_change_streak += 1
                    if no_change_streak >= 2:
                        report.stop_reason = f"連續 2 次裝備未變化（可能 {orb_label} 已用完或無法施加），安全停手。"
                        self._emit(f"⚠ {report.stop_reason}")
                        break
                    continue

                no_change_streak = 0
                report.orbs_used += 1
                item = new_item
                report.final_item = item
                matched = has_conditions and rule.matches(item)
                note = "🎉 命中目標詞綴！" if matched else f"{item.prefix_count}前 {item.suffix_count}後 · 未達標"
                self._record_step(
                    report,
                    CraftStepLog(
                        step=step_i,
                        orb_used=orb_label,
                        item=item,
                        matched=matched,
                        note=note,
                    ),
                )
                if matched:
                    report.hit_target = True
                    report.stop_reason = f"第 {report.orbs_used} 顆成功命中目標詞綴，已立即停手！"
                    play_follow_on()
                    self._emit(f"🎉 {report.stop_reason}")
                    break
                if item.corrupted:
                    report.stop_reason = "裝備已瓦爾腐化，自動停手。"
                    self._emit(f"ℹ {report.stop_reason}")
                    break
            else:
                report.stop_reason = f"已達最大消耗上限（{limit} 顆）尚未命中，安全停手。"
                self._emit(f"⏹ {report.stop_reason}")

        except SafetyAbortError as exc:
            report.aborted_reason = str(exc)
            self._emit(f"⚠ {exc}")
        except Exception as exc:
            report.aborted_reason = str(exc)
            logger.exception("[CraftBot] 執行發生例外")
            self._emit(f"✕ 發生錯誤：{exc}")

        return report
