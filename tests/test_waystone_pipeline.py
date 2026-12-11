"""換界石評分配置引擎與 5 階段全自動製作／預兆／Ctrl+Shift 分頁流水線單元測試。"""

from __future__ import annotations

import numpy as np

from automation.waystone_bot import WaystoneBot, WaystoneBotConfig
from core.grid_layout import (
    CURRENCY_TAB_SLOTS_1080,
    INVENTORY_GRID_1080,
    RITUAL_STASH_OMEN_SLOTS_1080,
    STASH_DROPDOWN_TABS_1080,
    WAYSTONE_FOLDER_SUBTABS_1080,
    WAYSTONE_TAB_12X8_1080,
    scale_grid_to_screen,
)
from core.item_parser import parse_poe2_item
from core.waystone_scoring import (
    FolderBucketRule,
    ScoreModRule,
    WaystoneScoringProfile,
    default_waystone_scoring_profiles,
    match_waystone_omen_key,
    score_and_route_waystone,
)

WS_WHITE_T15 = """\
物品種類: 換界石
稀有度: 普通
換界石（階級 15）
--------
物品等級: 81"""

WS_CORRUPTED_T15 = """\
物品種類: 換界石
稀有度: 稀有
舊腐化圖
換界石（階級 15）
--------
物品等級: 81
--------
已腐化"""

WS_4MOD_RARE_T15 = """\
物品種類: 換界石
稀有度: 稀有
四詞圖
換界石（階級 15）
--------
物品稀有度: +40% (augmented)
怪群大小: +20% (augmented)
換界石掉落機率: +80% (augmented)
--------
物品等級: 81
--------
{ 前綴 "A"(階層：1) }
怪物增加10%攻擊、施放、移動速度
{ 前綴 "B"(階層：1) }
怪物有20%機率在擊中時造成中毒
{ 後綴 "C"(階層：1) }
稀有怪物數量增加 25%
{ 後綴 "D"(階層：1) }
魔法怪物群增加 20%"""

WS_6MOD_GOOD_T15 = """\
物品種類: 換界石
稀有度: 稀有
高分神圖
換界石（階級 15）
--------
物品稀有度: +110% (augmented)
怪群大小: +36% (augmented)
怪物效能: +15% (augmented)
換界石掉落機率: +120% (augmented)
--------
物品等級: 81
--------
{ 前綴 "A"(階層：1) }
稀有怪物數量增加 35%
{ 前綴 "B"(階層：1) }
怪物造成等同於傷害15%的額外閃電傷害
{ 前綴 "C"(階層：1) }
怪物有20%機率在擊中時造成中毒
{ 後綴 "D"(階層：1) }
魔法怪物群增加 25%
{ 後綴 "E"(階層：1) }
怪物增加10%攻擊、施放、移動速度
{ 後綴 "F"(階層：1) }
區域中玩家獲得的經驗增加10%"""

WS_6MOD_DANGER_T15 = """\
物品種類: 換界石
稀有度: 稀有
危險圖
換界石（階級 15）
--------
物品稀有度: +150% (augmented)
怪群大小: +40% (augmented)
換界石掉落機率: +140% (augmented)
--------
物品等級: 81
--------
{ 前綴 "A"(階層：1) }
怪物增加11%攻擊、施放、移動速度
{ 前綴 "B"(階層：1) }
怪物造成等同於傷害15%的額外閃電傷害
{ 前綴 "C"(階層：1) }
怪物有31%機率在擊中時造成中毒
{ 後綴 "D"(階層：1) }
玩家有28(30-25)%更少冷卻時間恢復率
{ 後綴 "E"(階層：1) }
怪物生命提高20%
{ 後綴 "F"(階層：1) }
怪物護甲提高20%"""

WS_T16_UPGRADED = """\
物品種類: 換界石
稀有度: 稀有
升階十六
換界石（階級 16）
--------
物品稀有度: +50% (augmented)
怪群大小: +25% (augmented)
換界石掉落機率: +100% (augmented)
--------
物品等級: 82
--------
{ 前綴 "A"(階層：1) }
怪物增加10%攻擊、施放、移動速度
--------
已腐化"""

OMEN_CHAOTIC_RARITY_10 = """\
物品種類: 預兆
稀有度: 通貨
混沌稀有度之兆
--------
堆疊數量: 10 / 10"""

EXISTING_SCROLL = """\
物品種類: 通貨
稀有度: 通貨
知識卷軸
--------
堆疊數量: 5 / 40"""


def test_waystone_scoring_profiles_and_routing() -> None:
    profs = default_waystone_scoring_profiles()
    assert len(profs) == 3

    # 往返序列化檢查
    base = profs[0]
    base.mod_rules = (ScoreModRule(pattern="經驗增加#%", points=25.0),)
    reloaded = WaystoneScoringProfile.from_dict(base.to_dict())
    assert reloaded.name == base.name
    assert len(reloaded.buckets) == 6
    assert reloaded.mod_rules[0].points == 25.0

    it_good = parse_poe2_item(WS_6MOD_GOOD_T15)
    it_danger = parse_poe2_item(WS_6MOD_DANGER_T15)
    it_t16 = parse_poe2_item(WS_T16_UPGRADED)
    assert it_good and it_danger and it_t16

    # 1. 高分神圖應命中 #1 (S 級神圖 >= 160)
    r_good = score_and_route_waystone(it_good, reloaded)
    assert not r_good.is_danger
    assert r_good.total_score >= 250.0  # 110 + 54 + 24 + 7.5 + 42 + 15 + 25 = 277.5
    assert r_good.target_subtab == 1

    # 2. 危險詞即使分數極高，仍須優先歸入 #6 危險詞回收頁
    r_bad = score_and_route_waystone(it_danger, reloaded)
    assert r_bad.is_danger is True
    assert "冷卻時間恢復率" in r_bad.matched_danger_mod
    assert r_bad.target_subtab == 6

    # 3. 啟用 T16 專區時（預設配置 #3 怪群衝等特化），T16 應直進 #1 專區
    r_t16 = score_and_route_waystone(it_t16, profs[2])
    assert r_t16.target_subtab == 1 and "T16" in r_t16.bucket_label

    # 4. 預兆名稱辨識
    it_omen = parse_poe2_item(OMEN_CHAOTIC_RARITY_10)
    assert it_omen is not None
    assert match_waystone_omen_key(it_omen) == "chaotic_rarity"


class _FakePipelineEnv:
    """完整模擬 POE2 倉庫頁（地圖倉／通貨倉／祭祀倉／WayStones 資料夾）與玩家背包的虛擬機。"""

    def __init__(self, map_items: list[str], *, omen_stack_text: str = OMEN_CHAOTIC_RARITY_10) -> None:
        self.rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
        self.inv_grid = scale_grid_to_screen(INVENTORY_GRID_1080, self.rect)
        self.ws_grid = scale_grid_to_screen(WAYSTONE_TAB_12X8_1080, self.rect)
        self.current_tab = "waystone_map"
        self.current_folder_subtab = 1

        # 背包預設右下角 (11,4) 放一格既有物品，驗證流水線絕不誤動
        self.inv: dict[tuple[int, int], str] = {(11, 4): EXISTING_SCROLL}
        self.map_tab: dict[tuple[int, int], str] = {
            (i % 12, i // 12): txt for i, txt in enumerate(map_items)
        }
        self.ritual_omen_slot = RITUAL_STASH_OMEN_SLOTS_1080[1]
        self.omen_stack_text = omen_stack_text
        self.sorted_into: dict[int, list[str]] = {}
        self.omen_activations = 0
        self.returned_omens = 0
        self.shift_calls: list[tuple[tuple[int, int], int]] = []
        self.ctrl_shift_clicks: list[tuple[int, int]] = []
        self._active_omen_rem: dict[tuple[int, int], int] = {}

    def grab_frame(self, _rect: dict[str, int]) -> np.ndarray:
        frame = np.full((1080, 1920, 3), 8, dtype=np.uint8)
        for c, r in self.inv:
            x1, y1, x2, y2 = self.inv_grid.cell_box(c, r)
            frame[y1 + 6 : y2 - 6, x1 + 6 : x2 - 6] = (150, 130, 95)
        if self.current_tab == "waystone_map":
            for c, r in self.map_tab:
                x1, y1, x2, y2 = self.ws_grid.cell_box(c, r)
                frame[y1 + 6 : y2 - 6, x1 + 6 : x2 - 6] = (150, 130, 95)
        return frame

    def _find_inv_cell(self, x: int, y: int) -> tuple[int, int] | None:
        for c in range(12):
            for r in range(5):
                cx, cy = self.inv_grid.cell_center(c, r)
                if abs(cx - x) <= 10 and abs(cy - y) <= 10:
                    return (c, r)
        return None

    def _find_map_cell(self, x: int, y: int) -> tuple[int, int] | None:
        for c, r in self.map_tab:
            cx, cy = self.ws_grid.cell_center(c, r)
            if abs(cx - x) <= 10 and abs(cy - y) <= 10:
                return (c, r)
        return None

    def _next_free_inv(self) -> tuple[int, int]:
        for c in range(12):
            for r in range(5):
                if (c, r) not in self.inv:
                    return (c, r)
        raise AssertionError("Backpack full")

    # 實作 MKAutomationController 介面
    def reset_session(self) -> None:
        pass

    def check_safety(self) -> None:
        pass

    def sleep_jitter(self, _sec: float, **_kw) -> None:
        pass

    def copy_item_at(self, x: int, y: int, **_kw) -> str | None:
        inv_c = self._find_inv_cell(x, y)
        if inv_c is not None:
            return self.inv.get(inv_c)
        if self.current_tab == "waystone_map":
            mc = self._find_map_cell(x, y)
            if mc is not None:
                return self.map_tab.get(mc)
        if self.current_tab == "ritual":
            if abs(x - self.ritual_omen_slot[0]) <= 12 and abs(y - self.ritual_omen_slot[1]) <= 12:
                return self.omen_stack_text
        return None

    def click(self, x: int, y: int, *, button: str = "left", ctrl: bool = False, shift: bool = False, **_kw) -> None:
        # 切換倉庫頁
        if button == "left" and not ctrl and not shift:
            for tk, (tx, ty) in STASH_DROPDOWN_TABS_1080.items():
                if abs(x - tx) <= 12 and abs(y - ty) <= 12:
                    self.current_tab = tk
                    return
            if self.current_tab == "waystone_folder":
                for idx, (fx, fy) in enumerate(WAYSTONE_FOLDER_SUBTABS_1080, start=1):
                    if abs(x - fx) <= 12 and abs(y - fy) <= 12:
                        self.current_folder_subtab = idx
                        return
            return

        # 地圖倉 Ctrl+左鍵 → 移進背包
        if self.current_tab == "waystone_map" and ctrl and not shift:
            mc = self._find_map_cell(x, y)
            if mc is not None and mc in self.map_tab:
                self.inv[self._next_free_inv()] = self.map_tab.pop(mc)
                return

        # 祭祀倉 Ctrl+左鍵：從祭祀倉拿預兆 或 歸還剩餘預兆
        if self.current_tab == "ritual" and ctrl and not shift:
            if abs(x - self.ritual_omen_slot[0]) <= 12 and abs(y - self.ritual_omen_slot[1]) <= 12:
                cell = self._next_free_inv()
                self.inv[cell] = self.omen_stack_text
                self._active_omen_rem[cell] = 10
                return
            inv_c = self._find_inv_cell(x, y)
            if inv_c is not None and inv_c in self.inv:
                self.inv.pop(inv_c)
                self.returned_omens += 1
                return

        # 背包內右鍵開啟預兆
        if button == "right":
            inv_c = self._find_inv_cell(x, y)
            if inv_c is not None and inv_c in self.inv and "預兆" in self.inv[inv_c]:
                self.omen_activations += 1
                return

        # WayStones 資料夾 Ctrl+Shift+左鍵歸位
        if self.current_tab == "waystone_folder" and ctrl and shift:
            inv_c = self._find_inv_cell(x, y)
            if inv_c is not None and inv_c in self.inv:
                self.ctrl_shift_clicks.append(inv_c)
                self.sorted_into.setdefault(self.current_folder_subtab, []).append(self.inv.pop(inv_c))
                return

    def shift_click_sequence(self, orb_pos: tuple[int, int], targets: list[tuple[int, int]], **_kw) -> int:
        self.shift_calls.append((orb_pos, len(targets)))
        for tx, ty in targets:
            inv_c = self._find_inv_cell(tx, ty)
            if inv_c is None or inv_c not in self.inv:
                continue
            if orb_pos == CURRENCY_TAB_SLOTS_1080["alchemy"]:
                self.inv[inv_c] = WS_4MOD_RARE_T15
            elif orb_pos == CURRENCY_TAB_SLOTS_1080["exalted_1"]:
                # 偶數格升級為神圖，奇數格出一張危險詞圖驗證分頁
                self.inv[inv_c] = WS_6MOD_DANGER_T15 if (inv_c[0] + inv_c[1]) % 2 == 1 else WS_6MOD_GOOD_T15
            elif orb_pos == CURRENCY_TAB_SLOTS_1080["chaos_1"]:
                # 消耗一顆當前背包預兆
                for oc in list(self._active_omen_rem.keys()):
                    if self._active_omen_rem[oc] > 0:
                        self._active_omen_rem[oc] -= 1
                        if self._active_omen_rem[oc] <= 0:
                            self.inv.pop(oc, None)
                            self._active_omen_rem.pop(oc, None)
                        break
            elif orb_pos == CURRENCY_TAB_SLOTS_1080["vaal"]:
                if "已腐化" not in self.inv[inv_c]:
                    self.inv[inv_c] = self.inv[inv_c] + "\n--------\n已腐化"
        return len(targets)


def test_waystone_simple_pipeline_end_to_end(monkeypatch) -> None:
    from automation import waystone_bot as wb_mod

    monkeypatch.setattr(
        wb_mod,
        "resolve_capture_rect",
        lambda *_a, **_k: {"left": 0, "top": 0, "width": 1920, "height": 1080},
    )

    # 地圖倉放 1 顆已腐化（必須跳過）+ 3 顆未腐化白圖 + 1 顆未腐化 4 詞黃圖
    env = _FakePipelineEnv(
        [WS_CORRUPTED_T15, WS_WHITE_T15, WS_WHITE_T15, WS_WHITE_T15, WS_4MOD_RARE_T15]
    )
    prof = WaystoneScoringProfile(
        name="測試",
        buckets=(
            FolderBucketRule(1, "S 級", True, "score", 160.0),
            FolderBucketRule(2, "A 級", True, "score", 80.0),
            FolderBucketRule(3, "B 級", True, "score", 0.0),
            FolderBucketRule(4, "預留", False, "score", 0.0),
            FolderBucketRule(5, "預留", False, "score", 0.0),
            FolderBucketRule(6, "危險詞回收", True, "danger", 0.0),
        ),
    )

    rep = WaystoneBot(
        config=WaystoneBotConfig(
            mode="pipeline_simple",
            batch_count=4,
            source_tier=15,
            pipeline_vaal=True,
            pipeline_auto_sort=True,
            scoring_profile=prof,
        ),
        grab_frame_fn=env.grab_frame,
        mk_controller=env,  # type: ignore[arg-type]
    ).run()

    assert rep.aborted_reason == ""
    assert rep.pulled_count == 4           # 跳過腐化圖，正好拿 4 顆未腐化
    assert rep.sorted_count == 4
    assert len(env.ctrl_shift_clicks) == 4  # 必須用 Ctrl+Shift+左鍵歸入資料夾
    assert (11, 4) in env.inv               # 玩家原本背包內的卷軸完好無損
    assert len(env.sorted_into.get(1, [])) == 2
    assert len(env.sorted_into.get(6, [])) == 2
    # 檢查 Shift 連點順序：點金(3白) → 崇高(4×2=8下) → 瓦爾(4)
    assert env.shift_calls[0] == (CURRENCY_TAB_SLOTS_1080["alchemy"], 3)
    assert env.shift_calls[1] == (CURRENCY_TAB_SLOTS_1080["exalted_1"], 8)
    assert env.shift_calls[2] == (CURRENCY_TAB_SLOTS_1080["vaal"], 4)


def test_waystone_advanced_pipeline_with_multi_stack_omens_and_return(monkeypatch) -> None:
    from automation import waystone_bot as wb_mod

    monkeypatch.setattr(
        wb_mod,
        "resolve_capture_rect",
        lambda *_a, **_k: {"left": 0, "top": 0, "width": 1920, "height": 1080},
    )

    # 12 顆 6 詞圖 → 需拿 2 疊預兆（10 + 10），啟動 2 次，最後歸還剩餘 1 疊（8 個）
    env = _FakePipelineEnv([WS_6MOD_GOOD_T15] * 12)
    rep = WaystoneBot(
        config=WaystoneBotConfig(
            mode="pipeline_advanced",
            batch_count=12,
            source_tier=15,
            selected_omens=("chaotic_rarity",),
            pipeline_vaal=True,
            pipeline_auto_sort=True,
            scoring_profile=default_waystone_scoring_profiles()[0],
        ),
        grab_frame_fn=env.grab_frame,
        mk_controller=env,  # type: ignore[arg-type]
    ).run()

    assert rep.aborted_reason == ""
    assert rep.pulled_count == 12
    assert rep.omens_used == 12
    assert rep.sorted_count == 12
    assert env.omen_activations == 2   # 第 1 疊（前 10 顆）啟動一次 + 第 2 疊（後 2 顆）啟動一次
    assert env.returned_omens == 1     # 用剩的 8 個預兆自動歸還祭祀倉
    assert (11, 4) in env.inv          # 原本背包內物品完好無損
    # 確認混沌石分兩段（10 + 2）Shift 連點，再全批瓦爾 12 顆
    assert (CURRENCY_TAB_SLOTS_1080["chaos_1"], 10) in env.shift_calls
    assert (CURRENCY_TAB_SLOTS_1080["chaos_1"], 2) in env.shift_calls
    assert (CURRENCY_TAB_SLOTS_1080["vaal"], 12) in env.shift_calls


def test_season_memo_defaults_and_persistence(tmp_path) -> None:
    from core.profile_manager import ProfileManager

    pm = ProfileManager(path=tmp_path / "profiles.json")
    pm.load()
    memo = pm.get_season_memo()
    assert len(memo["checklist"]) >= 8
    assert "詞綴庫" in memo["checklist"][0]["text"]

    memo["checklist"][0]["done"] = True
    memo["notes"] = "新賽季備註測試"
    pm.set_season_memo(memo, persist=True)

    pm2 = ProfileManager(path=tmp_path / "profiles.json")
    pm2.load()
    loaded = pm2.get_season_memo()
    assert loaded["checklist"][0]["done"] is True
    assert loaded["notes"] == "新賽季備註測試"
