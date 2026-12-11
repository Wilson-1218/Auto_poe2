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
