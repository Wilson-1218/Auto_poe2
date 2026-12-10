"""v3.0 鍵鼠自動化共用底層（物品解析器／規則引擎／全解析度網格／三重安全閥）單元測試。"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from core.grid_layout import (
    INVENTORY_GRID_1080,
    RITUAL_DEFER_BTN_1080,
    RITUAL_GRID_1080,
    RITUAL_REROLL_BTN_1080,
    GridRect,
    detect_occupied_cells,
    scale_grid_to_screen,
    scale_point_to_screen,
)
from core.item_parser import (
    evaluate_item_rules,
    load_rules_from_json,
    parse_poe2_item,
)
from core.mk_automation import MKAutomationController, SafetyAbortError
from vision.follow_types import cv_imread

ROOT = Path(__file__).resolve().parent.parent

# ── 真實 POE2 繁中 Ctrl+Alt+C 樣本 ────────────────────────────────────────

SAMPLE_WAYSTONE_ZH = """\
物品種類: 換界石
稀有度: 稀有
刺骨 遺地
換界石（階級 15）
--------
可用的復活數: 0 (augmented)
物品稀有度: +12% (augmented)
怪群大小: +31% (augmented)
怪物效能: +15% (augmented)
換界石掉落機率: +95% (augmented)
--------
物品等級: 81
--------
{ 前綴 "短暫的"(階層：1) }
怪物增加11(10-15)%攻擊、施放、移動速度
{ 前綴 "雷霆的"(階層：1) }
怪物造成等同於傷害15(15-19)%的額外閃電傷害
{ 前綴 "猛毒的"(階層：1) }
怪物有31(27-33)%機率在擊中時造成中毒
{ 後綴 "疲勞之"(階層：1) }
玩家有28(30-25)%更少冷卻時間恢復率
{ 後綴 "乾旱之"(階層：1) }
減少30(35-30)%玩家獲得的藥劑充能
{ 後綴 "烈火的"(階層：1) }
區域中有多個點燃地面
--------
可用於地圖裝置以進入地圖。每個換界石只能被使用一次。"""

SAMPLE_SCEPTRE_ZH = """\
物品種類: 權杖
稀有度: 稀有
嵌合 靈曲
魔道權杖
--------
品質: +8% (augmented)
精魂: 164 (augmented)
--------
需求: 等級 28, 10 (augmented) 智慧
--------
物品等級: 73
--------
賦予技能: 等級 17 紀律
--------
{ 前綴 "侯爵的"(階層：5) }
增加41(39-44)%精魂
{ 前綴 "煽動"(階層：6) — 傷害 }
增加53(45-54)%處於你存在範圍中的友方所造成的傷害
{ 前綴 "大臣的"(階層：4) }
增加23(23-26)%精魂
+33(29-33)最大魔力
{ 後綴 "九頭蛇之"(階層：6) — 生命 }
處於你存在範圍中的友方每秒回復7.5(6.1-9)生命
{ 後綴 "值得之"(階層：5) }
減少15%能力值需求
{ 後綴 "憤怒之"(階層：5) — 傷害,暴擊 }
處於你存在範圍中的友方增加19(15-19)%暴擊傷害加成"""

SAMPLE_UNIQUE_HELM_ZH = """\
物品種類: 頭部
稀有度: 傳奇
勝者之冠
鍛鐵之冠
--------
品質: +5% (augmented)
護甲值: 27 (augmented)
能量護盾: 14 (augmented)
--------
需求: 等級 5
--------
物品等級: 79
--------
{ 傳奇詞綴 — 寶石 }
全部技能寶石等級+1
{ 傳奇詞綴 — 生命 }
每個被擊殺的敵人，獲得10生命
{ 傳奇詞綴 — 魔力 }
每個被擊殺的敵人，獲得10魔力
{ 傳奇詞綴 — 丟置 }
增加15(10-15)%找到的物品稀有度
--------
在野心的驅使下，屍體如河流無限延伸。"""

SAMPLE_OMEN_ZH = """\
物品種類: 預兆
稀有度: 通貨
右旋提升之兆
--------
堆疊數量: 1 / 10
--------
此物品在你的背包內啟動時，你的下一個
崇高石只會附加後綴
--------
在你的背包內右鍵點擊此物品以將其啟動。此物品會在觸發時被消耗。"""

SAMPLE_WAYSTONE_EN = """\
Item Class: Waystones
Rarity: Rare
Bitter Sanctum
Waystone (Tier 15)
--------
Revives Available: 1 (augmented)
Item Rarity: +24% (augmented)
Monster Pack Size: +35% (augmented)
Waystone Drop Chance: +120% (augmented)
--------
Item Level: 82
--------
{ Prefix Modifier "Fleet" (Tier: 1) }
Monsters have 14(10-15)% increased Attack, Cast and Movement Speed
{ Suffix Modifier "of Venom" (Tier: 1) }
Monsters have 30(25-35)% chance to Poison on Hit"""


def test_parse_real_waystone_zh_and_rules() -> None:
    item = parse_poe2_item(SAMPLE_WAYSTONE_ZH)
    assert item is not None
    assert item.item_class == "換界石"
    assert item.rarity == "rare"
    assert item.waystone_tier == 15
    assert item.item_level == 81
    assert item.revives_available == 0
    assert item.item_rarity_pct == 12.0
    assert item.pack_size_pct == 31.0
    assert item.monster_effectiveness_pct == 15.0
    assert item.waystone_drop_pct == 95.0
    assert item.has_detailed_tiers is True
    assert item.prefix_count == 3 and item.suffix_count == 3
    assert item.open_prefixes == 0 and item.open_suffixes == 0
    assert len(item.mods) == 6
    assert item.mods[0].text == "怪物增加11%攻擊、施放、移動速度"
    assert item.mods[0].values == (11.0,)

    # 套用換界石範本規則：因含「點燃地面」與「更少冷卻時間恢復率」應命中 stash:reject
    ws_rules = load_rules_from_json(ROOT / "config" / "rules" / "sample_waystone_rules.json")
    hit = evaluate_item_rules(item, ws_rules)
    assert hit is not None and hit.action == "stash:reject"


def test_parse_real_sceptre_hybrid_prefix_and_craft_rules() -> None:
    item = parse_poe2_item(SAMPLE_SCEPTRE_ZH)
    assert item is not None
    assert item.item_class == "權杖"
    assert item.name == "嵌合 靈曲"
    assert item.base_type == "魔道權杖"
    assert item.quality == 8
    assert item.item_level == 73
    # 複合前綴「大臣的」佔 1 個前綴但產生 2 條詞綴行 → 3P / 3S、共 7 條詞綴行
    assert item.prefix_count == 3
    assert item.suffix_count == 3
    assert len(item.mods) == 7
    assert item.mods[0].mod_name == "侯爵的" and item.mods[0].tier == 5
    assert item.mods[0].values == (41.0,)
    assert item.mods[1].tags == ("傷害",) and item.mods[1].values == (53.0,)
    assert item.mods[6].tags == ("傷害", "暴擊") and item.mods[6].values == (19.0,)

    # 套用做裝範本規則：精魂 41% (>=35) + 友方傷害 53% (>=45) → 命中 stop_craft
    craft_rules = load_rules_from_json(ROOT / "config" / "rules" / "sample_craft_rules.json")
    hit = evaluate_item_rules(item, craft_rules)
    assert hit is not None and hit.action == "stop_craft"


def test_parse_real_unique_and_omen_with_ritual_rules() -> None:
    helm = parse_poe2_item(SAMPLE_UNIQUE_HELM_ZH)
    assert helm is not None
    assert helm.rarity == "unique"
    assert helm.name == "勝者之冠" and helm.base_type == "鍛鐵之冠"
    assert helm.quality == 5 and helm.item_level == 79
    assert len(helm.mods) == 4
    assert helm.mods[0].kind == "unique" and helm.mods[0].values == (1.0,)

    omen = parse_poe2_item(SAMPLE_OMEN_ZH)
    assert omen is not None
    assert omen.item_class == "預兆" and omen.rarity == "currency"
    assert omen.name == "右旋提升之兆"
    assert omen.stack_size == 1 and omen.stack_max == 10

    ritual_rules = load_rules_from_json(ROOT / "config" / "rules" / "sample_ritual_rules.json")
    assert evaluate_item_rules(omen, ritual_rules) is not None
    assert evaluate_item_rules(omen, ritual_rules).action == "buy_or_defer"  # type: ignore[union-attr]
    # 勝者之冠不在高價清單中 → 不誤買
    assert evaluate_item_rules(helm, ritual_rules) is None


def test_parse_english_waystone_and_safe_farm_rule() -> None:
    item = parse_poe2_item(SAMPLE_WAYSTONE_EN)
    assert item is not None
    assert item.waystone_tier == 15
    assert item.pack_size_pct == 35.0
    assert item.waystone_drop_pct == 120.0
    assert item.prefix_count == 1 and item.suffix_count == 1
    assert item.open_prefixes == 2 and item.open_suffixes == 2

    ws_rules = load_rules_from_json(ROOT / "config" / "rules" / "sample_waystone_rules.json")
    hit = evaluate_item_rules(item, ws_rules)
    assert hit is not None and hit.action == "stash:farm"


def test_grid_scaling_1440p_ultrawide_and_two_corner_calibration() -> None:
    # 21:9 超寬螢幕 (3440x1440) 下：背包右緣維持貼齊螢幕右邊、祭祀左緣依高度縮放
    uw_rect = {"left": 0, "top": 0, "width": 3440, "height": 1440}
    inv_uw = scale_grid_to_screen(INVENTORY_GRID_1080, uw_rect)
    right_margin_1080 = 1920 - (INVENTORY_GRID_1080.left + INVENTORY_GRID_1080.width)
    expected_right = 3440 - right_margin_1080 * (1440 / 1080)
    assert abs((inv_uw.left + inv_uw.width) - expected_right) < 1.0

    # 按鈕縮放至 1440p 副螢幕 (left=1920)
    mon2 = {"left": 1920, "top": 0, "width": 2560, "height": 1440}
    rr = scale_point_to_screen(RITUAL_REROLL_BTN_1080, mon2, anchor="left")
    df = scale_point_to_screen(RITUAL_DEFER_BTN_1080, mon2, anchor="left")
    assert rr == (1920 + round(384 * 4 / 3), round(222 * 4 / 3))
    assert df == (1920 + round(860 * 4 / 3), round(222 * 4 / 3))

    # 兩點校準反推 12×5 背包網格應精確還原每格中心
    g1080 = scale_grid_to_screen(INVENTORY_GRID_1080, {"left": 0, "top": 0, "width": 1920, "height": 1080})
    tl = g1080.cell_center(0, 0)
    br = g1080.cell_center(11, 4)
    rebuilt = GridRect.from_two_corners(tl, br, cols=12, rows=5)
    assert rebuilt.cell_center(0, 0) == tl
    assert rebuilt.cell_center(11, 4) == br
    assert abs(rebuilt.cell_center(6, 2)[0] - g1080.cell_center(6, 2)[0]) <= 1


def test_detect_occupied_cells_on_real_ritual_screenshot() -> None:
    img_path = ROOT / "User_remarks" / "ritual.png"
    if not img_path.is_file():
        pytest.skip("本機參考截圖 User_remarks/ritual.png 不存在（CI 環境略過）")
    frame = cv_imread(img_path)
    assert frame is not None and frame.shape[:2] == (1080, 1920)

    scr = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    ritual_grid = scale_grid_to_screen(RITUAL_GRID_1080, scr)
    inv_grid = scale_grid_to_screen(INVENTORY_GRID_1080, scr)

    ritual_occ = detect_occupied_cells(frame, ritual_grid)
    inv_occ = detect_occupied_cells(frame, inv_grid)
    # 真實截圖中恩賜之物有 3 個 2×2 + 3 個 1×1 + 1 個 2×4 = 23 格佔用
    assert len(ritual_occ) == 23
    assert (0, 0) in ritual_occ and (11, 9) not in ritual_occ
    assert len(inv_occ) >= 34


def test_mk_controller_triple_safety_guards() -> None:
    stop_evt = threading.Event()
    cur_pos = [500, 500]
    in_game = [True]

    bot = MKAutomationController(
        stop_event=stop_evt,
        require_game_focus=True,
        failsafe_move_px=30.0,
        get_cursor_fn=lambda: (cur_pos[0], cur_pos[1]),
        focus_check_fn=lambda _kw: in_game[0],
    )
    bot._expected_pos = (500, 500)
    bot.check_safety()  # 全部正常

    # 1. 手動移動滑鼠 > 30px 立刻中止
    cur_pos[0] = 560
    with pytest.raises(SafetyAbortError, match="滑鼠"):
        bot.check_safety()
    cur_pos[0] = 500

    # 2. 切離 POE2 視窗立刻中止
    in_game[0] = False
    with pytest.raises(SafetyAbortError, match="前景"):
        bot.check_safety()
    in_game[0] = True

    # 3. 觸發 F12 急停旗標立刻中止
    stop_evt.set()
    with pytest.raises(SafetyAbortError, match="緊急停止"):
        bot.check_safety()
