"""倉庫清點與分類（StashSorterBot + StashSorterPage）單元測試。"""

from __future__ import annotations

import numpy as np

from automation.stash_sorter_bot import (
    StashSorterBot,
    StashSorterConfig,
    StashSortRule,
    default_plan_a_rules,
    parse_socket_count,
)
from core.grid_layout import (
    INVENTORY_GRID_1080,
    STASH_24X24_1080,
    STASH_DROPDOWN_TABS_1080,
    scale_grid_to_screen,
)
from core.item_parser import parse_poe2_item

SAMPLE_WHITE_HEAVY_BELT = """物品種類: 腰帶
稀有度: 中
重革腰帶
--------
物品等級: 80
"""

SAMPLE_HIGH_ARMOUR = """物品種類: 胸甲
稀有度: 稀有
靈魂 戰服
冠軍胸甲
--------
品質: +20% (augmented)
插槽: S S
--------
物品等級: 81
--------
{ 前綴 "強韌的"(階層：2) }
+95 最大生命
"""

SAMPLE_JEWEL = """物品種類: 珠寶
稀有度: 魔法
經典的雪息之藍寶石
--------
物品等級: 58
--------
{ 前綴 "經典的"(階層：1) }
增加 10% 法術傷害
"""

SAMPLE_MID_RING = """物品種類: 戒指
稀有度: 稀有
迷途 寶戒
三相戒指
--------
物品等級: 72
--------
{ 前綴 "強韌的"(階層：3) }
+50 最大生命
"""

SAMPLE_LOW_GLOVES = """物品種類: 手套
稀有度: 稀有
魔像 加護
鉚接長手套
--------
物品等級: 22
--------
{ 前綴 "幼龍之"(階層：1) }
+12 最大生命
"""

SAMPLE_THIN_QSTAFF = """物品種類: 細杖
稀有度: 魔法
電極的吸血鬼之亙古細杖
--------
物品等級: 79
--------
{ 前綴 "電極的"(階層：2) }
附加 10 至 40 閃電傷害
"""


def test_parse_zh_tw_normal_rarity_zhong_and_sockets() -> None:
    belt = parse_poe2_item(SAMPLE_WHITE_HEAVY_BELT)
    assert belt is not None
    assert belt.rarity == "normal"
    assert belt.item_class == "腰帶"
    assert belt.item_level == 80

    armour = parse_poe2_item(SAMPLE_HIGH_ARMOUR)
    assert armour is not None
    assert armour.quality == 20
    assert parse_socket_count(SAMPLE_HIGH_ARMOUR) == 2


def test_plan_a_classification_routes_to_temp3_through_temp6() -> None:
    bot = StashSorterBot(config=StashSorterConfig(rules=default_plan_a_rules()))

    def _route(raw: str) -> str:
        it = parse_poe2_item(raw)
        assert it is not None
        _, tab, _, _, _, _ = bot.classify_item(it, sockets=parse_socket_count(raw))
        return tab

    assert _route(SAMPLE_WHITE_HEAVY_BELT) == "temp3"
    assert _route(SAMPLE_HIGH_ARMOUR) == "temp3"
    assert _route(SAMPLE_JEWEL) == "temp4"
    assert _route(SAMPLE_MID_RING) == "temp5"
    assert _route(SAMPLE_LOW_GLOVES) == "temp6"


def test_stash_sorter_rule_roundtrip_and_filters() -> None:
    r = StashSortRule(
        name="高價雙洞",
        target_tab="temp7",
        min_sockets=2,
        min_quality=20,
        corrupted_filter="only_uncorrupted",
        ignore_affinity=False,
    )
    r2 = StashSortRule.from_dict(r.to_dict())
    assert r2 == r
    arm = parse_poe2_item(SAMPLE_HIGH_ARMOUR)
    assert arm is not None
    assert r2.matches(arm, sockets=2) is True
    assert r2.matches(arm, sockets=1) is False


def _paint_synthetic_stash_chrome(
    frame: np.ndarray, *, active_tab: str | None = "temp1", dropdown_open: bool = True
) -> None:
    """在 1920×1080 合成截圖繪製 POE2 倉庫／背包金色標題列與右側釘選分頁高亮列。"""
    # 金色標題 (BGR: 65, 160, 210 -> HSV H≈20, S≈176, V≈210)
    frame[42:78, 200:460] = (65, 160, 210)
    frame[42:78, 1440:1720] = (65, 160, 210)
    if dropdown_open:
        # 橄欖綠分頁底色 (BGR: 24, 52, 50 -> HSV H≈33, S≈137, V≈52)
        frame[95:560, 790:852] = (24, 52, 50)
        if active_tab and active_tab in STASH_DROPDOWN_TABS_1080:
            _, ay = STASH_DROPDOWN_TABS_1080[active_tab]
            # 高亮選中頁（亮度 +22）
            frame[ay - 6 : ay + 7, 790:852] = (46, 78, 76)


def test_stash_sorter_batched_moves_protect_inventory_and_dedup_thin_weapons(
    monkeypatch, tmp_path
) -> None:
    """驗證同目標分頁批次搬運：保護背包第 0 欄、薄武器去重、前置/後置查驗與倉存同步。"""
    from automation import stash_sorter_bot as ss_mod
    from core.stash_catalog import StashCatalog

    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    monkeypatch.setattr(ss_mod, "resolve_capture_rect", lambda *_a, **_k: rect)
    g_stash = scale_grid_to_screen(STASH_24X24_1080, rect)
    g_inv = scale_grid_to_screen(INVENTORY_GRID_1080, rect)

    # 狀態機：Temp1 有白腰帶(temp3)、薄細杖佔兩格(13,1)&(12,3)(temp3)、兩顆同名 1×1 珠寶(5,5)&(5,6)(temp4，絕不可去重)、戒指(temp5)、低等手套(temp6)
    # 背包第 0 欄 (0,0)..(0,4) 預先放滿玩家常用通貨（必須受保護不被點擊！）
    protected_cells = {(0, r) for r in range(5)}
    state = {
        "current_tab": "temp1",
        "tabs": {
            "temp1": {
                (0, 0): SAMPLE_WHITE_HEAVY_BELT,
                (13, 1): SAMPLE_THIN_QSTAFF,
                (12, 3): SAMPLE_THIN_QSTAFF,  # 同件薄武器殘留格，應被鄰近指紋去重
                (5, 5): SAMPLE_JEWEL,
                (5, 6): SAMPLE_JEWEL,  # 兩顆相鄰同名 1×1 珠寶，皆為獨立物品不可去重！
                (6, 6): SAMPLE_MID_RING,
                (8, 8): SAMPLE_LOW_GLOVES,
            },
            "temp3": {},
            "temp4": {},
            "temp5": {},
            "temp6": {},
        },
        "inv": {c: "PROTECTED_CURRENCY" for c in protected_cells},
    }
    clicks_log: list[tuple[int, int, bool, bool]] = []

    def _paint_frame(_rect) -> np.ndarray:
        frame = np.full((1080, 1920, 3), 12, dtype=np.uint8)
        _paint_synthetic_stash_chrome(frame, active_tab=state["current_tab"], dropdown_open=True)
        cur_tab_items = state["tabs"][state["current_tab"]]
        for c, r in cur_tab_items:
            x1, y1, x2, y2 = g_stash.cell_box(c, r)
            frame[y1 + 4 : y2 - 4, x1 + 4 : x2 - 4] = (190, 165, 95)
        for c, r in state["inv"]:
            x1, y1, x2, y2 = g_inv.cell_box(c, r)
            frame[y1 + 6 : y2 - 6, x1 + 6 : x2 - 6] = (200, 180, 120)
        return frame

    def _find_free_inv_cell() -> tuple[int, int]:
        for col in range(1, 12):
            for row in range(5):
                if (col, row) not in state["inv"]:
                    return (col, row)
        raise RuntimeError("inv full")

    class _StubMK:
        def reset_session(self) -> None:
            pass

        def check_safety(self) -> None:
            pass

        def sleep_jitter(self, _sec: float, **_kw) -> None:
            pass

        def move_to(self, x: int, y: int, **_kw) -> tuple[int, int]:
            return (x, y)

        def copy_item_at(self, x: int, y: int, **_kw):
            cur_tab_items = state["tabs"][state["current_tab"]]
            for (c, r), txt in cur_tab_items.items():
                cx, cy = g_stash.cell_center(c, r)
                if abs(cx - x) <= 6 and abs(cy - y) <= 6:
                    return txt
            return None

        def click(
            self,
            x: int,
            y: int,
            *,
            button: str = "left",
            ctrl: bool = False,
            shift: bool = False,
            **_kw,
        ) -> None:
            clicks_log.append((x, y, ctrl, shift))
            # 1. 點擊右側分頁清單切換頁籤
            if not ctrl:
                for tk, (tx, ty) in STASH_DROPDOWN_TABS_1080.items():
                    if abs(tx - x) <= 8 and abs(ty - y) <= 8:
                        state["current_tab"] = tk
                        return
                return
            # 2. Ctrl+左鍵從來源頁拿進背包
            if state["current_tab"] == "temp1" and x < 700:
                t1 = state["tabs"]["temp1"]
                for (c, r) in list(t1.keys()):
                    cx, cy = g_stash.cell_center(c, r)
                    if abs(cx - x) <= 6 and abs(cy - y) <= 6:
                        txt = t1.pop((c, r))
                        # 若為 2×4 薄細杖，同步移除其另一佔格
                        if txt == SAMPLE_THIN_QSTAFF:
                            t1.pop((12, 3), None)
                            t1.pop((13, 1), None)
                        state["inv"][_find_free_inv_cell()] = txt
                        return
            # 3. Ctrl+Shift+左鍵從背包存入目標頁
            if x >= 1200:
                for (c, r) in list(state["inv"].keys()):
                    cx, cy = g_inv.cell_center(c, r)
                    if abs(cx - x) <= 8 and abs(cy - y) <= 8:
                        assert (c, r) not in protected_cells, "絕不可點擊受保護的背包第 0 欄通貨！"
                        assert shift is True, "預設應使用 Ctrl+Shift 強制放進目標頁！"
                        txt = state["inv"].pop((c, r))
                        dst = state["tabs"][state["current_tab"]]
                        dst[(len(dst), 0)] = txt
                        return

    cfg = StashSorterConfig(
        source_tab="temp1",
        source_grid_key="stash_24x24",
        dry_run=False,
        use_ocr_tabs=False,
        enable_health_check=True,
        rules=default_plan_a_rules(),
    )
    catalog = StashCatalog(path=tmp_path / "stash_catalog.json")
    bot = StashSorterBot(
        config=cfg,
        catalog=catalog,
        grab_frame_fn=_paint_frame,
        mk_controller=_StubMK(),  # type: ignore[arg-type]
    )
    rep = bot.run()

    assert rep.aborted_reason == ""
    assert rep.pre_health is not None and rep.pre_health.ok is True
    assert rep.pre_health.active_tab == "temp1"
    assert rep.post_audit is not None and rep.post_audit.ok is True
    assert rep.post_audit.protected_intact is True
    assert rep.post_audit.leftover_inv_cells == 0
    # 7 個格子經薄細杖鄰近去重後應為 6 件獨立物品（含 2 顆相鄰同名 1×1 珠寶）全部搬完
    assert rep.items_found == 6
    assert rep.items_moved == 6
    assert rep.items_failed == 0
    assert len(state["tabs"]["temp3"]) == 2  # 白腰帶 + ilvl79 細杖
    assert len(state["tabs"]["temp4"]) == 2  # 2 顆 1×1 珠寶皆保留不誤去重
    assert len(state["tabs"]["temp5"]) == 1  # ilvl72 戒指
    assert len(state["tabs"]["temp6"]) == 1  # ilvl22 手套
    # 背包第 0 欄通貨完好無損
    assert set(state["inv"].keys()) == protected_cells
    # 驗證倉存總覽已自動同步落盤
    reloaded = StashCatalog(path=tmp_path / "stash_catalog.json")
    assert reloaded.load() == 6
    assert reloaded.tab_counts() == {"temp3": 2, "temp4": 2, "temp5": 1, "temp6": 1}


def test_stash_sorter_page_renders_and_formats_output(tmp_path) -> None:
    from PySide6.QtWidgets import QApplication
    from core.profile_manager import ProfileManager
    from core.stash_catalog import CatalogEntry, StashCatalog
    from ui.qt_utils import MainThreadDispatcher
    from ui.stash_sorter_page import StashSorterPage

    app = QApplication.instance() or QApplication([])
    pm = ProfileManager(path=tmp_path / "profiles.json")
    pm.load()
    cat = StashCatalog(path=tmp_path / "stash_catalog.json")
    cat.replace_tab_entries(
        "temp3",
        [
            CatalogEntry(
                tab="temp3",
                col=0,
                row=0,
                item_class="腰帶",
                rarity="normal",
                name="重革腰帶",
                base_type="重革腰帶",
                display_title="重革腰帶",
                item_level=80,
                mods=[],
            )
        ],
    )
    cat.replace_tab_entries(
        "temp5",
        [
            CatalogEntry(
                tab="temp5",
                col=1,
                row=2,
                item_class="戒指",
                rarity="rare",
                name="迷途 寶戒",
                base_type="三相戒指",
                display_title="迷途 寶戒 · 三相戒指",
                item_level=72,
                mods=["+50 最大生命", "+32% 火焰抗性"],
                price_ex=15.0,
            )
        ],
    )
    page = StashSorterPage(
        profile_manager=pm, dispatcher=MainThreadDispatcher(), catalog=cat
    )
    assert page._tabs.count() == 2
    assert len(page._rules) == 5  # 預設載入方案 A 五條規則
    page._on_bot_status("測試清點完成")
    out = page.format_output_list()
    assert "測試清點完成" in out
    assert page._human_mode_cb.isChecked() is True
    assert page._verify_cb.isChecked() is True
    assert page._health_cb.isChecked() is True
    assert page._ocr_cb.isChecked() is True
    assert page._cat_table.rowCount() == 2
    # 驗證倉存總覽關鍵字即時篩選詞綴
    page._cat_kw_edit.setText("火焰抗性")
    assert page._cat_table.rowCount() == 1
    page._reset_catalog_filters()
    assert page._cat_table.rowCount() == 2
    page.shutdown_hotkeys()
    app.processEvents()


def test_human_bezier_mouse_path_is_curved_and_reaches_exact_target() -> None:
    from core.mk_automation import generate_human_bezier_path

    pts = generate_human_bezier_path((100, 200), (1400, 750), steps=16, arc_ratio=0.10, overshoot_px=4.0)
    assert len(pts) >= 16
    assert pts[-1] == (1400, 750)
    # 驗證軌跡有自然弧度偏離（非死板直線）：檢查中點距起終點連線垂直距離 > 15px
    mid = pts[len(pts) // 2]
    dx, dy = 1300.0, 550.0
    line_dist = abs(dy * (mid[0] - 100) - dx * (mid[1] - 200)) / ((dx * dx + dy * dy) ** 0.5)
    assert line_dist > 15.0


def test_poe2_2d_inventory_placement_prediction_and_last_cell() -> None:
    from automation.stash_sorter_bot import predict_batch_placements, predict_poe2_placement

    # 模擬玩家第 0 欄 5 格通貨已佔滿
    protected = {(0, r) for r in range(5)}

    # 第 1 件 2×4 十字弓 → 應落於 (1, 0)
    assert predict_poe2_placement(protected, 12, 5, 2, 4) == (1, 0)

    # 連續模擬：2×4 十字弓 + 1×1 戒指 + 2×3 塔盾
    anchors, final_occ, last_cell = predict_batch_placements(
        protected, 12, 5, [(2, 4), (1, 1), (2, 3)]
    )
    assert anchors == [(1, 0), (1, 4), (3, 0)]
    assert last_cell == (4, 2)  # 最後一件 2×3 塔盾的右下末格
    assert len(final_occ - protected) == (8 + 1 + 6)

    # 背包滿格時應回傳 None（不盲點）
    almost_full = {(c, r) for c in range(11) for r in range(5)}
    assert predict_poe2_placement(almost_full, 12, 5, 2, 4) is None
    assert predict_poe2_placement(almost_full, 12, 5, 1, 2) == (11, 0)


def test_tab_switch_closed_loop_retries_when_first_click_dropped(monkeypatch) -> None:
    """若切分頁第一次點擊被遊戲吞掉（畫面無變化），應自動偵測並補點一次確認切成功。"""
    from automation import stash_sorter_bot as ss_mod

    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    monkeypatch.setattr(ss_mod, "resolve_capture_rect", lambda *_a, **_k: rect)
    g_stash = scale_grid_to_screen(STASH_24X24_1080, rect)

    tab_clicks = [0]
    current_tab = ["temp1"]

    def _grab(_rect):
        frame = np.full((1080, 1920, 3), 14, dtype=np.uint8)
        if current_tab[0] == "temp3":
            # 切到 temp3 後畫面呈現不同亮塊供 diff 驗證
            frame[130:300, 30:200] = (90, 140, 210)
        return frame

    class _FlakyTabMK:
        def reset_session(self) -> None:
            pass

        def check_safety(self) -> None:
            pass

        def sleep_jitter(self, _sec: float, **_kw) -> None:
            pass

        def move_to(self, x: int, y: int, **_kw) -> tuple[int, int]:
            return (x, y)

        def click(self, _x: int, _y: int, **_kw) -> None:
            tab_clicks[0] += 1
            # 第 1 次點擊故意被吞掉，第 2 次補點才成功切換到 temp3
            if tab_clicks[0] >= 2:
                current_tab[0] = "temp3"

    bot = StashSorterBot(
        config=StashSorterConfig(human_mode=False, verify_placements=True),
        grab_frame_fn=_grab,
        mk_controller=_FlakyTabMK(),  # type: ignore[arg-type]
    )
    bot._active_tab_key = "temp1"
    ok = bot._switch_to_tab("temp3", rect, src_grid=g_stash, frame_origin=(0, 0))
    assert ok is True
    assert tab_clicks[0] == 2
    assert current_tab[0] == "temp3"


def test_stash_vision_health_check_and_ocr_tab_parsing() -> None:
    from core.stash_vision import (
        audit_post_run,
        detect_active_dropdown_tab,
        inspect_stash_state,
        normalize_ocr_tab_key,
        parse_ocr_tab_lines,
    )

    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}

    # 1. 空黑畫面（未開倉庫／背包）應回傳不通過
    blank = np.full((1080, 1920, 3), 15, dtype=np.uint8)
    bad = inspect_stash_state(blank, rect, run_ocr=False)
    assert bad.stash_open is False
    assert bad.inventory_open is False
    assert bad.ok is False

    # 2. 合成開啟倉庫＋背包＋釘選清單，高亮 temp4 應精準偵測
    good_f = np.full((1080, 1920, 3), 12, dtype=np.uint8)
    _paint_synthetic_stash_chrome(good_f, active_tab="temp4", dropdown_open=True)
    rep = inspect_stash_state(good_f, rect, run_ocr=False)
    assert rep.ok is True
    assert rep.dropdown_open is True
    assert rep.active_tab == "temp4"
    assert detect_active_dropdown_tab(good_f, STASH_DROPDOWN_TABS_1080, rect) == "temp4"

    # 3. OCR 文字正規化與座標換算（涵蓋中英夾雜空白）
    assert normalize_ocr_tab_key("通 貨 Currency") == "currency"
    assert normalize_ocr_tab_key("TempI") == "temp1"
    assert normalize_ocr_tab_key("Tem p4") == "temp4"
    assert normalize_ocr_tab_key("地 圖") == "waystone_map"
    assert normalize_ocr_tab_key("WaySton es") == "waystone_folder"
    tabs, raw_rows = parse_ocr_tab_lines(
        [
            {"text": "通 貨 Currency", "y": 32.0},
            {"text": "Temp1", "y": 81.0},
            {"text": "Tem p4", "y": 223.5},
            {"text": "祭 祀", "y": 643.5},
        ],
        crop_y0_1080=90.0,
        upscale=2.0,
    )
    assert tabs["currency"] == (760, 106)
    assert tabs["temp1"] == (760, 130)
    assert tabs["temp4"] == (760, 202)
    assert tabs["ritual"] == (760, 412)
    assert len(raw_rows) == 4

    # 4. 後置查驗：保護格完整且背包無殘留 → ok；保護格少格或有殘留 → 警示
    prot = {(0, 0), (0, 1)}
    ok_audit = audit_post_run(
        pre_source_cells=50,
        post_report=rep,
        expected_tab="temp4",
        protected_inv=prot,
        post_inv_cells=set(prot),
        items_moved=10,
        items_failed=0,
    )
    assert ok_audit.ok is True
    bad_audit = audit_post_run(
        pre_source_cells=50,
        post_report=rep,
        expected_tab="temp1",
        protected_inv=prot,
        post_inv_cells={(0, 0), (3, 3)},
        items_moved=10,
        items_failed=0,
    )
    assert bad_audit.ok is False
    assert bad_audit.protected_intact is False
    assert bad_audit.leftover_inv_cells == 1


def test_preflight_health_check_aborts_before_any_click_when_stash_closed(monkeypatch) -> None:
    from automation import stash_sorter_bot as ss_mod

    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    monkeypatch.setattr(ss_mod, "resolve_capture_rect", lambda *_a, **_k: rect)
    clicked = [False]

    class _NoClickMK:
        def reset_session(self) -> None:
            pass

        def check_safety(self) -> None:
            pass

        def sleep_jitter(self, _sec: float, **_kw) -> None:
            pass

        def move_to(self, x: int, y: int, **_kw) -> tuple[int, int]:
            return (x, y)

        def click(self, *_a, **_kw) -> None:
            clicked[0] = True

    bot = StashSorterBot(
        config=StashSorterConfig(dry_run=False, enable_health_check=True, use_ocr_tabs=False),
        grab_frame_fn=lambda _r: np.full((1080, 1920, 3), 20, dtype=np.uint8),
        mk_controller=_NoClickMK(),  # type: ignore[arg-type]
    )
    rep = bot.run()
    assert "前置健檢未通過" in rep.aborted_reason
    assert clicked[0] is False


def test_stash_catalog_multifilter_query_and_markdown_export(tmp_path) -> None:
    from core.stash_catalog import CatalogEntry, StashCatalog, classify_item_group

    assert classify_item_group("戒指") == "飾品"
    assert classify_item_group("珠寶") == "珠寶"
    assert classify_item_group("胸甲") == "防具"
    assert classify_item_group("權杖") == "武器"
    assert classify_item_group("換界石") == "通貨／地圖"
    assert classify_item_group("神秘物") == "其他"

    cat = StashCatalog(path=tmp_path / "cat.json")
    cat.replace_tab_entries(
        "temp3",
        [
            CatalogEntry(
                tab="temp3",
                col=0,
                row=0,
                item_class="權杖",
                rarity="rare",
                name="嵌合 靈曲",
                base_type="魔道權杖",
                display_title="嵌合 靈曲 · 魔道權杖",
                item_level=81,
                quality=12,
                mods=["增加41%精魂", "友方增加19%暴擊傷害加成"],
                price_ex=45.0,
            ),
            CatalogEntry(
                tab="temp3",
                col=2,
                row=0,
                item_class="腰帶",
                rarity="normal",
                name="重革腰帶",
                base_type="重革腰帶",
                display_title="重革腰帶",
                item_level=80,
                mods=[],
                price_ex=2.0,
            ),
        ],
    )
    cat.replace_tab_entries(
        "temp4",
        [
            CatalogEntry(
                tab="temp4",
                col=0,
                row=0,
                item_class="珠寶",
                rarity="magic",
                name="經典藍寶石",
                base_type="藍寶石",
                display_title="經典藍寶石",
                item_level=58,
                mods=["增加 10% 法術傷害"],
                price_ex=0.5,
            )
        ],
    )

    assert len(cat.query(keyword="精魂 暴擊")) == 1
    assert len(cat.query(group="珠寶")) == 1
    assert len(cat.query(tab="temp3", rarity="normal")) == 1
    assert len(cat.query(min_ilvl=80, min_price_ex=10.0)) == 1
    md = cat.export_markdown(cat.query())
    assert "嵌合 靈曲 · 魔道權杖" in md
    assert "增加41%精魂" in md


def test_tunable_plan_a_params_white_ilvl_81_does_not_leak_to_high_ilvl_or_jewelry() -> None:
    """白底設 ilvl≥81 時，ilvl80 白重革腰帶不該誤進高物等(79)或飾品(65)，必須掉入回收頁 temp6。"""
    from automation.stash_sorter_bot import PlanAParams, build_plan_a_rules

    params = PlanAParams(
        white_min_ilvl=81,
        white_base_keywords=["重革腰帶"],
        high_ilvl_threshold=79,
        jewelry_min_ilvl=65,
        high_value_ex=25.0,
    )
    assert PlanAParams.from_dict(params.to_dict()) == params

    rules = build_plan_a_rules(params)
    bot = StashSorterBot(config=StashSorterConfig(rules=rules))

    belt_80 = parse_poe2_item(SAMPLE_WHITE_HEAVY_BELT)
    assert belt_80 is not None
    # ilvl 80 白腰帶 < 81 → 不可被 high_ilvl(79) 或 jewelry(65) 誤收，應進 temp6
    assert bot.classify_item(belt_80)[1] == "temp6"

    belt_81 = parse_poe2_item(SAMPLE_WHITE_HEAVY_BELT.replace("物品等級: 80", "物品等級: 81"))
    assert belt_81 is not None
    assert bot.classify_item(belt_81)[1] == "temp3"

    # 其他白底（即使 ilvl 82，但基底非重革腰帶）→ 應進 temp6
    other_white_82 = parse_poe2_item(
        "物品種類: 胸甲\n稀有度: 中\n冠軍胸甲\n--------\n物品等級: 82\n"
    )
    assert other_white_82 is not None
    assert bot.classify_item(other_white_82)[1] == "temp6"

    # 稀有 ilvl 81 胸甲 → 正常進 temp3
    rare_81 = parse_poe2_item(SAMPLE_HIGH_ARMOUR)
    assert rare_81 is not None
    assert bot.classify_item(rare_81)[1] == "temp3"


def test_stash_picker_bot_fast_path_and_fallback_scan_syncs_catalog(
    monkeypatch, tmp_path
) -> None:
    """驗證反向挑貨：快速定位 (0,0) + 歸檔無座標 (-1,-1) 智慧補掃 + 自動從倉存清單移除。"""
    from automation import stash_picker_bot as sp_mod
    from automation.stash_picker_bot import StashPickerBot, StashPickerConfig
    from core.stash_catalog import CatalogEntry, StashCatalog

    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    monkeypatch.setattr(sp_mod, "resolve_capture_rect", lambda *_a, **_k: rect)
    g_stash = scale_grid_to_screen(STASH_24X24_1080, rect)
    g_inv = scale_grid_to_screen(INVENTORY_GRID_1080, rect)

    p_belt = parse_poe2_item(SAMPLE_WHITE_HEAVY_BELT)
    p_ring = parse_poe2_item(SAMPLE_MID_RING)
    assert p_belt is not None and p_ring is not None

    state = {
        "current_tab": "temp1",
        "tabs": {
            "temp1": {},
            "temp3": {(0, 0): SAMPLE_WHITE_HEAVY_BELT},
            "temp5": {(7, 4): SAMPLE_MID_RING},
        },
        "inv": {(0, 0): "CURRENCY"},
    }

    def _grab(_rect) -> np.ndarray:
        frame = np.full((1080, 1920, 3), 12, dtype=np.uint8)
        _paint_synthetic_stash_chrome(frame, active_tab=state["current_tab"], dropdown_open=True)
        for c, r in state["tabs"][state["current_tab"]]:
            x1, y1, x2, y2 = g_stash.cell_box(c, r)
            frame[y1 + 4 : y2 - 4, x1 + 4 : x2 - 4] = (195, 170, 100)
        for c, r in state["inv"]:
            x1, y1, x2, y2 = g_inv.cell_box(c, r)
            frame[y1 + 6 : y2 - 6, x1 + 6 : x2 - 6] = (200, 180, 120)
        return frame

    class _PickerMK:
        def reset_session(self) -> None:
            pass

        def check_safety(self) -> None:
            pass

        def sleep_jitter(self, _s: float, **_kw) -> None:
            pass

        def move_to(self, x: int, y: int, **_kw) -> tuple[int, int]:
            return (x, y)

        def copy_item_at(self, x: int, y: int, **_kw):
            for (c, r), raw in state["tabs"][state["current_tab"]].items():
                cx, cy = g_stash.cell_center(c, r)
                if abs(cx - x) <= 6 and abs(cy - y) <= 6:
                    return raw
            return None

        def click(self, x: int, y: int, *, ctrl: bool = False, **_kw) -> None:
            if not ctrl:
                for tk, (tx, ty) in STASH_DROPDOWN_TABS_1080.items():
                    if abs(tx - x) <= 8 and abs(ty - y) <= 8:
                        state["current_tab"] = tk
                        return
                return
            tab_map = state["tabs"][state["current_tab"]]
            for (c, r) in list(tab_map.keys()):
                cx, cy = g_stash.cell_center(c, r)
                if abs(cx - x) <= 6 and abs(cy - y) <= 6:
                    txt = tab_map.pop((c, r))
                    # 放入背包空格
                    for ic in range(1, 12):
                        for ir in range(5):
                            if (ic, ir) not in state["inv"]:
                                state["inv"][(ic, ir)] = txt
                                return

    cat = StashCatalog(path=tmp_path / "cat.json")
    e_belt = CatalogEntry(
        tab="temp3",
        col=0,
        row=0,
        item_class=p_belt.item_class,
        rarity=p_belt.rarity,
        name=p_belt.name,
        base_type=p_belt.base_type,
        display_title=p_belt.display_title,
        item_level=int(p_belt.item_level or 0),
        fingerprint=p_belt.fingerprint,
    )
    # 模擬剛搬運歸檔、尚未重掃的條目 (col=-1, row=-1) → 必須觸發智慧補掃找到 (7, 4)！
    e_ring = CatalogEntry(
        tab="temp5",
        col=-1,
        row=-1,
        item_class=p_ring.item_class,
        rarity=p_ring.rarity,
        name=p_ring.name,
        base_type=p_ring.base_type,
        display_title=p_ring.display_title,
        item_level=int(p_ring.item_level or 0),
        mods=[m.text for m in p_ring.mods],
        fingerprint=p_ring.fingerprint,
    )
    cat.replace_tab_entries("temp3", [e_belt])
    cat.replace_tab_entries("temp5", [e_ring])

    bot = StashPickerBot(
        config=StashPickerConfig(dry_run=False, use_ocr_tabs=False, enable_health_check=True),
        targets=[e_belt, e_ring],
        catalog=cat,
        grab_frame_fn=_grab,
        mk_controller=_PickerMK(),  # type: ignore[arg-type]
    )
    rep = bot.run()
    assert rep.aborted_reason == ""
    assert rep.picked == 2
    assert rep.not_found == 0
    assert len(state["tabs"]["temp3"]) == 0
    assert len(state["tabs"]["temp5"]) == 0
    assert len(state["inv"]) == 3  # 原本 1 格 + 取出 2 件
    # 倉存清單已自動移除這 2 件
    reloaded = StashCatalog(path=tmp_path / "cat.json")
    assert reloaded.load() == 0


def test_stash_sorter_page_tunable_params_and_catalog_checkbox_selection(tmp_path) -> None:
    from PySide6.QtWidgets import QApplication
    from core.profile_manager import ProfileManager
    from core.stash_catalog import CatalogEntry, StashCatalog
    from ui.qt_utils import MainThreadDispatcher
    from ui.stash_sorter_page import StashSorterPage

    app = QApplication.instance() or QApplication([])
    pm = ProfileManager(path=tmp_path / "profiles.json")
    pm.load()
    cat = StashCatalog(path=tmp_path / "cat.json")
    cat.replace_tab_entries(
        "temp5",
        [
            CatalogEntry(
                tab="temp5",
                col=2,
                row=3,
                item_class="戒指",
                rarity="rare",
                name="測試戒",
                base_type="三相戒指",
                display_title="測試戒 · 三相戒指",
                item_level=78,
                mods=["+40% 冰冷抗性"],
            )
        ],
    )
    page = StashSorterPage(profile_manager=pm, dispatcher=MainThreadDispatcher(), catalog=cat)

    # 測試快速調參：白底改為 ilvl 81 並套用
    page._p_white_ilvl.setValue(81)
    page._p_white_kw.setText("重革腰帶, 三相戒指")
    page._apply_plan_a_params()
    assert any(r.rarities == ["normal"] and r.min_ilvl == 81 for r in page._rules)
    page.reload_ui_from_profile()
    assert page._p_white_ilvl.value() == 81

    # 測試倉存檢索勾選反向挑貨清單
    page._select_all_catalog_filtered()
    assert len(page._collect_pick_targets()) == 1
    assert "(1)" in page._pick_btn.text()
    page._clear_catalog_selection()
    assert "(0)" in page._pick_btn.text()
    page.shutdown_hotkeys()
    app.processEvents()
