"""半自動做裝（CraftBot）、換界石自動製作與分類（WaystoneBot）及祭祀黑白名單單元測試。"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from automation.craft_bot import (
    CraftBot,
    CraftBotConfig,
    decide_next_orb,
)
from automation.ritual_bot import RitualBotConfig, evaluate_ritual_item
from automation.waystone_bot import (
    WaystoneBot,
    WaystoneBotConfig,
    classify_waystone,
)
from core.grid_layout import (
    CURRENCY_TAB_SLOTS_1080,
    INVENTORY_GRID_1080,
    scale_grid_to_screen,
)
from core.item_parser import ModCondition, parse_poe2_item
from core.poe2_mod_db import ModEntry, Poe2ModDatabase
from tests.test_mk_foundation import (
    SAMPLE_OMEN_ZH,
    SAMPLE_SCEPTRE_ZH,
    SAMPLE_UNIQUE_HELM_ZH,
    SAMPLE_WAYSTONE_EN,
    SAMPLE_WAYSTONE_ZH,
)
from tests.test_ritual_bot import _make_mock_price_db

SAMPLE_NORMAL_SCEPTRE = """\
物品種類: 權杖
稀有度: 普通
魔道權杖
--------
物品等級: 80"""

SAMPLE_MAGIC_1MOD_SCEPTRE = """\
物品種類: 權杖
稀有度: 魔法
侯爵的 魔道權杖
--------
物品等級: 80
--------
{ 前綴 "侯爵的"(階層：5) }
增加41(39-44)%精魂"""

SAMPLE_NORMAL_WAYSTONE = """\
物品種類: 換界石
稀有度: 普通
換界石（階級 15）
--------
物品等級: 81"""


def test_ritual_whitelist_and_blacklist_override_price(tmp_path: Path) -> None:
    db = _make_mock_price_db(tmp_path)
    helm = parse_poe2_item(SAMPLE_UNIQUE_HELM_ZH)
    omen = parse_poe2_item(SAMPLE_OMEN_ZH)
    assert helm is not None and omen is not None

    # 勝者之冠雖僅 3 Ex (<30)，但列進白名單應強制選取
    cfg_wl = RitualBotConfig(min_value_exalted=30.0, whitelist_names=("勝者之冠",))
    dec_h, reason_h, _, _, _ = evaluate_ritual_item(
        helm, price_db=db, config=cfg_wl, is_final_page=False
    )
    assert dec_h == "defer" and "白名單" in reason_h

    # 右旋提升之兆雖值 50 Ex (>=30)，但列進黑名單應最高優先略過
    cfg_bl = RitualBotConfig(min_value_exalted=30.0, blacklist_names=("Dextral Exaltation",))
    dec_o, reason_o, _, _, _ = evaluate_ritual_item(
        omen, price_db=db, config=cfg_bl, is_final_page=True
    )
    assert dec_o == "skip" and "黑名單" in reason_o


def test_craft_decide_next_orb_progression() -> None:
    cfg = CraftBotConfig(workflow="magic_to_rare", orb_tier=1, chaos_when_full=False)
    it_norm = parse_poe2_item(SAMPLE_NORMAL_SCEPTRE)
    it_m1 = parse_poe2_item(SAMPLE_MAGIC_1MOD_SCEPTRE)
    it_rare_full = parse_poe2_item(SAMPLE_SCEPTRE_ZH)
    assert it_norm and it_m1 and it_rare_full

    assert decide_next_orb(it_norm, cfg) == "transmute_1"
    assert decide_next_orb(it_m1, cfg) == "augment_1"
    assert decide_next_orb(it_rare_full, cfg) is None  # 滿 6 詞安全停手

    cfg.chaos_when_full = True
    assert decide_next_orb(it_rare_full, cfg) == "chaos_1"


class _StubCraftMK:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self._idx = 0
        self.clicks: list[tuple[int, int, str, bool]] = []

    def reset_session(self) -> None:
        pass

    def check_safety(self) -> None:
        pass

    def sleep_jitter(self, _sec: float, **_kw) -> None:
        pass

    def copy_item_at(self, _x: int, _y: int, **_kw) -> str | None:
        if not self._responses:
            return None
        res = self._responses[min(self._idx, len(self._responses) - 1)]
        self._idx += 1
        return res

    def click(self, x: int, y: int, *, button: str = "left", ctrl: bool = False, **_kw) -> None:
        self.clicks.append((x, y, button, ctrl))


def test_craft_bot_stops_immediately_on_hit_and_dry_run_never_clicks(monkeypatch) -> None:
    from automation import craft_bot as cb_mod

    monkeypatch.setattr(
        cb_mod,
        "resolve_capture_rect",
        lambda *_a, **_k: {"left": 0, "top": 0, "width": 1920, "height": 1080},
    )
    monkeypatch.setattr(cb_mod, "play_follow_on", lambda: None)

    cond = (
        ModCondition(pattern="%精魂", min_value=35.0, kind="prefix"),
        ModCondition(pattern="友方所造成的傷害", min_value=45.0, kind="prefix"),
    )

    # 1. Dry-Run 絕不點擊通貨
    mk_dry = _StubCraftMK([SAMPLE_NORMAL_SCEPTRE])
    rep_dry = CraftBot(
        config=CraftBotConfig(workflow="magic_to_rare", dry_run=True, conditions=cond),
        mk_controller=mk_dry,  # type: ignore[arg-type]
    ).run()
    assert rep_dry.orbs_used == 0 and mk_dry.clicks == []

    # 2. 實戰：從普通基底 → 1 顆蛻變後直接模擬命中目標稀有裝 → 立即停手（消耗 1 顆）
    mk_live = _StubCraftMK([SAMPLE_NORMAL_SCEPTRE, SAMPLE_SCEPTRE_ZH])
    rep_live = CraftBot(
        config=CraftBotConfig(
            workflow="magic_to_rare", dry_run=False, max_attempts=10, conditions=cond
        ),
        mk_controller=mk_live,  # type: ignore[arg-type]
    ).run()
    assert rep_live.hit_target is True
    assert rep_live.orbs_used == 1
    # 第一下右鍵蛻變石，第二下左鍵中央做裝格
    assert mk_live.clicks[0][:3] == (*CURRENCY_TAB_SLOTS_1080["transmute_1"], "right")
    assert mk_live.clicks[1][:3] == (*CURRENCY_TAB_SLOTS_1080["craft_slot"], "left")


def test_waystone_classification_and_extract_and_batch_craft(monkeypatch) -> None:
    from automation import waystone_bot as wb_mod

    monkeypatch.setattr(
        wb_mod,
        "resolve_capture_rect",
        lambda *_a, **_k: {"left": 0, "top": 0, "width": 1920, "height": 1080},
    )

    ws_danger = parse_poe2_item(SAMPLE_WAYSTONE_ZH)
    ws_farm = parse_poe2_item(SAMPLE_WAYSTONE_EN)
    ws_norm = parse_poe2_item(SAMPLE_NORMAL_WAYSTONE)
    assert ws_danger and ws_farm and ws_norm

    cfg = WaystoneBotConfig(min_tier=15, min_pack_size_pct=20.0, min_drop_pct=80.0)
    assert classify_waystone(ws_danger, cfg)[0] == "danger"
    assert classify_waystone(ws_farm, cfg)[0] == "farm_juice"
    assert classify_waystone(ws_norm, cfg)[0] == "needs_craft"

    # 建構合成右側背包畫面：格 (0,0)=危險圖、(1,0)=高量安全圖、(2,0)=白圖
    frame = np.full((1080, 1920, 3), 8, dtype=np.uint8)
    inv_grid = scale_grid_to_screen(
        INVENTORY_GRID_1080, {"left": 0, "top": 0, "width": 1920, "height": 1080}
    )
    for c in (0, 1, 2):
        x1, y1, x2, y2 = inv_grid.cell_box(c, 0)
        frame[y1 + 6 : y2 - 6, x1 + 6 : x2 - 6] = (140, 120, 90)

    class _StubWsMK:
        def __init__(self, cell_map: dict[tuple[int, int], list[str]]) -> None:
            self.cell_map = {k: list(v) for k, v in cell_map.items()}
            self.clicks: list[tuple[int, int, str, bool]] = []

        def reset_session(self) -> None:
            pass

        def check_safety(self) -> None:
            pass

        def sleep_jitter(self, _sec: float, **_kw) -> None:
            pass

        def copy_item_at(self, x: int, y: int, **_kw) -> str | None:
            for (c, r), stack in self.cell_map.items():
                cx, cy = inv_grid.cell_center(c, r)
                if abs(cx - x) <= 8 and abs(cy - y) <= 8:
                    return stack.pop(0) if len(stack) > 1 else stack[0]
            return None

        def click(self, x: int, y: int, *, button: str = "left", ctrl: bool = False, **_kw) -> None:
            self.clicks.append((x, y, button, ctrl))

    # 測試 1：extract 模式僅 Ctrl+左鍵搬出危險圖 (0,0)
    mk_ex = _StubWsMK(
        {
            (0, 0): [SAMPLE_WAYSTONE_ZH],
            (1, 0): [SAMPLE_WAYSTONE_EN],
            (2, 0): [SAMPLE_NORMAL_WAYSTONE],
        }
    )
    rep_ex = WaystoneBot(
        config=WaystoneBotConfig(
            source_grid="inventory_12x5", mode="extract", extract_categories=("danger",)
        ),
        grab_frame_fn=lambda _r: frame,
        mk_controller=mk_ex,  # type: ignore[arg-type]
    ).run()
    assert rep_ex.scanned_count == 3
    assert rep_ex.extracted_count == 1
    assert mk_ex.clicks == [(*inv_grid.cell_center(0, 0), "left", True)]

    # 測試 2：batch_craft 模式自動對白圖 (2,0) 點金石 → 升級為高量安全圖
    mk_cr = _StubWsMK(
        {
            (0, 0): [SAMPLE_WAYSTONE_ZH],
            (1, 0): [SAMPLE_WAYSTONE_EN],
            (2, 0): [SAMPLE_NORMAL_WAYSTONE, SAMPLE_WAYSTONE_EN],
        }
    )
    rep_cr = WaystoneBot(
        config=WaystoneBotConfig(mode="batch_craft", max_orbs=10),
        grab_frame_fn=lambda _r: frame,
        mk_controller=mk_cr,  # type: ignore[arg-type]
    ).run()
    assert rep_cr.orbs_used == 1
    assert rep_cr.category_counts["farm_juice"] == 2
    assert mk_cr.clicks[0][:3] == (*CURRENCY_TAB_SLOTS_1080["alchemy"], "right")
    assert mk_cr.clicks[1][:3] == (*inv_grid.cell_center(2, 0), "left")


def test_mod_condition_official_hash_placeholder_and_waystone_danger() -> None:
    sceptre = parse_poe2_item(SAMPLE_SCEPTRE_ZH)
    helm = parse_poe2_item(SAMPLE_UNIQUE_HELM_ZH)
    ws = parse_poe2_item(SAMPLE_WAYSTONE_ZH)
    assert sceptre and helm and ws

    # GGG 官方繁中 '#' 模板對真實裝備剪貼簿文字的比對
    c_spirit = ModCondition(pattern="增加#%精魂", min_value=35.0, kind="prefix")
    c_ally = ModCondition(
        pattern="增加#%處於你存在範圍中的友方所造成的傷害", min_value=50.0, kind="prefix"
    )
    c_mana = ModCondition(pattern="+#最大魔力", min_value=30.0)
    c_gem = ModCondition(pattern="全部技能寶石等級 +#", min_value=1.0)

    assert any(c_spirit.matches(m) for m in sceptre.mods)
    assert any(c_ally.matches(m) for m in sceptre.mods)
    assert any(c_mana.matches(m) for m in sceptre.mods)
    assert any(c_gem.matches(m) for m in helm.mods)

    # 門檻未達時不應命中
    c_spirit_high = ModCondition(pattern="增加#%精魂", min_value=50.0, kind="prefix")
    assert not any(c_spirit_high.matches(m) for m in sceptre.mods)

    # 換界石危險詞使用官方 '#' 模板應可精準判為 danger
    cfg_ws = WaystoneBotConfig(
        min_tier=15,
        danger_mods=("玩家有#%更少冷卻時間恢復率",),
    )
    cat, reason = classify_waystone(ws, cfg_ws)
    assert cat == "danger" and "冷卻時間恢復率" in reason


def test_poe2_mod_database_cache_and_multi_keyword_search(tmp_path: Path) -> None:
    cache = tmp_path / "mods.json"
    db = Poe2ModDatabase(cache_path=cache)
    db._entries = [
        ModEntry("e1", "增加#%精魂", "explicit", "隨機屬性", False),
        ModEntry("e2", "增加#%處於你存在範圍中的友方所造成的傷害", "explicit", "隨機屬性", False),
        ModEntry("e3", "玩家有#%更少冷卻時間恢復率", "explicit", "隨機屬性", True),
        ModEntry("i1", "+#最大生命", "implicit", "基底詞綴", False),
    ]
    db.updated_at = 123456.0
    db.save_cache()

    db2 = Poe2ModDatabase(cache_path=cache)
    assert db2.load_cache() is True
    assert db2.count == 4
    # 空白分隔多關鍵字搜尋
    hits = db2.search("友方 傷害", group="explicit")
    assert [h.text for h in hits] == ["增加#%處於你存在範圍中的友方所造成的傷害"]
    # 僅換界石詞綴過濾
    ws_hits = db2.search("", group="all", waystone_only=True)
    assert [h.text for h in ws_hits] == ["玩家有#%更少冷卻時間恢復率"]
    # 基底詞綴分類過濾
    imp_hits = db2.search("生命", group="implicit")
    assert [h.text for h in imp_hits] == ["+#最大生命"]
