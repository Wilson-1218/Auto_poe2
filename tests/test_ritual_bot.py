"""祭祀快速選貨（線上物價庫＋繁中翻譯＋優先 Defer→最後一頁直買→自動刷新迴圈）單元測試。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from automation.ritual_bot import (
    RitualBot,
    RitualBotConfig,
    evaluate_ritual_item,
    is_defer_mode_active,
    is_reroll_button_available,
)
from core.grid_layout import (
    RITUAL_BOTTOM_BTN_1080,
    RITUAL_DEFER_BTN_1080,
    RITUAL_GRID_1080,
    RITUAL_REROLL_BTN_1080,
    scale_grid_to_screen,
)
from core.item_parser import parse_poe2_item
from core.poe2_price_db import Poe2PriceDatabase, PriceEntry
from tests.test_mk_foundation import ROOT, SAMPLE_OMEN_ZH, SAMPLE_UNIQUE_HELM_ZH
from vision.follow_types import cv_imread


def _make_mock_price_db(tmp_path: Path) -> Poe2PriceDatabase:
    db = Poe2PriceDatabase(cache_path=tmp_path / "price_cache.json")
    db.league = "TestLeague"
    db.available_leagues = ["TestLeague", "Standard"]
    db.divine_in_exalted = 350.0
    db.updated_at = 1_700_000_000.0
    db._zh_to_en = {
        "右旋提升之兆": "Omen of Dextral Exaltation",
        "勝者之冠": "Crown of the Victor",
        "獵首": "Headhunter",
    }
    db._prices = {
        "omen of dextral exaltation": PriceEntry(
            name_en="Omen of Dextral Exaltation",
            category="ritual",
            price_divine=0.143,
            price_exalted=50.0,
        ),
        "crown of the victor": PriceEntry(
            name_en="Crown of the Victor",
            category="armour",
            price_divine=0.0085,
            price_exalted=3.0,
        ),
        "headhunter": PriceEntry(
            name_en="Headhunter",
            category="accessory",
            price_divine=80.0,
            price_exalted=28000.0,
        ),
    }
    return db


def test_price_db_cache_roundtrip_and_zh_lookup(tmp_path: Path) -> None:
    db = _make_mock_price_db(tmp_path)
    db.save_cache()

    db2 = Poe2PriceDatabase(cache_path=tmp_path / "price_cache.json")
    assert db2.load_cache() is True
    assert db2.league == "TestLeague"
    assert db2.divine_in_exalted == 350.0

    omen = parse_poe2_item(SAMPLE_OMEN_ZH)
    helm = parse_poe2_item(SAMPLE_UNIQUE_HELM_ZH)
    assert omen is not None and helm is not None

    p_omen = db2.lookup_item(omen)
    p_helm = db2.lookup_item(helm)
    assert p_omen is not None and p_omen.price_exalted == 50.0
    assert p_helm is not None and p_helm.price_exalted == 3.0

    # 驗證 API 目錄輸出（依 Divine 價高→低）與反向中文化
    catalog = db2.list_catalog_items()
    assert len(catalog) == 3
    assert catalog[0].name_en == "Headhunter"
    assert catalog[0].name_zh == "獵首"
    assert catalog[0].group == "unique"
    assert catalog[1].name_en == "Omen of Dextral Exaltation"
    assert catalog[1].group == "ritual"
    assert db2.translate_to_chinese("Headhunter") == "獵首"


def test_evaluate_ritual_item_defer_first_vs_final_page(tmp_path: Path) -> None:
    db = _make_mock_price_db(tmp_path)
    cfg = RitualBotConfig(min_value_exalted=30.0, defer_first=True)
    omen = parse_poe2_item(SAMPLE_OMEN_ZH)
    helm = parse_poe2_item(SAMPLE_UNIQUE_HELM_ZH)
    assert omen is not None and helm is not None

    # 勝者之冠 (3 Ex < 30 Ex) -> 略過
    d_h, _, _, _, _ = evaluate_ritual_item(helm, price_db=db, config=cfg, is_final_page=False)
    assert d_h == "skip"

    # 右旋提升之兆 (50 Ex >= 30 Ex)：非最後一頁優先 defer、最後一頁轉 buy
    d_mid, _, _, ex, _ = evaluate_ritual_item(omen, price_db=db, config=cfg, is_final_page=False)
    assert d_mid == "defer" and ex == 50.0

    d_last, _, _, _, _ = evaluate_ritual_item(omen, price_db=db, config=cfg, is_final_page=True)
    assert d_last == "buy"


def _make_synthetic_ritual_frame(
    occupied_cells: list[tuple[int, int]],
    *,
    reroll_gold: bool,
    gold_selected_cells: list[tuple[int, int]] | None = None,
) -> np.ndarray:
    frame = np.full((1080, 1920, 3), 8, dtype=np.uint8)
    grid = scale_grid_to_screen(
        RITUAL_GRID_1080, {"left": 0, "top": 0, "width": 1920, "height": 1080}
    )
    for col, row in occupied_cells:
        x1, y1, x2, y2 = grid.cell_box(col, row)
        frame[y1 + 6 : y2 - 6, x1 + 6 : x2 - 6] = (140, 120, 80)
    for col, row in gold_selected_cells or ():
        x1, y1, x2, y2 = grid.cell_box(col, row)
        # 繪製延後選取亮金四角框 (BGR 亮金：R>=165, G>=135, R-B>=65)
        frame[y1 : y1 + 8, x1 : x1 + 14] = (30, 190, 235)
        frame[y2 - 8 : y2, x2 - 14 : x2] = (30, 190, 235)
    rx, ry = RITUAL_REROLL_BTN_1080
    color = (30, 140, 210) if reroll_gold else (45, 45, 45)
    frame[ry - 16 : ry + 16, rx - 16 : rx + 16] = color
    return frame


class _StubMK:
    def __init__(self, cell_to_text: dict[tuple[int, int], str]) -> None:
        self.cell_to_text = cell_to_text
        self.clicks: list[tuple[int, int, str, bool]] = []
        self._grid = scale_grid_to_screen(
            RITUAL_GRID_1080, {"left": 0, "top": 0, "width": 1920, "height": 1080}
        )

    def reset_session(self) -> None:
        pass

    def check_safety(self) -> None:
        pass

    def sleep_jitter(self, _sec: float, **_kw) -> None:
        pass

    def move_to(self, x: int, y: int, **_kw) -> tuple[int, int]:
        return (x, y)

    def copy_item_at(self, x: int, y: int, **_kw) -> str | None:
        for (c, r), txt in self.cell_to_text.items():
            cx, cy = self._grid.cell_center(c, r)
            if abs(cx - x) <= 8 and abs(cy - y) <= 8:
                return txt
        return None

    def click(
        self, x: int, y: int, *, button: str = "left", ctrl: bool = False, **_kw
    ) -> None:
        self.clicks.append((x, y, button, ctrl))


def test_ritual_bot_dry_run_never_clicks(tmp_path: Path, monkeypatch) -> None:
    from automation import ritual_bot as rb_mod

    monkeypatch.setattr(
        rb_mod,
        "resolve_capture_rect",
        lambda *_a, **_k: {"left": 0, "top": 0, "width": 1920, "height": 1080},
    )
    db = _make_mock_price_db(tmp_path)
    frame = _make_synthetic_ritual_frame([(0, 0), (0, 2)], reroll_gold=True)
    mk = _StubMK({(0, 0): SAMPLE_UNIQUE_HELM_ZH, (0, 2): SAMPLE_OMEN_ZH})
    cfg = RitualBotConfig(min_value_exalted=30.0, dry_run=True, defer_first=True)

    bot = RitualBot(
        price_db=db,
        config=cfg,
        grab_frame_fn=lambda _rect: frame,
        mk_controller=mk,  # type: ignore[arg-type]
    )
    rep = bot.run()
    assert rep.pages_scanned == 1
    assert rep.items_scanned == 2
    assert rep.items_wanted == 1
    assert mk.clicks == []  # Dry-Run 絕對不點擊


def test_ritual_bot_live_defer_reroll_then_buy_and_fallback_defer(
    tmp_path: Path, monkeypatch
) -> None:
    from automation import ritual_bot as rb_mod

    monkeypatch.setattr(
        rb_mod,
        "resolve_capture_rect",
        lambda *_a, **_k: {"left": 0, "top": 0, "width": 1920, "height": 1080},
    )
    db = _make_mock_price_db(tmp_path)

    # 頁面 1（有重骰金燈）：(0,0) 廉價頭盔 + (0,2) 高價預兆 → 應點右上進延後→點商品(亮金選框)→點下方「暫緩道具」→點 Reroll
    # 頁面 2（最後一頁灰燈）：(1,0) 高價預兆 → Ctrl+左鍵直買 → 全部完成後點下方「向王上貢」
    page1_frame = _make_synthetic_ritual_frame([(0, 0), (0, 2)], reroll_gold=True)
    page1_selected = _make_synthetic_ritual_frame(
        [(0, 0), (0, 2)], reroll_gold=True, gold_selected_cells=[(0, 2)]
    )
    page2_frame = _make_synthetic_ritual_frame([(1, 0)], reroll_gold=False)
    page2_after_buy = _make_synthetic_ritual_frame([], reroll_gold=False)

    # 依序回應：P1初幀 / P1進延後檢查 / P1點商品前 / P1點商品後(亮金框) / P1出延後檢查 / Reroll後幀 / P2初幀 / P2買前檢查 / P2買後檢查 / 上貢前檢查
    frames = [
        page1_frame,
        page1_frame,
        page1_frame,
        page1_selected,
        page1_frame,
        page2_frame,
        page2_frame,
        page2_frame,
        page2_after_buy,
        page2_after_buy,
    ]
    frame_idx = [0]

    def _grab(_rect):
        idx = min(frame_idx[0], len(frames) - 1)
        frame_idx[0] += 1
        return frames[idx]

    mk = _StubMK(
        {
            (0, 0): SAMPLE_UNIQUE_HELM_ZH,
            (0, 2): SAMPLE_OMEN_ZH,
            (1, 0): SAMPLE_OMEN_ZH,
        }
    )
    cfg = RitualBotConfig(
        min_value_exalted=30.0,
        dry_run=False,
        defer_first=True,
        tribute_to_king_at_end=True,
        max_rerolls=0,  # 0 = 不設上限，自動刷到重骰鈕變灰為止
    )
    bot = RitualBot(
        price_db=db,
        config=cfg,
        grab_frame_fn=_grab,
        mk_controller=mk,  # type: ignore[arg-type]
    )
    rep = bot.run()

    assert rep.pages_scanned == 2
    assert rep.deferred_count == 1
    assert rep.bought_count == 1
    assert rep.tributed_to_king is True

    click_pts = [(x, y) for x, y, _, _ in mk.clicks]
    assert RITUAL_DEFER_BTN_1080 in click_pts
    assert RITUAL_REROLL_BTN_1080 in click_pts
    # 下方按鈕應至少點擊兩次：一次「暫緩道具」確認、一次結尾「向王上貢」
    assert click_pts.count(RITUAL_BOTTOM_BTN_1080) >= 2
    assert click_pts[-1] == RITUAL_BOTTOM_BTN_1080
    # 直買應使用 Ctrl+左鍵
    ctrl_clicks = [(x, y) for x, y, btn, ctrl in mk.clicks if btn == "left" and ctrl]
    assert len(ctrl_clicks) == 1


def test_ritual_bot_cant_defer_on_non_final_page_triggers_urgent_ctrl_buy(
    tmp_path: Path, monkeypatch
) -> None:
    """非最後一頁但該高價品因延後太多次無法再延（無金框／無貢禮變動）→ 應立即退延後模式並 Ctrl+左鍵直買！"""
    from automation import ritual_bot as rb_mod

    monkeypatch.setattr(
        rb_mod,
        "resolve_capture_rect",
        lambda *_a, **_k: {"left": 0, "top": 0, "width": 1920, "height": 1080},
    )
    db = _make_mock_price_db(tmp_path)

    # Page 1 有重骰金燈，但點擊 (0,2) 延後後畫面完全不出現金框（遊戲拒絕再延後）→ 應立刻 Ctrl+左鍵買走
    p1 = _make_synthetic_ritual_frame([(0, 2)], reroll_gold=True)
    p1_bought = _make_synthetic_ritual_frame([], reroll_gold=True)
    p2_empty = _make_synthetic_ritual_frame([], reroll_gold=False)

    # P1初幀 / 進延後檢查 / 點前 / 點後(仍無金框=無法再延) / 出延後檢查 / 緊急直買後變空 / Reroll後P2 / P2初幀 / 上貢前檢查
    frames = [p1, p1, p1, p1, p1, p1_bought, p2_empty, p2_empty, p2_empty]
    idx = [0]

    def _grab(_rect):
        i = min(idx[0], len(frames) - 1)
        idx[0] += 1
        return frames[i]

    mk = _StubMK({(0, 2): SAMPLE_OMEN_ZH})
    cfg = RitualBotConfig(
        min_value_exalted=30.0,
        dry_run=False,
        defer_first=True,
        tribute_to_king_at_end=True,
        max_rerolls=0,
    )
    bot = RitualBot(
        price_db=db,
        config=cfg,
        grab_frame_fn=_grab,
        mk_controller=mk,  # type: ignore[arg-type]
    )
    rep = bot.run()

    assert rep.deferred_count == 0
    assert rep.bought_count == 1
    assert any(r.executed == "bought_cant_defer" for r in rep.records)
    # 必須在 Reroll 之前就完成 Ctrl+左鍵緊急直買，絕不能先刷新把貨洗掉！
    ctrl_idx = next(i for i, (_, _, btn, ctrl) in enumerate(mk.clicks) if btn == "left" and ctrl)
    reroll_idx = next(
        i for i, (x, y, _, _) in enumerate(mk.clicks) if (x, y) == RITUAL_REROLL_BTN_1080
    )
    assert ctrl_idx < reroll_idx


def test_is_reroll_and_defer_mode_on_real_screenshots() -> None:
    gold_frame = _make_synthetic_ritual_frame([], reroll_gold=True)
    grey_frame = _make_synthetic_ritual_frame([], reroll_gold=False)
    assert is_reroll_button_available(gold_frame, RITUAL_REROLL_BTN_1080) is True
    assert is_reroll_button_available(grey_frame, RITUAL_REROLL_BTN_1080) is False

    p1 = ROOT / "User_remarks" / "ritual.png"
    p4 = ROOT / "User_remarks" / "ritual4.png"
    if not (p1.is_file() and p4.is_file()):
        pytest.skip("本機參考截圖不存在（CI 環境略過）")
    img1 = cv_imread(p1)
    img4 = cv_imread(p4)
    assert img1 is not None and img4 is not None
    assert is_reroll_button_available(img1, RITUAL_REROLL_BTN_1080) is True
    assert is_reroll_button_available(img4, RITUAL_REROLL_BTN_1080) is False
    assert is_defer_mode_active(img1, RITUAL_DEFER_BTN_1080) is False
    assert is_defer_mode_active(img4, RITUAL_DEFER_BTN_1080) is True


def test_ritual_hotkey_default_and_conflict_detection(tmp_path: Path) -> None:
    from core.hotkey_validator import find_hotkey_conflicts
    from core.profile_manager import ProfileManager

    pm = ProfileManager(path=tmp_path / "profiles.json")
    pm.load()
    assert pm.get_ritual_settings()["ritual_hotkey"] == "f7"
    # 預設 F7 不應與 F6 / F9 / F12 衝突
    assert not any("ritual" in (a, b) for a, b, _ in find_hotkey_conflicts(pm))

    # 故意設成與跟隨相同的 f6 → 應偵測衝突
    pm.set_ritual_settings({**pm.get_ritual_settings(), "ritual_hotkey": "f6"})
    conflicts = find_hotkey_conflicts(pm)
    assert any({"ritual", "follow_0"} == {a, b} for a, b, _ in conflicts)


def _make_synthetic_gamepad_ritual_frame(
    occupied_cells: list[tuple[int, int]],
    *,
    cursor_cell: tuple[int, int] | None = None,
    reroll_gold: bool = True,
    defer_active: bool = False,
    tribute_highlight: bool = False,
    confirm_dialog_color: str | None = None,
) -> np.ndarray:
    from core.grid_layout import (
        RITUAL_GAMEPAD_CONFIRM_ACCEPT_1080,
        RITUAL_GAMEPAD_CONFIRM_DIALOG_1080,
        RITUAL_GAMEPAD_DEFER_BTN_1080,
        RITUAL_GAMEPAD_GRID_1080,
        RITUAL_GAMEPAD_REROLL_BTN_1080,
        RITUAL_GAMEPAD_TRIBUTE_BAR_1080,
    )

    frame = np.full((1080, 1920, 3), 14, dtype=np.uint8)
    grid = scale_grid_to_screen(
        RITUAL_GAMEPAD_GRID_1080, {"left": 0, "top": 0, "width": 1920, "height": 1080}
    )
    for col, row in occupied_cells:
        x1, y1, x2, y2 = grid.cell_box(col, row)
        frame[y1 + 8 : y2 - 8, x1 + 8 : x2 - 8] = (200, 170, 90)

    if cursor_cell is not None:
        x1, y1, x2, y2 = grid.cell_box(cursor_cell[0], cursor_cell[1])
        # 繪製 POE2 手把黃框底邊與下緣左右兩角（BGR 金黃）
        frame[y2 - 3 : y2 + 1, x1 + 1 : x2 - 1] = (40, 210, 240)
        mid_y = (y1 + y2) // 2
        frame[mid_y:y2, x1 : x1 + 3] = (40, 210, 240)
        frame[mid_y:y2, x2 - 3 : x2] = (40, 210, 240)

    rx, ry = RITUAL_GAMEPAD_REROLL_BTN_1080
    frame[ry - 14 : ry + 14, rx - 14 : rx + 14] = (30, 150, 210) if reroll_gold else (45, 45, 45)

    dx, dy = RITUAL_GAMEPAD_DEFER_BTN_1080
    if defer_active:
        frame[dy - 14 : dy + 14, dx - 14 : dx + 14] = (35, 35, 190)
        frame[90:510, 73:79] = (35, 35, 175)

    if tribute_highlight:
        tb = RITUAL_GAMEPAD_TRIBUTE_BAR_1080
        frame[tb["top"] + 8 : tb["top"] + 34, tb["left"] + 20 : tb["left"] + 240] = (40, 220, 250)

    if confirm_dialog_color in ("yellow", "cyan", "tribute_yellow", "tribute_cyan"):
        from core.grid_layout import RITUAL_GAMEPAD_TRIBUTE_ACCEPT_1080

        dlg = RITUAL_GAMEPAD_CONFIRM_DIALOG_1080
        frame[
            dlg["top"] : dlg["top"] + dlg["height"],
            dlg["left"] : dlg["left"] + dlg["width"],
        ] = (12, 12, 14)
        is_trib = confirm_dialog_color.startswith("tribute_")
        acc = RITUAL_GAMEPAD_TRIBUTE_ACCEPT_1080 if is_trib else RITUAL_GAMEPAD_CONFIRM_ACCEPT_1080
        bgr = (40, 210, 240) if confirm_dialog_color.endswith("yellow") else (235, 220, 40)
        x1, y1 = acc["left"], acc["top"]
        x2, y2 = x1 + acc["width"], y1 + acc["height"]
        frame[y1 : y1 + 4, x1:x2] = bgr
        frame[y2 - 4 : y2, x1:x2] = bgr
        frame[y1:y2, x1 : x1 + 4] = bgr
        frame[y1:y2, x2 - 4 : x2] = bgr
    return frame


def test_gamepad_ritual_cursor_and_defer_detectors() -> None:
    from automation.ritual_bot import detect_gamepad_cursor_cell, is_gamepad_defer_mode_active
    from core.grid_layout import RITUAL_GAMEPAD_DEFER_BTN_1080, RITUAL_GAMEPAD_GRID_1080

    grid = scale_grid_to_screen(
        RITUAL_GAMEPAD_GRID_1080, {"left": 0, "top": 0, "width": 1920, "height": 1080}
    )
    f_norm = _make_synthetic_gamepad_ritual_frame([(0, 2)], cursor_cell=(4, 5), defer_active=False)
    f_def = _make_synthetic_gamepad_ritual_frame([(0, 2)], cursor_cell=None, defer_active=True)

    assert detect_gamepad_cursor_cell(f_norm, grid) == (4, 5)
    assert detect_gamepad_cursor_cell(f_def, grid) is None
    assert is_gamepad_defer_mode_active(f_norm, grid, RITUAL_GAMEPAD_DEFER_BTN_1080) is False
    assert is_gamepad_defer_mode_active(f_def, grid, RITUAL_GAMEPAD_DEFER_BTN_1080) is True

    # 若本機有真實手把模式截圖，一併驗證 4 張全命中
    rdir = ROOT / "User_remarks" / "Ritual"
    if (rdir / "main.png").is_file() and (rdir / "3.png").is_file():
        img_main = cv_imread(rdir / "main.png")
        img_1 = cv_imread(rdir / "1.png")
        img_2 = cv_imread(rdir / "2.png")
        img_3 = cv_imread(rdir / "3.png")
        assert img_main is not None and img_1 is not None and img_2 is not None and img_3 is not None
        assert detect_gamepad_cursor_cell(img_main, grid) == (6, 6)
        assert detect_gamepad_cursor_cell(img_1, grid) in {(0, 7), (1, 7)}
        assert detect_gamepad_cursor_cell(img_2, grid) is None
        assert detect_gamepad_cursor_cell(img_3, grid) in {(0, 5), (1, 5)}
        assert is_gamepad_defer_mode_active(img_main, grid, RITUAL_GAMEPAD_DEFER_BTN_1080) is False
        assert is_gamepad_defer_mode_active(img_2, grid, RITUAL_GAMEPAD_DEFER_BTN_1080) is True


def test_ritual_bot_gamepad_mode_full_closed_loop_flow(tmp_path: Path, monkeypatch) -> None:
    from automation import ritual_bot as rb_mod
    from core.constants import BUTTON_NAME_TO_CONST
    from core.grid_layout import RITUAL_GAMEPAD_GRID_1080

    monkeypatch.setattr(
        rb_mod,
        "resolve_capture_rect",
        lambda *_a, **_k: {"left": 0, "top": 0, "width": 1920, "height": 1080},
    )
    db = _make_mock_price_db(tmp_path)
    grid = scale_grid_to_screen(
        RITUAL_GAMEPAD_GRID_1080, {"left": 0, "top": 0, "width": 1920, "height": 1080}
    )

    # 建立狀態機模擬真實 POE2 手把模式祭祀行為（含重骰與向王上貢皆彈出中央確認窗 → 按 A 接受）
    state = {
        "page": 1,
        "cursor": [2, 2],
        "defer_mode": False,
        "defer_selected": False,
        "confirm_dialog": None,  # None | "reroll" | "tribute"
        "tribute_confirmed": False,
        "items": {(0, 0): SAMPLE_UNIQUE_HELM_ZH, (0, 2): SAMPLE_OMEN_ZH},
        "reroll_gold": True,
    }
    pressed_log: list[str] = []
    enum_to_name = {v: k for k, v in BUTTON_NAME_TO_CONST.items()}

    class _FakeGP:
        def press_button(self, _idx: int, btn_enum: int) -> None:
            name = enum_to_name.get(btn_enum, str(btn_enum))
            pressed_log.append(name)
            if state["confirm_dialog"] is not None:
                if name == "A":
                    kind = state["confirm_dialog"]
                    state["confirm_dialog"] = None
                    if kind == "reroll":
                        state["page"] = 2
                        state["reroll_gold"] = False
                        state["items"] = {(1, 0): SAMPLE_OMEN_ZH}
                        state["cursor"] = [3, 1]
                    elif kind == "tribute":
                        state["tribute_confirmed"] = True
                elif name == "B":
                    state["confirm_dialog"] = None
                return
            if name == "D-PAD LEFT":
                state["cursor"][0] = max(0, state["cursor"][0] - 1)
            elif name == "D-PAD RIGHT":
                state["cursor"][0] = min(11, state["cursor"][0] + 1)
            elif name == "D-PAD UP":
                state["cursor"][1] = max(0, state["cursor"][1] - 1)
            elif name == "D-PAD DOWN":
                state["cursor"][1] = min(9, state["cursor"][1] + 1)
            elif name == "RB":
                if not state["defer_mode"]:
                    state["defer_mode"] = True
                else:
                    state["defer_mode"] = False
                    state["defer_selected"] = False
            elif name == "B":
                state["defer_mode"] = False
                state["defer_selected"] = False
            elif name == "A" and state["defer_mode"]:
                if tuple(state["cursor"]) in state["items"]:
                    state["defer_selected"] = True
            elif name == "LB" and not state["defer_mode"]:
                # 按 LB 彈出「向王上貢」確認視窗，必須由 Bot 偵測並按 A 確認！
                state["confirm_dialog"] = "tribute"
            elif name == "Y" and not state["defer_mode"]:
                cur_t = tuple(state["cursor"])
                if cur_t in state["items"] and state["page"] == 2:
                    state["items"].pop(cur_t, None)
                elif state["page"] == 1:
                    # 按住 Y 彈出重骰確認視窗，必須由 Bot 偵測並按 A 確認才會換頁！
                    state["confirm_dialog"] = "reroll"

        def release_button(self, _idx: int, _btn_enum: int) -> None:
            pass

    class _StubGamepadMK:
        def reset_session(self) -> None:
            pass

        def check_safety(self) -> None:
            pass

        def sleep_jitter(self, _sec: float, **_kw) -> None:
            pass

        def move_to(self, x: int, y: int, **_kw) -> tuple[int, int]:
            return (x, y)

        def copy_item_at(self, x: int, y: int, **_kw):
            for (c, r), txt in state["items"].items():
                cx, cy = grid.cell_center(c, r)
                if abs(cx - x) <= 6 and abs(cy - y) <= 6:
                    return txt
            return None

        def copy_focused_item(self, **_kw):
            return state["items"].get(tuple(state["cursor"]))

    def _grab(_rect):
        dlg_color = None
        if state["confirm_dialog"] == "reroll":
            dlg_color = "yellow"
        elif state["confirm_dialog"] == "tribute":
            dlg_color = "tribute_yellow"
        return _make_synthetic_gamepad_ritual_frame(
            list(state["items"].keys()),
            cursor_cell=tuple(state["cursor"]),
            reroll_gold=state["reroll_gold"],
            defer_active=state["defer_mode"],
            tribute_highlight=state["defer_selected"],
            confirm_dialog_color=dlg_color,
        )

    cfg = RitualBotConfig(
        control_mode="gamepad",
        min_value_exalted=30.0,
        dry_run=False,
        defer_first=True,
        tribute_to_king_at_end=True,
        max_rerolls=0,
    )
    bot = RitualBot(
        price_db=db,
        config=cfg,
        grab_frame_fn=_grab,
        mk_controller=_StubGamepadMK(),  # type: ignore[arg-type]
        gamepad_manager=_FakeGP(),
        gamepad_index=0,
    )
    rep = bot.run()

    assert rep.aborted_reason == ""
    assert rep.pages_scanned == 2
    assert rep.deferred_count == 1
    assert rep.bought_count == 1
    assert rep.tributed_to_king is True
    # 驗證精準按鍵序列：RB 進暫緩 → A 選取 → RB 確認暫緩 → Y 重骰彈窗 → A 確認重骰 → Y 直買 → LB 上貢彈窗 → A 確認上貢
    assert pressed_log.count("RB") >= 2
    assert pressed_log.count("A") >= 3
    assert pressed_log.count("Y") >= 2
    assert "LB" in pressed_log
    assert state["tribute_confirmed"] is True
    assert pressed_log[-2:] == ["LB", "A"]


def test_gamepad_reroll_confirm_dialog_detection() -> None:
    """驗證中央確認窗偵測（重骰 + 向王上貢、P1/P2 共用）於全部 8 張實機截圖零誤判。"""
    from automation.ritual_bot import is_gamepad_confirm_dialog_open, is_gamepad_ritual_panel_open
    from core.grid_layout import (
        RITUAL_GAMEPAD_DEFER_BTN_1080,
        RITUAL_GAMEPAD_GRID_1080,
        RITUAL_GAMEPAD_P2_DEFER_BTN_1080,
        RITUAL_GAMEPAD_P2_GRID_1080,
        RITUAL_GAMEPAD_P2_REROLL_BTN_1080,
        RITUAL_GAMEPAD_REROLL_BTN_1080,
    )

    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    f_none = _make_synthetic_gamepad_ritual_frame([(0, 0)], confirm_dialog_color=None)
    f_p1 = _make_synthetic_gamepad_ritual_frame([(0, 0)], confirm_dialog_color="yellow")
    f_p2 = _make_synthetic_gamepad_ritual_frame([(0, 0)], confirm_dialog_color="cyan")
    f_t1 = _make_synthetic_gamepad_ritual_frame([(0, 0)], confirm_dialog_color="tribute_yellow")
    f_t2 = _make_synthetic_gamepad_ritual_frame([(0, 0)], confirm_dialog_color="tribute_cyan")
    assert is_gamepad_confirm_dialog_open(f_none, rect) is False
    assert is_gamepad_confirm_dialog_open(f_p1, rect) is True
    assert is_gamepad_confirm_dialog_open(f_p2, rect) is True
    assert is_gamepad_confirm_dialog_open(f_t1, rect) is True
    assert is_gamepad_confirm_dialog_open(f_t2, rect) is True

    rdir = ROOT / "User_remarks" / "Ritual"
    if (rdir / "4.png").is_file() and (rdir / "main.png").is_file():
        for name in ("main.png", "1.png", "2.png", "3.png", "p2.png"):
            p = rdir / name
            if p.is_file():
                img = cv_imread(p)
                assert img is not None
                assert is_gamepad_confirm_dialog_open(img, rect) is False, f"{name} 不應誤判確認窗"
        for name in ("4.png", "5.png", "6.png"):
            p = rdir / name
            if p.is_file():
                img = cv_imread(p)
                assert img is not None
                assert is_gamepad_confirm_dialog_open(img, rect) is True, f"{name} 應命中確認窗"
        # 額外驗證 5.png（僅 P1 開）與 6.png（僅 P2 開）的雙面板獨立偵測
        g1 = scale_grid_to_screen(RITUAL_GAMEPAD_GRID_1080, rect)
        g2 = scale_grid_to_screen(RITUAL_GAMEPAD_P2_GRID_1080, rect)
        if (rdir / "5.png").is_file():
            img5 = cv_imread(rdir / "5.png")
            assert img5 is not None
            assert is_gamepad_ritual_panel_open(img5, g1, RITUAL_GAMEPAD_REROLL_BTN_1080, RITUAL_GAMEPAD_DEFER_BTN_1080) is True
            assert is_gamepad_ritual_panel_open(img5, g2, RITUAL_GAMEPAD_P2_REROLL_BTN_1080, RITUAL_GAMEPAD_P2_DEFER_BTN_1080) is False
        if (rdir / "6.png").is_file():
            img6 = cv_imread(rdir / "6.png")
            assert img6 is not None
            assert is_gamepad_ritual_panel_open(img6, g1, RITUAL_GAMEPAD_REROLL_BTN_1080, RITUAL_GAMEPAD_DEFER_BTN_1080) is False
            assert is_gamepad_ritual_panel_open(img6, g2, RITUAL_GAMEPAD_P2_REROLL_BTN_1080, RITUAL_GAMEPAD_P2_DEFER_BTN_1080) is True


def test_poe_ninja_primary_and_poe2scout_fallback(tmp_path: Path, monkeypatch) -> None:
    """驗證 poe.ninja 主來源解析（匯率／預兆／傳奇）與異常時自動退回 poe2scout。"""
    from core import poe2_price_db as db_mod

    monkeypatch.setattr(db_mod, "fetch_zh_to_en_dictionary", lambda: {"右旋提升之兆": "Omen of Dextral Exaltation"})

    def _fake_ninja_http(url: str, timeout: float = 15.0):
        if "index-state" in url:
            return {"economyLeagues": [{"name": "Conquerors of Wraeclast"}]}
        if "type=Currency" in url:
            return {
                "core": {"primary": "divine", "rates": {"exalted": 200.0}},
                "items": [{"id": "divine", "name": "Divine Orb"}, {"id": "exalted", "name": "Exalted Orb"}],
                "lines": [
                    {"id": "divine", "primaryValue": 1.0, "volumePrimaryValue": 5000},
                    {"id": "exalted", "primaryValue": 0.005, "volumePrimaryValue": 8000},
                ],
            }
        if "type=Ritual" in url:
            return {
                "core": {"primary": "divine", "rates": {"exalted": 200.0}},
                "items": [{"id": "omen-dextral-exalt", "name": "Omen of Dextral Exaltation"}],
                "lines": [{"id": "omen-dextral-exalt", "primaryValue": 0.25, "volumePrimaryValue": 90}],
            }
        if "type=UniqueArmours" in url:
            extra = [
                {
                    "name": f"Sample Unique {i}",
                    "baseType": "Iron Crown",
                    "primaryValue": 0.01,
                    "listingCount": 10,
                    "corrupted": False,
                }
                for i in range(20)
            ]
            return {
                "lines": [
                    {
                        "name": "Crown of the Victor",
                        "baseType": "Iron Crown",
                        "primaryValue": 0.02,
                        "listingCount": 120,
                        "corrupted": False,
                    },
                    *extra,
                ]
            }
        return {"items": [], "lines": []}

    monkeypatch.setattr(db_mod, "_http_get_json", _fake_ninja_http)
    db = Poe2PriceDatabase(cache_path=tmp_path / "ninja_cache.json")
    info = db.sync_from_online()
    assert info["source"] == "poe.ninja"
    assert db.league == "Conquerors of Wraeclast"
    assert db.divine_in_exalted == pytest.approx(200.0)
    omen = db.lookup_name("右旋提升之兆")
    assert omen is not None and omen.price_exalted == pytest.approx(50.0, abs=0.5)
    uniq = db.lookup_name("Crown of the Victor")
    assert uniq is not None and uniq.price_divine == pytest.approx(0.02, abs=0.001)

    # 重讀快取應保留 source="poe.ninja"
    db_reloaded = Poe2PriceDatabase(cache_path=tmp_path / "ninja_cache.json")
    assert db_reloaded.load_cache() is True
    assert db_reloaded.source == "poe.ninja"

    # 若 poe.ninja 拋錯，應自動切到 poe2scout 備援
    def _fail_ninja(*_a, **_k):
        raise RuntimeError("poe.ninja 503")

    def _fake_scout(*_a, **_k):
        return (
            "Conquerors of Wraeclast",
            180.0,
            ["Conquerors of Wraeclast"],
            {
                "omen of dextral exaltation": PriceEntry(
                    name_en="Omen of Dextral Exaltation",
                    category="ritual",
                    price_divine=0.2,
                    price_exalted=36.0,
                )
            },
        )

    monkeypatch.setattr(Poe2PriceDatabase, "_sync_from_poe_ninja", staticmethod(_fail_ninja))
    monkeypatch.setattr(Poe2PriceDatabase, "_sync_from_poe2scout", staticmethod(_fake_scout))
    db_fb = Poe2PriceDatabase(cache_path=tmp_path / "fallback_cache.json")
    fb_info = db_fb.sync_from_online()
    assert fb_info["source"] == "poe2scout"
    assert db_fb.lookup_name("右旋提升之兆") is not None


def _make_synthetic_dual_gamepad_frame(
    p1_items: list[tuple[int, int]],
    p2_items: list[tuple[int, int]],
    *,
    p1_cursor: tuple[int, int] | None = None,
    p2_cursor: tuple[int, int] | None = None,
    p1_open: bool = True,
    p2_open: bool = True,
    p1_reroll_gold: bool = False,
    p2_reroll_gold: bool = False,
) -> np.ndarray:
    from core.grid_layout import (
        RITUAL_GAMEPAD_DEFER_BTN_1080,
        RITUAL_GAMEPAD_GRID_1080,
        RITUAL_GAMEPAD_P2_DEFER_BTN_1080,
        RITUAL_GAMEPAD_P2_GRID_1080,
        RITUAL_GAMEPAD_P2_REROLL_BTN_1080,
        RITUAL_GAMEPAD_REROLL_BTN_1080,
    )

    # 畫面預設為明亮地表場景（非黑面板）
    frame = np.full((1080, 1920, 3), 135, dtype=np.uint8)
    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}

    def _paint_panel(grid_spec, items, cursor, cursor_bgr, reroll_pt, defer_pt, reroll_gold):
        g = scale_grid_to_screen(grid_spec, rect)
        # 繪製深色暗格背景讓面板開啟偵測命中
        gx1, gy1 = int(g.left), int(g.top)
        gx2, gy2 = int(g.left + g.width), int(g.top + g.height)
        frame[gy1:gy2, gx1:gx2] = (14, 14, 16)
        for col, row in items:
            x1, y1, x2, y2 = g.cell_box(col, row)
            frame[y1 + 8 : y2 - 8, x1 + 8 : x2 - 8] = (200, 170, 90)
        if cursor is not None:
            x1, y1, x2, y2 = g.cell_box(cursor[0], cursor[1])
            frame[y2 - 3 : y2 + 1, x1 + 1 : x2 - 1] = cursor_bgr
            mid_y = (y1 + y2) // 2
            frame[mid_y:y2, x1 : x1 + 3] = cursor_bgr
            frame[mid_y:y2, x2 - 3 : x2] = cursor_bgr
        rx, ry = reroll_pt
        frame[ry - 14 : ry + 14, rx - 14 : rx + 14] = (30, 150, 210) if reroll_gold else (45, 45, 45)
        # 祭祀面板開啟時，右上沙漏暫緩鈕恆為暖金色
        dx, dy = defer_pt
        frame[dy - 14 : dy + 14, dx - 14 : dx + 14] = (30, 150, 210)

    if p1_open:
        _paint_panel(
            RITUAL_GAMEPAD_GRID_1080,
            p1_items,
            p1_cursor,
            (40, 210, 240),  # 黃框 (BGR)
            RITUAL_GAMEPAD_REROLL_BTN_1080,
            RITUAL_GAMEPAD_DEFER_BTN_1080,
            p1_reroll_gold,
        )
    if p2_open:
        _paint_panel(
            RITUAL_GAMEPAD_P2_GRID_1080,
            p2_items,
            p2_cursor,
            (235, 220, 40),  # 青藍框 (BGR)
            RITUAL_GAMEPAD_P2_REROLL_BTN_1080,
            RITUAL_GAMEPAD_P2_DEFER_BTN_1080,
            p2_reroll_gold,
        )
    return frame


def test_gamepad_p2_cyan_cursor_and_panel_open_detection() -> None:
    from automation.ritual_bot import detect_gamepad_cursor_cell, is_gamepad_ritual_panel_open
    from core.grid_layout import (
        RITUAL_GAMEPAD_DEFER_BTN_1080,
        RITUAL_GAMEPAD_GRID_1080,
        RITUAL_GAMEPAD_P2_DEFER_BTN_1080,
        RITUAL_GAMEPAD_P2_GRID_1080,
        RITUAL_GAMEPAD_P2_REROLL_BTN_1080,
        RITUAL_GAMEPAD_REROLL_BTN_1080,
    )

    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    g1 = scale_grid_to_screen(RITUAL_GAMEPAD_GRID_1080, rect)
    g2 = scale_grid_to_screen(RITUAL_GAMEPAD_P2_GRID_1080, rect)

    f_both = _make_synthetic_dual_gamepad_frame(
        [(0, 0)], [(1, 1)], p1_cursor=(3, 4), p2_cursor=(7, 7), p1_open=True, p2_open=True
    )
    assert is_gamepad_ritual_panel_open(
        f_both, g1, RITUAL_GAMEPAD_REROLL_BTN_1080, RITUAL_GAMEPAD_DEFER_BTN_1080
    ) is True
    assert is_gamepad_ritual_panel_open(
        f_both, g2, RITUAL_GAMEPAD_P2_REROLL_BTN_1080, RITUAL_GAMEPAD_P2_DEFER_BTN_1080
    ) is True
    assert detect_gamepad_cursor_cell(f_both, g1, cursor_color="yellow") == (3, 4)
    assert detect_gamepad_cursor_cell(f_both, g2, cursor_color="cyan") == (7, 7)

    f_p1_only = _make_synthetic_dual_gamepad_frame(
        [(0, 0)], [], p1_cursor=(2, 2), p2_cursor=None, p1_open=True, p2_open=False
    )
    assert is_gamepad_ritual_panel_open(
        f_p1_only, g1, RITUAL_GAMEPAD_REROLL_BTN_1080, RITUAL_GAMEPAD_DEFER_BTN_1080
    ) is True
    assert is_gamepad_ritual_panel_open(
        f_p1_only, g2, RITUAL_GAMEPAD_P2_REROLL_BTN_1080, RITUAL_GAMEPAD_P2_DEFER_BTN_1080
    ) is False

    # 若本機有真實雙人截圖 p2.png，一併驗證 P1/P2 同開與青框游標
    rdir = ROOT / "User_remarks" / "Ritual"
    if (rdir / "p2.png").is_file() and (rdir / "main.png").is_file():
        img_p2 = cv_imread(rdir / "p2.png")
        img_main = cv_imread(rdir / "main.png")
        assert img_p2 is not None and img_main is not None
        assert is_gamepad_ritual_panel_open(
            img_main, g1, RITUAL_GAMEPAD_REROLL_BTN_1080, RITUAL_GAMEPAD_DEFER_BTN_1080
        ) is True
        assert is_gamepad_ritual_panel_open(
            img_main, g2, RITUAL_GAMEPAD_P2_REROLL_BTN_1080, RITUAL_GAMEPAD_P2_DEFER_BTN_1080
        ) is False
        assert is_gamepad_ritual_panel_open(
            img_p2, g1, RITUAL_GAMEPAD_REROLL_BTN_1080, RITUAL_GAMEPAD_DEFER_BTN_1080
        ) is True
        assert is_gamepad_ritual_panel_open(
            img_p2, g2, RITUAL_GAMEPAD_P2_REROLL_BTN_1080, RITUAL_GAMEPAD_P2_DEFER_BTN_1080
        ) is True
        assert detect_gamepad_cursor_cell(img_p2, g2, cursor_color="cyan") == (7, 7)


def test_ritual_bot_gamepad_dual_player_p1_and_p2(tmp_path: Path, monkeypatch) -> None:
    """P1 + P2 雙面板同開時，應自動依序以手把 0 (P1) 與手把 1 (P2) 完成選貨並各自上貢。"""
    from automation import ritual_bot as rb_mod
    from core.constants import BUTTON_NAME_TO_CONST
    from core.grid_layout import RITUAL_GAMEPAD_GRID_1080, RITUAL_GAMEPAD_P2_GRID_1080

    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    monkeypatch.setattr(rb_mod, "resolve_capture_rect", lambda *_a, **_k: rect)
    db = _make_mock_price_db(tmp_path)
    g1 = scale_grid_to_screen(RITUAL_GAMEPAD_GRID_1080, rect)
    g2 = scale_grid_to_screen(RITUAL_GAMEPAD_P2_GRID_1080, rect)

    state = {
        0: {"cursor": [1, 1], "items": {(0, 0): SAMPLE_OMEN_ZH}},
        1: {"cursor": [2, 2], "items": {(1, 0): SAMPLE_OMEN_ZH}},
    }
    pressed_by_ctrl: list[tuple[int, str]] = []
    enum_to_name = {v: k for k, v in BUTTON_NAME_TO_CONST.items()}

    class _DualFakeGP:
        def press_button(self, idx: int, btn_enum: int) -> None:
            name = enum_to_name.get(btn_enum, str(btn_enum))
            pressed_by_ctrl.append((idx, name))
            st = state[idx]
            if name == "D-PAD LEFT":
                st["cursor"][0] = max(0, st["cursor"][0] - 1)
            elif name == "D-PAD RIGHT":
                st["cursor"][0] = min(11, st["cursor"][0] + 1)
            elif name == "D-PAD UP":
                st["cursor"][1] = max(0, st["cursor"][1] - 1)
            elif name == "D-PAD DOWN":
                st["cursor"][1] = min(9, st["cursor"][1] + 1)
            elif name == "Y":
                st["items"].pop(tuple(st["cursor"]), None)

        def release_button(self, _idx: int, _btn_enum: int) -> None:
            pass

    class _DualStubMK:
        def reset_session(self) -> None:
            pass

        def check_safety(self) -> None:
            pass

        def sleep_jitter(self, _sec: float, **_kw) -> None:
            pass

        def move_to(self, x: int, y: int, **_kw) -> tuple[int, int]:
            return (x, y)

        def copy_item_at(self, x: int, y: int, **_kw):
            for pi, g in ((0, g1), (1, g2)):
                for (c, r), txt in state[pi]["items"].items():
                    cx, cy = g.cell_center(c, r)
                    if abs(cx - x) <= 6 and abs(cy - y) <= 6:
                        return txt
            return None

        def copy_focused_item(self, **_kw):
            # 依最後動過的手把回傳聚焦道具
            last_idx = pressed_by_ctrl[-1][0] if pressed_by_ctrl else 0
            return state[last_idx]["items"].get(tuple(state[last_idx]["cursor"]))

    def _grab(_rect):
        return _make_synthetic_dual_gamepad_frame(
            list(state[0]["items"].keys()),
            list(state[1]["items"].keys()),
            p1_cursor=tuple(state[0]["cursor"]),
            p2_cursor=tuple(state[1]["cursor"]),
            p1_open=True,
            p2_open=True,
        )

    cfg = RitualBotConfig(
        control_mode="gamepad",
        gamepad_target_players="auto_both",
        min_value_exalted=30.0,
        dry_run=False,
        defer_first=True,
        tribute_to_king_at_end=True,
        max_rerolls=0,
    )
    bot = RitualBot(
        price_db=db,
        config=cfg,
        grab_frame_fn=_grab,
        mk_controller=_DualStubMK(),  # type: ignore[arg-type]
        gamepad_manager=_DualFakeGP(),
        gamepad_index=0,
    )
    rep = bot.run()

    assert rep.aborted_reason == ""
    assert rep.bought_count == 2
    assert rep.tributed_to_king is True
    labels = {r.player_label for r in rep.records}
    assert labels == {"P1", "P2"}
    assert (0, "Y") in pressed_by_ctrl and (0, "LB") in pressed_by_ctrl
    assert (1, "Y") in pressed_by_ctrl and (1, "LB") in pressed_by_ctrl


def test_gamepad_cursor_rejects_tooltip_bar_and_recovers_from_inventory_or_header(
    tmp_path: Path, monkeypatch
) -> None:
    """回歸測試：背包水平金線提示框絕不可誤判為游標；無論游標在下方背包第 5 列或上方 (i) 標題皆須拉回祭祀網格。"""
    from automation import ritual_bot as rb_mod
    from automation.ritual_bot import detect_gamepad_cursor_cell
    from core.constants import BUTTON_NAME_TO_CONST
    from core.grid_layout import RITUAL_GAMEPAD_GRID_1080

    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    monkeypatch.setattr(rb_mod, "resolve_capture_rect", lambda *_a, **_k: rect)
    g1 = scale_grid_to_screen(RITUAL_GAMEPAD_GRID_1080, rect)

    # 1. 在網格第 4 列畫一條純水平金線（模擬背包道具懸停提示框的頂邊），不應誤判為游標
    f_tooltip = _make_synthetic_gamepad_ritual_frame([(0, 0)], cursor_cell=None)
    x1, y1, x2, y2 = g1.cell_box(3, 4)
    f_tooltip[y2 - 3 : y2 + 1, x1 - 40 : x2 + 40] = (40, 210, 240)
    assert detect_gamepad_cursor_cell(f_tooltip, g1, cursor_color="yellow") is None

    # 2. 模擬游標起始位於下方背包深處 (row=14) 與頂部標題 (row=-1) 皆能成功拉回並直買 (0, 9)
    db = _make_mock_price_db(tmp_path)
    enum_to_name = {v: k for k, v in BUTTON_NAME_TO_CONST.items()}

    for start_row in (14, -1):
        state = {"cursor": [2, start_row], "items": {(0, 9): SAMPLE_OMEN_ZH}}

        class _RecGP:
            def press_button(self, _idx: int, btn_enum: int) -> None:
                name = enum_to_name.get(btn_enum, str(btn_enum))
                if name == "D-PAD LEFT":
                    state["cursor"][0] = max(0, state["cursor"][0] - 1)
                elif name == "D-PAD RIGHT":
                    state["cursor"][0] = min(11, state["cursor"][0] + 1)
                elif name == "D-PAD UP":
                    state["cursor"][1] = max(-1, state["cursor"][1] - 1)
                elif name == "D-PAD DOWN":
                    state["cursor"][1] = min(15, state["cursor"][1] + 1)
                elif name == "Y" and 0 <= state["cursor"][1] <= 9:
                    state["items"].pop(tuple(state["cursor"]), None)

            def release_button(self, _idx: int, _btn_enum: int) -> None:
                pass

        class _RecMK:
            def reset_session(self) -> None:
                pass

            def check_safety(self) -> None:
                pass

            def sleep_jitter(self, _sec: float, **_kw) -> None:
                pass

            def move_to(self, x: int, y: int, **_kw) -> tuple[int, int]:
                return (x, y)

            def copy_item_at(self, x: int, y: int, **_kw):
                for (c, r), txt in state["items"].items():
                    cx, cy = g1.cell_center(c, r)
                    if abs(cx - x) <= 6 and abs(cy - y) <= 6:
                        return txt
                return None

            def copy_focused_item(self, **_kw):
                if 0 <= state["cursor"][1] <= 9:
                    return state["items"].get(tuple(state["cursor"]))
                return None

        def _grab(_rect):
            cur = tuple(state["cursor"]) if 0 <= state["cursor"][1] <= 9 else None
            return _make_synthetic_gamepad_ritual_frame(
                list(state["items"].keys()),
                cursor_cell=cur,
                reroll_gold=False,
            )

        bot = RitualBot(
            price_db=db,
            config=RitualBotConfig(
                control_mode="gamepad",
                gamepad_target_players="p1",
                min_value_exalted=10.0,
                dry_run=False,
                defer_first=True,
                tribute_to_king_at_end=False,
            ),
            grab_frame_fn=_grab,
            mk_controller=_RecMK(),  # type: ignore[arg-type]
            gamepad_manager=_RecGP(),
            gamepad_index=0,
        )
        rep = bot.run()
        assert rep.aborted_reason == ""
        assert rep.bought_count == 1, f"start_row={start_row} 應成功拉回並直買"
