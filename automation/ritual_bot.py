"""
automation/ritual_bot.py
POE2 祭祀（恩賜之物）自動掃描、市價比對、優先延後（Defer）、直買與刷新（Reroll）引擎。

工作流程（對應使用者策略）：
  1. 擷取恩賜之物 12×10 網格 → 透過 detect_occupied_cells 跳過空白格（< 2ms）。
  2. 逐一對佔用格送出 Ctrl+Alt+C 解析物品（預兆／傳奇／通貨），以 fingerprint 與格子佔位自動去重。
  3. 查詢線上即時市價（Poe2PriceDatabase，自動繁中→英文）並疊加可選自訂規則檔：
       - 價值 >= min_value_exalted（或命中白名單規則）→ 標記為想要商品，依市價由高到低排序。
  4. 行動決策：
       - 安全試跑模式（dry_run=True）：只掃描、查價與回報建議動作，完全不點擊購買／延後／重骰。
       - 實戰自動模式（dry_run=False）：
           * 非最後一頁（還有重骰且 defer_first=True）：優先點擊「延後（Defer）」保留貢禮供後續刷新；
             若商品便宜於 buy_now_max_exalted 且使用者有勾選才直接買。
           * 最後一頁（重骰用盡或按鈕灰掉）：依最高價值優先直買；直買後仍留在格內的（貢禮不足）再自動切 Defer 延後！
           * 點擊刷新頁（Reroll）→ 偵測網格畫面變化 → 循環直到最後一頁。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable, Optional

import cv2
import mss
import numpy as np

from core.constants import BUTTON_NAME_TO_CONST
from core.display_utils import resolve_capture_rect
from core.grid_layout import (
    REF_SCREEN_H,
    REF_SCREEN_W,
    RITUAL_BOTTOM_BTN_1080,
    RITUAL_DEFER_BTN_1080,
    RITUAL_GAMEPAD_CONFIRM_ACCEPT_1080,
    RITUAL_GAMEPAD_CONFIRM_DIALOG_1080,
    RITUAL_GAMEPAD_DEFER_BTN_1080,
    RITUAL_GAMEPAD_GRID_1080,
    RITUAL_GAMEPAD_P2_DEFER_BTN_1080,
    RITUAL_GAMEPAD_P2_GRID_1080,
    RITUAL_GAMEPAD_P2_REROLL_BTN_1080,
    RITUAL_GAMEPAD_P2_TRIBUTE_BAR_1080,
    RITUAL_GAMEPAD_REROLL_BTN_1080,
    RITUAL_GAMEPAD_TRIBUTE_ACCEPT_1080,
    RITUAL_GAMEPAD_TRIBUTE_BAR_1080,
    RITUAL_GRID_1080,
    RITUAL_REROLL_BTN_1080,
    RITUAL_TRIBUTE_BAR_1080,
    GridRect,
    detect_occupied_cells,
    scale_grid_to_screen,
    scale_point_to_screen,
)
from core.item_parser import ItemRule, ParsedItem, evaluate_item_rules, parse_poe2_item
from core.mk_automation import MKAutomationController, SafetyAbortError
from core.poe2_price_db import Poe2PriceDatabase, PriceEntry

logger = logging.getLogger(__name__)

# 常見物品種類在 12×10 網格中的估計佔位（僅用於加速略過同一件多格大裝備）
_CLASS_FOOTPRINT_HINT: dict[str, tuple[int, int]] = {
    "預兆": (1, 1),
    "Omen": (1, 1),
    "通貨": (1, 1),
    "Currency": (1, 1),
    "戒指": (1, 1),
    "Rings": (1, 1),
    "項鍊": (1, 1),
    "Amulets": (1, 1),
    "珠寶": (1, 1),
    "Jewels": (1, 1),
    "頭部": (2, 2),
    "Helmets": (2, 2),
    "手套": (2, 2),
    "Gloves": (2, 2),
    "鞋子": (2, 2),
    "Boots": (2, 2),
    "腰帶": (2, 1),
    "Belts": (2, 1),
    "藥劑": (1, 2),
    "Flasks": (1, 2),
    "胸甲": (2, 3),
    "Body Armours": (2, 3),
}


@dataclass
class RitualBotConfig:
    """祭祀自動選貨參數設定。"""

    min_value_exalted: float = 30.0          # 低於此 Exalted 價值略過
    defer_first: bool = True                 # 有刷新次數時優先 Defer，最後一頁再依最高價直買
    max_rerolls: int = 0                     # 0 = 不設上限（自動刷到重骰鈕變灰為止）；>0 = 自訂上限
    dry_run: bool = True                     # 安全試跑：僅掃描估價與標記建議，不點擊買／延後／刷新
    tribute_to_king_at_end: bool = True      # 全部結束後自動點擊下方「向王上貢」把剩餘貢禮花完
    include_uniques: bool = True             # 是否納入傳奇裝備
    include_omens_currency: bool = True      # 是否納入預兆與通貨
    whitelist_names: tuple[str, ...] = ()    # 必選白名單（繁中或英文關鍵字，高於門檻判斷）
    blacklist_names: tuple[str, ...] = ()    # 必略過黑名單（最高優先排除）
    control_mode: str = "kb_mouse"           # "kb_mouse"（鍵鼠模式）| "gamepad"（手把模式）
    gamepad_target_players: str = "auto_both"  # "auto_both"（自動雙人）| "p1" | "p2"
    gamepad_hold_reroll_sec: float = 0.85    # 手把模式按住 Y 重骰時間（秒）
    gamepad_step_delay_sec: float = 0.095    # 手把模式每次 D-Pad 移動後畫面穩定等待（秒）
    capture_target: str = "auto"
    game_window_keyword: str = "Path of Exile"
    require_game_focus: bool = True
    failsafe_move_px: float = 40.0
    scan_delay_sec: float = 0.035
    action_delay_sec: float = 0.14
    reroll_wait_sec: float = 0.55


@dataclass(frozen=True)
class RitualEvaluatedItem:
    """單一件祭祀商品的掃描、估價與決策結果。"""

    page: int
    col: int
    row: int
    screen_pos: tuple[int, int]
    item: ParsedItem
    name_en: str
    price: Optional[PriceEntry]
    unit_exalted: float
    total_exalted: float
    total_divine: float
    decision: str         # "defer" | "buy" | "skip"
    reason: str
    executed: str = ""    # "dry_run" | "deferred" | "bought" | "deferred_fallback" | "skipped"
    footprint_cells: tuple[tuple[int, int], ...] = ()
    player_label: str = ""  # ""（鍵鼠）| "P1" | "P2"


@dataclass
class RitualRunReport:
    """整趟祭祀自動選貨回報摘要。"""

    pages_scanned: int = 0
    items_scanned: int = 0
    items_wanted: int = 0
    bought_count: int = 0
    deferred_count: int = 0
    tributed_to_king: bool = False
    aborted_reason: str = ""
    records: list[RitualEvaluatedItem] = field(default_factory=list)


def _grab_rect_bgr(rect: dict[str, int]) -> np.ndarray:
    with mss.mss() as sct:
        raw = sct.grab(rect)
        return np.ascontiguousarray(np.array(raw)[:, :, :3])


def is_reroll_button_available(
    frame_bgr: np.ndarray,
    btn_pos_in_frame: tuple[int, int],
    *,
    radius: int = 18,
) -> bool:
    """
    判斷祭祀上方「重骰」按鈕是否仍可按（亮金／暖橘高飽和度 = 可刷新；暗灰低飽和度 = 次數用完或貢禮不足）。
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    h, w = frame_bgr.shape[:2]
    cx, cy = btn_pos_in_frame
    x1, y1 = max(0, cx - radius), max(0, cy - radius)
    x2, y2 = min(w, cx + radius), min(h, cy + radius)
    if x2 <= x1 or y2 <= y1:
        return False
    patch = frame_bgr[y1:y2, x1:x2]
    # 亮暖金／橘色像素：R 明顯高於 B 且有一定亮度
    b = patch[:, :, 0].astype(np.int16)
    g = patch[:, :, 1].astype(np.int16)
    r = patch[:, :, 2].astype(np.int16)
    warm_gold = (r >= 95) & (g >= 65) & ((r - b) >= 35)
    return float(np.mean(warm_gold)) >= 0.08


def is_defer_mode_active(
    frame_bgr: np.ndarray,
    btn_pos_in_frame: tuple[int, int],
    *,
    radius: int = 24,
) -> bool:
    """
    判斷祭祀右上「延後（沙漏）」按鈕是否處於開啟狀態（開啟時按鈕外框與圖示呈深紅光；關閉時為暖金色）。
    實測 ritual.png = 0.000、ritual4.png = 0.307。
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    h, w = frame_bgr.shape[:2]
    cx, cy = btn_pos_in_frame
    x1, y1 = max(0, cx - radius), max(0, cy - radius)
    x2, y2 = min(w, cx + radius), min(h, cy + radius)
    if x2 <= x1 or y2 <= y1:
        return False
    patch = frame_bgr[y1:y2, x1:x2]
    b = patch[:, :, 0].astype(np.int16)
    g = patch[:, :, 1].astype(np.int16)
    r = patch[:, :, 2].astype(np.int16)
    crimson = (r >= 100) & ((r - g) >= 50) & ((r - b) >= 45)
    return float(np.mean(crimson)) >= 0.08


def count_gold_selection_pixels(crop_bgr: np.ndarray) -> int:
    """統計延後模式點選物品後出現的亮金色四角選取框像素數。"""
    if crop_bgr is None or crop_bgr.size == 0:
        return 0
    b = crop_bgr[:, :, 0].astype(np.int16)
    g = crop_bgr[:, :, 1].astype(np.int16)
    r = crop_bgr[:, :, 2].astype(np.int16)
    gold = (r >= 165) & (g >= 135) & ((r - b) >= 65)
    return int(np.count_nonzero(gold))


def detect_gamepad_cursor_cell(
    frame_bgr: np.ndarray,
    grid: GridRect,
    *,
    frame_origin: tuple[int, int] = (0, 0),
    cursor_color: str = "yellow",
    min_score: float = 0.14,
) -> Optional[tuple[int, int]]:
    """
    手把模式視覺偵測目前選取框 [ ] 所在的 (col, row)：
      - P1（左側面板）：cursor_color="yellow"（暖金黃框，實測 main.png=(6,6) 0.435、1.png=(0,7) 0.469）
      - P2（右側面板）：cursor_color="cyan"（青藍框，實測 p2.png=(7,7) 0.540）
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return None
    fh, fw = frame_bgr.shape[:2]
    ox, oy = int(frame_origin[0]), int(frame_origin[1])
    x0 = max(0, int(round(grid.left)) - ox)
    y0 = max(0, int(round(grid.top)) - oy)
    x1 = min(fw, int(round(grid.left + grid.width)) - ox)
    y1 = min(fh, int(round(grid.top + grid.height)) - oy + 4)
    if x1 <= x0 or y1 <= y0:
        return None

    roi = frame_bgr[y0:y1, x0:x1]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    if cursor_color == "cyan":
        mask = (
            (hsv[:, :, 0] >= 75)
            & (hsv[:, :, 0] <= 110)
            & (hsv[:, :, 1] >= 80)
            & (hsv[:, :, 2] >= 100)
        )
    else:
        mask = (
            (hsv[:, :, 0] >= 16)
            & (hsv[:, :, 0] <= 38)
            & (hsv[:, :, 1] >= 100)
            & (hsv[:, :, 2] >= 155)
        )

    best_score = 0.0
    best_cell: Optional[tuple[int, int]] = None
    rh, rw = mask.shape[:2]
    for r in range(grid.rows):
        for c in range(grid.cols):
            cx1, cy1, cx2, cy2 = grid.cell_box(c, r)
            lx1 = max(0, cx1 - ox - x0)
            ly1 = max(0, cy1 - oy - y0)
            lx2 = min(rw, cx2 - ox - x0)
            ly2 = min(rh, cy2 - oy - y0 + 2)
            if lx2 <= lx1 or ly2 <= ly1:
                continue
            bot_band = mask[max(0, ly2 - 5) : ly2, lx1:lx2]
            mid_y = (ly1 + ly2) // 2
            arm_end = max(mid_y + 1, ly2 - 5)
            l_arm = mask[mid_y:arm_end, lx1 : min(lx2, lx1 + 3)]
            r_arm = mask[mid_y:arm_end, max(lx1, lx2 - 3) : lx2]
            b_s = float(bot_band.mean()) if bot_band.size else 0.0
            lr_s = max(
                float(l_arm.mean()) if l_arm.size else 0.0,
                float(r_arm.mean()) if r_arm.size else 0.0,
            )
            # 真實手把選取框 [ ] 同時具備底線與底線之上的垂直側臂；
            # 純水平金線提示框在底線之上的側臂為 0，強制門檻可 100% 杜絕誤判
            if lr_s < 0.14 or b_s < 0.08:
                continue
            score = b_s * 0.7 + lr_s * 0.3
            if score > best_score:
                best_score = score
                best_cell = (c, r)

    if best_score < min_score:
        return None
    return best_cell


def is_gamepad_ritual_panel_open(
    frame_bgr: np.ndarray,
    grid: GridRect,
    reroll_in_frame: tuple[int, int],
    defer_in_frame: tuple[int, int],
    *,
    frame_origin: tuple[int, int] = (0, 0),
) -> bool:
    """
    判斷手把模式指定玩家（P1 左側或 P2 右側）的祭祀面板是否處於開啟狀態：
    以頂部重骰／延後鈕特徵搭配 12×10 暗格底紋比例綜合判定（避免把右上小地圖誤判成 P2 祭祀面板）。
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    # 若頂部有亮金重骰鈕或暖金／紅光延後沙漏鈕，先取得強正向訊號
    has_top_btn = (
        is_reroll_button_available(frame_bgr, reroll_in_frame)
        or is_reroll_button_available(frame_bgr, defer_in_frame)
        or is_defer_mode_active(frame_bgr, defer_in_frame)
    )
    if not has_top_btn:
        return False

    # 再確認 12×10 網格區域具有暗色格子底紋（排除遊戲大廳／小地圖明亮地形）
    fh, fw = frame_bgr.shape[:2]
    ox, oy = int(frame_origin[0]), int(frame_origin[1])
    x1 = max(0, int(round(grid.left)) - ox)
    y1 = max(0, int(round(grid.top)) - oy)
    x2 = min(fw, int(round(grid.left + grid.width)) - ox)
    y2 = min(fh, int(round(grid.top + grid.height)) - oy)
    if x2 <= x1 or y2 <= y1:
        return False
    patch = frame_bgr[y1:y2, x1:x2]
    dark_ratio = float(np.mean(patch.max(axis=2) < 55))
    return dark_ratio >= 0.45


def _scale_center_rect_in_frame(
    rect_1080: dict[str, int],
    screen_rect: dict[str, int],
    frame_origin: tuple[int, int] = (0, 0),
) -> tuple[int, int, int, int]:
    """將以畫面水平中心為基準的 1080p 矩形縮放至目前影格座標 (x1, y1, x2, y2)，相容 16:9 與 21:9。"""
    sl = float(screen_rect.get("left", 0))
    st = float(screen_rect.get("top", 0))
    sw = float(screen_rect.get("width", REF_SCREEN_W))
    sh = float(screen_rect.get("height", REF_SCREEN_H))
    sy = sh / float(REF_SCREEN_H)
    ox, oy = int(frame_origin[0]), int(frame_origin[1])

    cx_screen = sl + sw * 0.5
    off_x1 = (float(rect_1080["left"]) - REF_SCREEN_W * 0.5) * sy
    off_x2 = (float(rect_1080["left"] + rect_1080["width"]) - REF_SCREEN_W * 0.5) * sy
    x1 = int(round(cx_screen + off_x1)) - ox
    x2 = int(round(cx_screen + off_x2)) - ox
    y1 = int(round(st + float(rect_1080["top"]) * sy)) - oy
    y2 = int(round(st + float(rect_1080["top"] + rect_1080["height"]) * sy)) - oy
    return (x1, y1, x2, y2)


def is_gamepad_confirm_dialog_open(
    frame_bgr: np.ndarray,
    screen_rect: dict[str, int],
    *,
    frame_origin: tuple[int, int] = (0, 0),
) -> bool:
    """
    偵測手把模式中央確認彈窗是否開啟（P1 與 P2 共用正中位置，同時支援「重骰恩賜之物」與「向王上貢」）：
      1. 中央彈窗核心暗底比例 >= 0.65（實測 4/5/6.png=0.834~0.857，其餘=0.319~0.377）
      2. 任一「接受 (A)」按鈕位置外框帶有暖金／金黃或青藍焦點邊框 >= 0.10（實測 4/5/6.png=0.149~0.332，其餘<=0.019）
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    fh, fw = frame_bgr.shape[:2]

    dx1, dy1, dx2, dy2 = _scale_center_rect_in_frame(
        RITUAL_GAMEPAD_CONFIRM_DIALOG_1080, screen_rect, frame_origin
    )
    dx1, dy1 = max(0, dx1), max(0, dy1)
    dx2, dy2 = min(fw, dx2), min(fh, dy2)
    if dx2 - dx1 < 20 or dy2 - dy1 < 20:
        return False
    box_patch = frame_bgr[dy1:dy2, dx1:dx2]
    dark_ratio = float(np.mean(box_patch.max(axis=2) < 42))
    if dark_ratio < 0.65:
        return False

    for btn_rect_1080 in (
        RITUAL_GAMEPAD_CONFIRM_ACCEPT_1080,
        RITUAL_GAMEPAD_TRIBUTE_ACCEPT_1080,
    ):
        bx1, by1, bx2, by2 = _scale_center_rect_in_frame(
            btn_rect_1080, screen_rect, frame_origin
        )
        bx1, by1 = max(0, bx1), max(0, by1)
        bx2, by2 = min(fw, bx2), min(fh, by2)
        if bx2 - bx1 < 16 or by2 - by1 < 12:
            continue
        btn_patch = frame_bgr[by1:by2, bx1:bx2]
        bhsv = cv2.cvtColor(btn_patch, cv2.COLOR_BGR2HSV)
        bw = max(2, min(6, int(round(btn_patch.shape[0] * 0.12))))
        border = np.zeros(btn_patch.shape[:2], dtype=bool)
        border[:bw, :] = True
        border[-bw:, :] = True
        border[:, :bw] = True
        border[:, -bw:] = True
        bp = bhsv[border]
        is_warm_gold = (bp[:, 0] >= 12) & (bp[:, 0] <= 38) & (bp[:, 1] >= 45) & (bp[:, 2] >= 75)
        is_cyan = (bp[:, 0] >= 75) & (bp[:, 0] <= 112) & (bp[:, 1] >= 70) & (bp[:, 2] >= 100)
        if float(np.mean(is_warm_gold | is_cyan)) >= 0.10:
            return True
    return False


def is_gamepad_defer_mode_active(
    frame_bgr: np.ndarray,
    grid: GridRect,
    defer_btn_in_frame: tuple[int, int],
    *,
    frame_origin: tuple[int, int] = (0, 0),
) -> bool:
    """
    手把模式判斷暫緩模式是否開啟：同時檢查右上沙漏紅光與網格左側深紅發光外框。
    實測 main.png/1.png=0.006 (False)、2.png/3.png=0.388 (True)。
    """
    if is_defer_mode_active(frame_bgr, defer_btn_in_frame):
        return True
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    fh, fw = frame_bgr.shape[:2]
    ox, oy = int(frame_origin[0]), int(frame_origin[1])
    gx = int(round(grid.left)) - ox
    gy1 = max(0, int(round(grid.top)) - oy + 6)
    gy2 = min(fh, int(round(grid.top + grid.height)) - oy - 6)
    bx1 = max(0, gx - 7)
    bx2 = min(fw, gx + 2)
    if bx2 <= bx1 or gy2 <= gy1:
        return False
    border = frame_bgr[gy1:gy2, bx1:bx2]
    crimson = (
        (border[:, :, 2] > 95)
        & (border[:, :, 1] < 45)
        & (border[:, :, 0] < 65)
    )
    return float(np.mean(crimson)) >= 0.12


def evaluate_ritual_item(
    item: ParsedItem,
    *,
    price_db: Poe2PriceDatabase,
    config: RitualBotConfig,
    is_final_page: bool,
    custom_rules: Optional[list[ItemRule]] = None,
) -> tuple[str, str, Optional[PriceEntry], float, float]:
    """
    針對單一解析完成的祭祀物品做出決策：(decision, reason, price_entry, total_ex, total_div)。
    decision 為 "defer" | "buy" | "skip"。
    """
    # 1. 類別開關檢查（祭祀主要出預兆／通貨與傳奇）
    is_unique = item.rarity == "unique"
    is_omen_or_cur = item.rarity == "currency" or ("預兆" in item.item_class) or ("omen" in item.item_class.lower())
    if is_unique and not config.include_uniques:
        return ("skip", "已關閉傳奇選取", None, 0.0, 0.0)
    if is_omen_or_cur and not config.include_omens_currency:
        return ("skip", "已關閉預兆／通貨選取", None, 0.0, 0.0)

    # 2. 先查線上即時市價
    price = price_db.lookup_item(item)
    qty = max(1, int(item.stack_size))
    total_ex = (price.price_exalted * qty) if price is not None else 0.0
    total_div = (price.price_divine * qty) if price is not None else 0.0

    # 2.5 使用者介面內建黑名單／白名單（最高優先權，支援繁中與英文子字串）
    en_name = price.name_en if price is not None else price_db.translate_to_english(item.name)
    hay = f"{item.name} {item.base_type} {en_name}".lower()
    for blk in config.blacklist_names:
        tok = blk.strip().lower()
        if tok and tok in hay:
            return ("skip", f"黑名單略過：{blk.strip()}", price, total_ex, total_div)
    for wht in config.whitelist_names:
        tok = wht.strip().lower()
        if tok and tok in hay:
            dec = "buy" if (is_final_page or not config.defer_first) else "defer"
            return (dec, f"白名單必選：{wht.strip()}", price, total_ex, total_div)

    # 3. 檢查自訂規則覆寫（白名單強制選取／跳過）
    if custom_rules:
        rule_hit = evaluate_item_rules(item, custom_rules)
        if rule_hit is not None:
            if rule_hit.action == "skip":
                return ("skip", f"規則略過：{rule_hit.label}", price, total_ex, total_div)
            if rule_hit.action == "defer":
                return ("defer", f"規則延後：{rule_hit.label}", price, total_ex, total_div)
            if rule_hit.action == "buy":
                return ("buy", f"規則直買：{rule_hit.label}", price, total_ex, total_div)
            # buy_or_defer：依是否最後一頁與 defer_first 決定
            dec = "buy" if (is_final_page or not config.defer_first) else "defer"
            return (dec, f"規則命中：{rule_hit.label}", price, total_ex, total_div)

    # 4. 依線上估價與門檻決策
    if price is None:
        return ("skip", "資料庫無估價", None, 0.0, 0.0)

    if total_ex < float(config.min_value_exalted):
        return (
            "skip",
            f"低於門檻 ({total_ex:.1f} < {config.min_value_exalted:.0f} Ex)",
            price,
            total_ex,
            total_div,
        )

    if is_final_page or not config.defer_first:
        return (
            "buy",
            f"達標直買 ({total_div:.2f} Div / {total_ex:.0f} Ex)",
            price,
            total_ex,
            total_div,
        )
    return (
        "defer",
        f"優先延後 ({total_div:.2f} Div / {total_ex:.0f} Ex)",
        price,
        total_ex,
        total_div,
    )


class RitualBot:
    """
    POE2 恩賜之物全自動掃描與選貨控制器（支援安全 Dry-Run 與實戰自動 Defer→Buy→Reroll 循環）。
    """

    def __init__(
        self,
        *,
        price_db: Poe2PriceDatabase,
        config: RitualBotConfig,
        custom_rules: Optional[list[ItemRule]] = None,
        stop_event: Optional[threading.Event] = None,
        on_status: Optional[Callable[[str], None]] = None,
        on_item_evaluated: Optional[Callable[[RitualEvaluatedItem], None]] = None,
        grab_frame_fn: Optional[Callable[[dict[str, int]], np.ndarray]] = None,
        mk_controller: Optional[MKAutomationController] = None,
        gamepad_manager=None,
        gamepad_index: int = 0,
    ) -> None:
        self.price_db = price_db
        self.config = config
        self.custom_rules = custom_rules or []
        self.stop_event = stop_event or threading.Event()
        self._on_status = on_status
        self._on_item = on_item_evaluated
        self._grab_frame = grab_frame_fn or _grab_rect_bgr
        self._gp = gamepad_manager
        self._gp_index = max(0, int(gamepad_index))
        self._mk = mk_controller or MKAutomationController(
            stop_event=self.stop_event,
            require_game_focus=config.require_game_focus,
            game_window_keyword=config.game_window_keyword,
            failsafe_move_px=config.failsafe_move_px,
        )

    def _emit(self, msg: str) -> None:
        if self._on_status is not None:
            self._on_status(msg)

    def run(self) -> RitualRunReport:
        """執行祭祀掃描與（若非 Dry-Run）自動延後／直買／刷新循環（同時支援鍵鼠與手把模式）。"""
        report = RitualRunReport()
        self._mk.reset_session()

        is_gp = str(self.config.control_mode or "kb_mouse").lower() == "gamepad"
        if is_gp and (not self.config.dry_run) and self._gp is None:
            msg = "手把模式實戰需先點擊左側「▶ 啟動模擬」建立虛擬手把（安全試跑 Dry-Run 可免啟動直接預覽）。"
            report.aborted_reason = msg
            self._emit(f"⚠ {msg}")
            return report

        screen_rect = resolve_capture_rect(
            self.config.capture_target,
            game_keyword=self.config.game_window_keyword,
        )
        frame_origin = (int(screen_rect["left"]), int(screen_rect["top"]))

        # 組裝本次要處理的面板清單（鍵鼠 1 面板；手把可自動同時處理 P1 左側 + P2 右側！）
        if is_gp:
            p1_panel = self._build_gamepad_panel_spec(0, screen_rect, frame_origin)
            p2_panel = self._build_gamepad_panel_spec(1, screen_rect, frame_origin)
            tgt = str(self.config.gamepad_target_players or "auto_both").lower()
            if tgt == "p1":
                panels = [p1_panel]
            elif tgt == "p2":
                panels = [p2_panel]
            else:
                init_frame = self._grab_frame(screen_rect)
                panels = []
                if is_gamepad_ritual_panel_open(
                    init_frame,
                    p1_panel["grid"],
                    p1_panel["reroll_in_frame"],
                    p1_panel["defer_in_frame"],
                    frame_origin=frame_origin,
                ):
                    panels.append(p1_panel)
                if is_gamepad_ritual_panel_open(
                    init_frame,
                    p2_panel["grid"],
                    p2_panel["reroll_in_frame"],
                    p2_panel["defer_in_frame"],
                    frame_origin=frame_origin,
                ):
                    panels.append(p2_panel)
                if not panels:
                    panels = [p2_panel if self._gp_index == 1 else p1_panel]
            if len(panels) == 2:
                self._emit("🎮 偵測到 P1（左）與 P2（右）雙人祭祀面板同時開啟，將依序自動處理 P1 → P2！")
        else:
            grid = scale_grid_to_screen(RITUAL_GRID_1080, screen_rect)
            reroll_pt = scale_point_to_screen(RITUAL_REROLL_BTN_1080, screen_rect, anchor="left")
            defer_pt = scale_point_to_screen(RITUAL_DEFER_BTN_1080, screen_rect, anchor="left")
            bottom_pt = scale_point_to_screen(RITUAL_BOTTOM_BTN_1080, screen_rect, anchor="left")
            panels = [
                {
                    "player_idx": 0,
                    "player_label": "",
                    "cursor_color": "yellow",
                    "grid": grid,
                    "reroll_pt": reroll_pt,
                    "defer_pt": defer_pt,
                    "bottom_pt": bottom_pt,
                    "reroll_in_frame": (reroll_pt[0] - frame_origin[0], reroll_pt[1] - frame_origin[1]),
                    "defer_in_frame": (defer_pt[0] - frame_origin[0], defer_pt[1] - frame_origin[1]),
                    "tribute_bar_1080": RITUAL_TRIBUTE_BAR_1080,
                }
            ]

        try:
            # max_rerolls <= 0 表示不設上限（以 100 頁為防呆上限，實際依重骰鈕亮金／頁面變化停止）
            if self.config.dry_run:
                max_pages = 1
            elif int(self.config.max_rerolls) <= 0:
                max_pages = 100
            else:
                max_pages = 1 + int(self.config.max_rerolls)

            for panel in panels:
                self._gp_index = int(panel["player_idx"])
                self._active_cursor_color = str(panel["cursor_color"])
                p_lbl: str = str(panel["player_label"])
                p_prefix = f"[{p_lbl}] " if p_lbl else ""
                grid = panel["grid"]
                reroll_pt = panel["reroll_pt"]
                defer_pt = panel["defer_pt"]
                bottom_pt = panel["bottom_pt"]
                reroll_in_frame = panel["reroll_in_frame"]
                defer_in_frame = panel["defer_in_frame"]
                tribute_bar_1080 = panel["tribute_bar_1080"]

                for page_idx in range(1, max_pages + 1):
                    self._mk.check_safety()
                    self._emit(f"{p_prefix}正在擷取第 {page_idx} 頁恩賜之物畫面…")
                    frame = self._grab_frame(screen_rect)

                    can_reroll = (
                        (not self.config.dry_run)
                        and (page_idx < max_pages)
                        and is_reroll_button_available(frame, reroll_in_frame)
                    )
                    is_final_page = not can_reroll

                    page_items = self._scan_current_page(
                        frame,
                        grid,
                        frame_origin=frame_origin,
                        page_idx=page_idx,
                        is_final_page=is_final_page,
                        player_label=p_lbl,
                    )
                    report.pages_scanned += 1
                    report.items_scanned += len(page_items)

                    # 依總價由高到低排序，優先保住最貴的商品
                    wanted = sorted(
                        [x for x in page_items if x.decision in ("buy", "defer")],
                        key=lambda x: x.total_exalted,
                        reverse=True,
                    )
                    report.items_wanted += len(wanted)

                    if self.config.dry_run:
                        for rec in page_items:
                            marked = RitualEvaluatedItem(
                                **{**rec.__dict__, "executed": "dry_run"}
                            )
                            report.records.append(marked)
                            if self._on_item is not None:
                                self._on_item(marked)
                        self._emit(
                            f"{p_prefix}安全試跑完成：共掃描 {len(page_items)} 件，命中 {len(wanted)} 件高價品（未執行點擊）。"
                        )
                        break

                    # 實戰執行：先通知 skipped 紀錄，再處理 wanted
                    for rec in page_items:
                        if rec.decision == "skip":
                            marked = RitualEvaluatedItem(
                                **{**rec.__dict__, "executed": "skipped"}
                            )
                            report.records.append(marked)
                            if self._on_item is not None:
                                self._on_item(marked)

                    if wanted:
                        if is_gp:
                            self._execute_gamepad_page_actions(
                                wanted,
                                grid=grid,
                                defer_in_frame=defer_in_frame,
                                tribute_bar_1080=tribute_bar_1080,
                                screen_rect=screen_rect,
                                frame_origin=frame_origin,
                                report=report,
                            )
                        else:
                            self._execute_page_actions(
                                wanted,
                                grid=grid,
                                defer_pt=defer_pt,
                                bottom_pt=bottom_pt,
                                defer_in_frame=defer_in_frame,
                                tribute_bar_1080=tribute_bar_1080,
                                screen_rect=screen_rect,
                                frame_origin=frame_origin,
                                report=report,
                            )

                    if is_final_page:
                        break

                    # 刷新（Reroll）並驗證畫面是否確實刷新
                    before_grid = self._crop_grid(frame, grid, frame_origin)
                    if is_gp:
                        self._ensure_gamepad_defer_mode(
                            False,
                            grid=grid,
                            defer_in_frame=defer_in_frame,
                            screen_rect=screen_rect,
                            frame_origin=frame_origin,
                        )
                        self._emit(f"{p_prefix}第 {page_idx} 頁完成，按住 Y 刷新下一頁（Reroll）…")
                        self._gp_press_and_hold(
                            "Y",
                            hold_sec=self.config.gamepad_hold_reroll_sec,
                            wait_sec=0.14,
                        )
                        self._gp_confirm_modal_dialog(
                            action_label="重骰",
                            post_wait_sec=self.config.reroll_wait_sec,
                            screen_rect=screen_rect,
                            frame_origin=frame_origin,
                            p_prefix=p_prefix,
                        )
                    else:
                        self._emit(f"{p_prefix}第 {page_idx} 頁完成，正在刷新下一頁（Reroll）…")
                        self._mk.click(reroll_pt[0], reroll_pt[1], button="left")
                        self._mk.sleep_jitter(self.config.reroll_wait_sec)
                    after_frame = self._grab_frame(screen_rect)
                    after_grid = self._crop_grid(after_frame, grid, frame_origin)
                    if before_grid.shape == after_grid.shape:
                        changed_ratio = float(
                            np.mean(
                                np.abs(
                                    after_grid.astype(np.int16) - before_grid.astype(np.int16)
                                )
                                > 15
                            )
                        )
                        if changed_ratio < 0.004:
                            self._emit(f"{p_prefix}偵測到頁面未刷新（可能無剩餘刷新次數或貢禮不足），結束本玩家循環。")
                            break

                # 該玩家全部頁面完成後：自動「向王上貢」花完剩餘貢禮
                if not self.config.dry_run and self.config.tribute_to_king_at_end:
                    if is_gp:
                        self._ensure_gamepad_defer_mode(
                            False,
                            grid=grid,
                            defer_in_frame=defer_in_frame,
                            screen_rect=screen_rect,
                            frame_origin=frame_origin,
                        )
                        self._emit(f"{p_prefix}正在按 LB「向王上貢」花完剩餘貢禮…")
                        self._gp_press_and_hold("LB", hold_sec=0.09, wait_sec=0.14)
                        self._gp_confirm_modal_dialog(
                            action_label="向王上貢",
                            post_wait_sec=self.config.action_delay_sec,
                            screen_rect=screen_rect,
                            frame_origin=frame_origin,
                            p_prefix=p_prefix,
                        )
                    else:
                        self._ensure_defer_mode(
                            False,
                            defer_pt=defer_pt,
                            defer_in_frame=defer_in_frame,
                            screen_rect=screen_rect,
                        )
                        self._emit("正在點擊下方「向王上貢」花完剩餘貢禮…")
                        self._mk.click(bottom_pt[0], bottom_pt[1], button="left")
                        self._mk.sleep_jitter(self.config.action_delay_sec)
                    report.tributed_to_king = True

            if not self.config.dry_run:
                trib_txt = " · 已向王上貢" if report.tributed_to_king else ""
                self._emit(
                    f"祭祀處理完成（共 {report.pages_scanned} 頁 · "
                    f"直買 {report.bought_count} · 延後 {report.deferred_count}{trib_txt}）。"
                )
        except SafetyAbortError as exc:
            report.aborted_reason = str(exc)
            self._emit(f"⚠ {exc}")
        except Exception as exc:
            report.aborted_reason = str(exc)
            logger.exception("[RitualBot] 執行發生例外")
            self._emit(f"✕ 發生錯誤：{exc}")

        return report

    @staticmethod
    def _build_gamepad_panel_spec(
        player_idx: int,
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
    ) -> dict:
        if player_idx == 1:
            grid = scale_grid_to_screen(RITUAL_GAMEPAD_P2_GRID_1080, screen_rect)
            reroll_pt = scale_point_to_screen(
                RITUAL_GAMEPAD_P2_REROLL_BTN_1080, screen_rect, anchor="right"
            )
            defer_pt = scale_point_to_screen(
                RITUAL_GAMEPAD_P2_DEFER_BTN_1080, screen_rect, anchor="right"
            )
            tribute_bar = RITUAL_GAMEPAD_P2_TRIBUTE_BAR_1080
            color = "cyan"
            label = "P2"
        else:
            grid = scale_grid_to_screen(RITUAL_GAMEPAD_GRID_1080, screen_rect)
            reroll_pt = scale_point_to_screen(
                RITUAL_GAMEPAD_REROLL_BTN_1080, screen_rect, anchor="left"
            )
            defer_pt = scale_point_to_screen(
                RITUAL_GAMEPAD_DEFER_BTN_1080, screen_rect, anchor="left"
            )
            tribute_bar = RITUAL_GAMEPAD_TRIBUTE_BAR_1080
            color = "yellow"
            label = "P1"
        return {
            "player_idx": player_idx,
            "player_label": label,
            "cursor_color": color,
            "grid": grid,
            "reroll_pt": reroll_pt,
            "defer_pt": defer_pt,
            "bottom_pt": (0, 0),
            "reroll_in_frame": (reroll_pt[0] - frame_origin[0], reroll_pt[1] - frame_origin[1]),
            "defer_in_frame": (defer_pt[0] - frame_origin[0], defer_pt[1] - frame_origin[1]),
            "tribute_bar_1080": tribute_bar,
        }

    def _scan_current_page(
        self,
        frame: np.ndarray,
        grid: GridRect,
        *,
        frame_origin: tuple[int, int],
        page_idx: int,
        is_final_page: bool,
        player_label: str = "",
    ) -> list[RitualEvaluatedItem]:
        occupied = detect_occupied_cells(frame, grid, frame_origin=frame_origin)
        if not occupied:
            self._emit(f"第 {page_idx} 頁未偵測到任何物品格。")
            return []

        self._emit(f"第 {page_idx} 頁偵測到 {len(occupied)} 個有物格，開始快速查價…")
        visited_cells: set[tuple[int, int]] = set()
        seen_fingerprints: set[str] = set()
        results: list[RitualEvaluatedItem] = []

        # 由左至右、由上至下掃描，確保每件多格物品第一個碰到的必是左上格
        ordered = sorted(occupied, key=lambda cr: (cr[0], cr[1]))
        for col, row in ordered:
            if (col, row) in visited_cells:
                continue
            visited_cells.add((col, row))
            cx, cy = grid.cell_center(col, row)
            raw = self._mk.copy_item_at(cx, cy, detailed=True, retries=2)
            self._mk.sleep_jitter(self.config.scan_delay_sec)
            if not raw:
                continue
            item = parse_poe2_item(raw)
            if item is None:
                continue
            if item.fingerprint in seen_fingerprints:
                continue
            seen_fingerprints.add(item.fingerprint)

            # 若已知多格尺寸（如 2×2 頭盔／靴子），預先標記覆蓋格加速掃描並記錄佔格範圍
            fp_hint = _CLASS_FOOTPRINT_HINT.get(item.item_class)
            fp_cells: list[tuple[int, int]] = [(col, row)]
            if fp_hint is not None:
                fw_c, fh_r = fp_hint
                fp_cells = []
                for dc in range(fw_c):
                    for dr in range(fh_r):
                        cell_cr = (col + dc, row + dr)
                        visited_cells.add(cell_cr)
                        if cell_cr[0] < grid.cols and cell_cr[1] < grid.rows:
                            fp_cells.append(cell_cr)

            decision, reason, price, total_ex, total_div = evaluate_ritual_item(
                item,
                price_db=self.price_db,
                config=self.config,
                is_final_page=is_final_page,
                custom_rules=self.custom_rules,
            )
            name_en = price.name_en if price is not None else self.price_db.translate_to_english(item.name)
            unit_ex = price.price_exalted if price is not None else 0.0
            results.append(
                RitualEvaluatedItem(
                    page=page_idx,
                    col=col,
                    row=row,
                    screen_pos=(cx, cy),
                    item=item,
                    name_en=name_en,
                    price=price,
                    unit_exalted=unit_ex,
                    total_exalted=total_ex,
                    total_divine=total_div,
                    decision=decision,
                    reason=reason,
                    footprint_cells=tuple(fp_cells),
                    player_label=player_label,
                )
            )
        return results

    # ── 手把模式（Gamepad Mode）閉環視覺定位與虛擬手把操作 ────────────────

    def _gp_press_and_hold(
        self,
        button_name: str,
        *,
        hold_sec: float = 0.055,
        wait_sec: float = 0.12,
    ) -> None:
        """透過虛擬手把安全按下並放開指定按鍵（受 stop_event 與安全閥保護）。"""
        self._mk.check_safety()
        if self._gp is None:
            raise RuntimeError("虛擬手把管理器尚未初始化。")
        btn_enum = BUTTON_NAME_TO_CONST[button_name]
        self._gp.press_button(self._gp_index, btn_enum)
        try:
            self._mk.sleep_jitter(hold_sec, jitter_ratio=0.05)
        finally:
            try:
                self._gp.release_button(self._gp_index, btn_enum)
            except Exception:
                pass
        if wait_sec > 0:
            self._mk.sleep_jitter(wait_sec, jitter_ratio=0.08)

    def _gp_confirm_modal_dialog(
        self,
        *,
        action_label: str,
        post_wait_sec: float,
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
        p_prefix: str = "",
    ) -> bool:
        """
        手把模式長按 Y（重骰）或按 LB（向王上貢）後，若彈出中央確認窗（P1/P2 共用位置，
        預設焦點在左側「接受 (A)」），自動按下對應玩家的 A 鍵確認並驗證彈窗關閉。
        """
        confirmed = False
        for _ in range(5):
            self._mk.check_safety()
            chk = self._grab_frame(screen_rect)
            if is_gamepad_confirm_dialog_open(chk, screen_rect, frame_origin=frame_origin):
                self._emit(f"{p_prefix}偵測到{action_label}確認窗，按 A「接受」確認…")
                self._gp_press_and_hold("A", hold_sec=0.07, wait_sec=0.20)
                confirmed = True
                # 若第一次 A 鍵剛好落在彈窗淡入動畫期間未吃到，補按一次
                chk2 = self._grab_frame(screen_rect)
                if is_gamepad_confirm_dialog_open(chk2, screen_rect, frame_origin=frame_origin):
                    self._gp_press_and_hold("A", hold_sec=0.07, wait_sec=0.20)
                break
            self._mk.sleep_jitter(0.09, jitter_ratio=0.08)

        if post_wait_sec > 0:
            self._mk.sleep_jitter(post_wait_sec, jitter_ratio=0.1)
        return confirmed

    def _park_mouse_outside_ritual(
        self, grid: GridRect, screen_rect: dict[str, int]
    ) -> None:
        """將滑鼠停靠至畫面正上方中央空隙（同時遠離 P1 左側與 P2 右側祭祀面板，避免遮擋手把游標）。"""
        sl = int(screen_rect.get("left", 0))
        st = int(screen_rect.get("top", 0))
        sw = int(screen_rect.get("width", 1920))
        park_x = sl + sw // 2
        park_y = st + 60
        self._mk.move_to(park_x, park_y, jitter_px=0)
        self._mk.sleep_jitter(0.03, jitter_ratio=0.0)

    def _ensure_gamepad_defer_mode(
        self,
        want_active: bool,
        *,
        grid: GridRect,
        defer_in_frame: tuple[int, int],
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
        cancel_with_b: bool = True,
    ) -> bool:
        """
        確保手把模式處於（或離開）暫緩模式：
          - 開啟暫緩：按 RB
          - 取消退出暫緩：按 B（避免誤送出確認）
        """
        for _ in range(3):
            chk = self._grab_frame(screen_rect)
            active = is_gamepad_defer_mode_active(
                chk, grid, defer_in_frame, frame_origin=frame_origin
            )
            if active == want_active:
                return True
            if want_active:
                self._gp_press_and_hold("RB", hold_sec=0.06, wait_sec=0.16)
            else:
                self._gp_press_and_hold(
                    "B" if cancel_with_b else "RB", hold_sec=0.06, wait_sec=0.16
                )
        chk = self._grab_frame(screen_rect)
        return (
            is_gamepad_defer_mode_active(
                chk, grid, defer_in_frame, frame_origin=frame_origin
            )
            == want_active
        )

    @staticmethod
    def _matches_target_item(copied_text: Optional[str], target: ParsedItem) -> bool:
        if not copied_text:
            return False
        parsed = parse_poe2_item(copied_text)
        if parsed is None:
            return False
        if parsed.fingerprint == target.fingerprint:
            return True
        return bool(
            parsed.name
            and parsed.name == target.name
            and parsed.item_class == target.item_class
        )

    def _confirm_focused_item(self, rec: RitualEvaluatedItem) -> bool:
        """透過 Ctrl+Alt+C 驗證目前手把黃框是否真的停在目標物品上（防誤買／誤延後）。"""
        raw = self._mk.copy_focused_item(detailed=True, retries=2)
        return self._matches_target_item(raw, rec.item)

    def _pull_gamepad_cursor_into_grid(
        self,
        *,
        grid: GridRect,
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
        cursor_color: str,
    ) -> Optional[tuple[int, int]]:
        """
        確保手把選取框進入 12×10 祭祀網格內：
          - 情況 A：已在網格內 → 0 次按鍵立即回傳
          - 情況 B：剛做完滑鼠查價（手把框休眠）或停在頂部 (i)／重骰／暫緩圖示 → 1 次 D-PAD DOWN 即落回網格第 0 列
          - 情況 C：停在下方 5 列背包或「向王上貢／暫緩道具」按鈕 → 最多連續 8 次 D-PAD UP 逐列爬回網格第 9 列
          - 情況 D：萬一爬過頭到頂部標題 → 再以最多 2 次 D-PAD DOWN 落回網格
        """
        recovery_seq: tuple[Optional[str], ...] = (
            None,
            "D-PAD DOWN",
            "D-PAD UP",
            "D-PAD UP",
            "D-PAD UP",
            "D-PAD UP",
            "D-PAD UP",
            "D-PAD UP",
            "D-PAD UP",
            "D-PAD UP",
            "D-PAD DOWN",
            "D-PAD DOWN",
        )
        for btn in recovery_seq:
            self._mk.check_safety()
            if btn is not None:
                self._gp_press_and_hold(
                    btn, hold_sec=0.05, wait_sec=self.config.gamepad_step_delay_sec
                )
            f = self._grab_frame(screen_rect)
            cur = detect_gamepad_cursor_cell(
                f, grid, frame_origin=frame_origin, cursor_color=cursor_color
            )
            if cur is not None:
                return cur
        return None

    def _navigate_gamepad_cursor_to_item(
        self,
        rec: RitualEvaluatedItem,
        *,
        grid: GridRect,
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
        max_steps: int = 32,
    ) -> bool:
        """
        閉環視覺導航：每次按十字鍵前後都截圖定位選取框 [ ] 座標，
        移至目標物品覆蓋區域後，再以 Ctrl+Alt+C 二次核對品名，100% 確認位置正確才放行操作。
        """
        fp_cells = list(rec.footprint_cells) if rec.footprint_cells else [(rec.col, rec.row)]
        fp_set = set(fp_cells)
        # 手把選取框底邊繪於物品最底列，因此以佔格最底最左格為導航目標錨點
        target_col = min(c for c, _ in fp_cells)
        target_row = max(r for _, r in fp_cells)

        self._park_mouse_outside_ritual(grid, screen_rect)

        cursor_color = getattr(self, "_active_cursor_color", "yellow")
        cur = self._pull_gamepad_cursor_into_grid(
            grid=grid,
            screen_rect=screen_rect,
            frame_origin=frame_origin,
            cursor_color=cursor_color,
        )
        if cur is None:
            self._emit(f"⚠ 無法在祭祀網格內定位手把選取框，安全略過：{rec.item.display_title}")
            return False

        last_cur = cur
        stuck_count = 0
        for _ in range(max_steps):
            self._mk.check_safety()
            if cur in fp_set:
                if self._confirm_focused_item(rec):
                    return True
            # 若相鄰 1 格內且品名已完全命中（多格大裝實際寬高大於預設估算），直接確認成功
            if abs(cur[0] - rec.col) <= 2 and abs(cur[1] - rec.row) <= 3:
                if self._confirm_focused_item(rec):
                    return True

            dx = target_col - cur[0]
            dy = target_row - cur[1]

            if stuck_count >= 2:
                # 跨多格障礙物卡住時，向垂直方向試探一步繞過
                step_btn = (
                    ("D-PAD DOWN" if dy >= 0 else "D-PAD UP")
                    if abs(dx) >= abs(dy)
                    else ("D-PAD RIGHT" if dx >= 0 else "D-PAD LEFT")
                )
                stuck_count = 0
            elif abs(dx) >= abs(dy) and dx != 0:
                step_btn = "D-PAD RIGHT" if dx > 0 else "D-PAD LEFT"
            elif dy != 0:
                step_btn = "D-PAD DOWN" if dy > 0 else "D-PAD UP"
            else:
                # 座標已重合但 Ctrl+Alt+C 還沒對上：微調往上方主格靠攏確認
                step_btn = "D-PAD UP" if cur[1] > rec.row else "D-PAD LEFT"

            self._gp_press_and_hold(
                step_btn, hold_sec=0.05, wait_sec=self.config.gamepad_step_delay_sec
            )
            f = self._grab_frame(screen_rect)
            nxt = detect_gamepad_cursor_cell(
                f, grid, frame_origin=frame_origin, cursor_color=cursor_color
            )
            if nxt is None:
                # 游標意外滑出網格（例如往下滑進背包），立刻反方向拉回
                reverse_map = {
                    "D-PAD DOWN": "D-PAD UP",
                    "D-PAD UP": "D-PAD DOWN",
                    "D-PAD RIGHT": "D-PAD LEFT",
                    "D-PAD LEFT": "D-PAD RIGHT",
                }
                self._gp_press_and_hold(
                    reverse_map[step_btn],
                    hold_sec=0.05,
                    wait_sec=self.config.gamepad_step_delay_sec,
                )
                f = self._grab_frame(screen_rect)
                nxt = detect_gamepad_cursor_cell(
                    f, grid, frame_origin=frame_origin, cursor_color=cursor_color
                )
                if nxt is None:
                    break
            if nxt == last_cur:
                stuck_count += 1
            else:
                stuck_count = 0
            last_cur = cur
            cur = nxt

        self._emit(f"⚠ 手把導航無法確認停在目標物品上，為防誤操作已略過：{rec.item.display_title}")
        return False

    def _execute_gamepad_page_actions(
        self,
        wanted: list[RitualEvaluatedItem],
        *,
        grid: GridRect,
        defer_in_frame: tuple[int, int],
        tribute_bar_1080: dict[str, int],
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
        report: RitualRunReport,
    ) -> None:
        """
        手把模式完整實戰流程：
          1. 直買：確保不在暫緩模式（若在則按 B）→ 閉環定位＋核對品名 → 短按 Y 購買
          2. 暫緩：按 RB 開暫緩模式 → 逐一閉環定位＋核對品名＋按 A 選取 N 件 → 按 RB 確認暫緩（若 0 件則按 B 取消）
          3. 無法再延後的高價品：確認退出暫緩模式後，閉環定位＋短按 Y 立刻直買防洗掉
        """
        to_buy = [x for x in wanted if x.decision == "buy"]
        to_defer = [x for x in wanted if x.decision == "defer"]

        # 1. 直買（短按 Y）
        failed_buy: list[RitualEvaluatedItem] = []
        if to_buy:
            self._ensure_gamepad_defer_mode(
                False,
                grid=grid,
                defer_in_frame=defer_in_frame,
                screen_rect=screen_rect,
                frame_origin=frame_origin,
            )
        for rec in to_buy:
            self._emit(f"🎮 定位並短按 Y 直買：{rec.item.display_title}（≈ {rec.total_divine:.2f} Div）")
            if not self._navigate_gamepad_cursor_to_item(
                rec, grid=grid, screen_rect=screen_rect, frame_origin=frame_origin
            ):
                failed_buy.append(rec)
                continue
            self._gp_press_and_hold("Y", hold_sec=0.055, wait_sec=max(0.16, self.config.action_delay_sec))

            chk_frame = self._grab_frame(screen_rect)
            still_occ = detect_occupied_cells(chk_frame, grid, frame_origin=frame_origin)
            if (rec.col, rec.row) not in still_occ:
                report.bought_count += 1
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "bought"})
                report.records.append(done)
                if self._on_item is not None:
                    self._on_item(done)
            else:
                failed_buy.append(rec)

        # 2. 暫緩（RB 開啟 → 逐件按 A 選取 N 件 → RB 確認暫緩；若全無法延則 B 取消）
        defer_queue = to_defer + failed_buy
        if not defer_queue:
            return

        self._emit(f"🎮 按 RB 進入暫緩模式，準備選取 {len(defer_queue)} 件高價品…")
        if not self._ensure_gamepad_defer_mode(
            True,
            grid=grid,
            defer_in_frame=defer_in_frame,
            screen_rect=screen_rect,
            frame_origin=frame_origin,
        ):
            self._emit("⚠ 無法確認進入暫緩模式，略過本頁暫緩動作。")
            return

        selected_for_defer: list[RitualEvaluatedItem] = []
        cannot_defer_items: list[RitualEvaluatedItem] = []
        nav_failed_items: list[RitualEvaluatedItem] = []
        try:
            for rec in defer_queue:
                self._emit(f"🎮 定位並按 A 選取暫緩：{rec.item.display_title}（≈ {rec.total_divine:.2f} Div）")
                if not self._navigate_gamepad_cursor_to_item(
                    rec, grid=grid, screen_rect=screen_rect, frame_origin=frame_origin
                ):
                    nav_failed_items.append(rec)
                    continue
                before_f = self._grab_frame(screen_rect)
                self._gp_press_and_hold("A", hold_sec=0.055, wait_sec=max(0.14, self.config.action_delay_sec))
                after_f = self._grab_frame(screen_rect)

                if self._did_defer_selection_succeed(
                    before_f,
                    after_f,
                    grid=grid,
                    screen_rect=screen_rect,
                    frame_origin=frame_origin,
                    tribute_bar_1080=tribute_bar_1080,
                ):
                    selected_for_defer.append(rec)
                else:
                    self._emit(
                        f"⚠ {rec.item.display_title} 無法再暫緩（可能已達暫緩上限或貢禮不足），稍後改短按 Y 直買！"
                    )
                    cannot_defer_items.append(rec)

            if selected_for_defer:
                self._emit(f"🎮 按 RB 確認暫緩 {len(selected_for_defer)} 件物品…")
                self._gp_press_and_hold("RB", hold_sec=0.065, wait_sec=0.25)
                for rec in selected_for_defer:
                    report.deferred_count += 1
                    exec_tag = "deferred_fallback" if rec in failed_buy else "deferred"
                    done = RitualEvaluatedItem(**{**rec.__dict__, "executed": exec_tag})
                    report.records.append(done)
                    if self._on_item is not None:
                        self._on_item(done)
            else:
                self._emit("🎮 無可暫緩物件，按 B 取消暫緩模式…")
                self._gp_press_and_hold("B", hold_sec=0.06, wait_sec=0.16)
        finally:
            try:
                if not self.stop_event.is_set():
                    self._ensure_gamepad_defer_mode(
                        False,
                        grid=grid,
                        defer_in_frame=defer_in_frame,
                        screen_rect=screen_rect,
                        frame_origin=frame_origin,
                        cancel_with_b=True,
                    )
            except SafetyAbortError:
                pass

        # 3. 無法再暫緩的高價品（排除剛買失敗的）→ 短按 Y 立即直買防刷新洗掉
        urgent_buy = [rec for rec in cannot_defer_items if rec not in failed_buy]
        for rec in urgent_buy:
            self._emit(f"🎮 定位並立即短按 Y 直買（無法再延）：{rec.item.display_title}")
            if self._navigate_gamepad_cursor_to_item(
                rec, grid=grid, screen_rect=screen_rect, frame_origin=frame_origin
            ):
                self._gp_press_and_hold("Y", hold_sec=0.055, wait_sec=max(0.16, self.config.action_delay_sec))
            chk_frame = self._grab_frame(screen_rect)
            still_occ = detect_occupied_cells(chk_frame, grid, frame_origin=frame_origin)
            if (rec.col, rec.row) not in still_occ:
                report.bought_count += 1
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "bought_cant_defer"})
            else:
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "failed_defer"})
            report.records.append(done)
            if self._on_item is not None:
                self._on_item(done)

        for rec in cannot_defer_items:
            if rec in failed_buy:
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "failed_defer"})
                report.records.append(done)
                if self._on_item is not None:
                    self._on_item(done)

        for rec in nav_failed_items:
            done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "failed_defer"})
            report.records.append(done)
            if self._on_item is not None:
                self._on_item(done)

    def _ensure_defer_mode(
        self,
        want_active: bool,
        *,
        defer_pt: tuple[int, int],
        defer_in_frame: tuple[int, int],
        screen_rect: dict[str, int],
    ) -> None:
        """透過右上按鈕紅光狀態，確保目前處於（或離開）延後模式。"""
        chk = self._grab_frame(screen_rect)
        active = is_defer_mode_active(chk, defer_in_frame)
        if active != want_active:
            self._mk.click(defer_pt[0], defer_pt[1], button="left")
            self._mk.sleep_jitter(self.config.action_delay_sec)

    def _execute_page_actions(
        self,
        wanted: list[RitualEvaluatedItem],
        *,
        grid: GridRect,
        defer_pt: tuple[int, int],
        bottom_pt: tuple[int, int],
        defer_in_frame: tuple[int, int],
        tribute_bar_1080: dict[str, int],
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
        report: RitualRunReport,
    ) -> None:
        to_buy = [x for x in wanted if x.decision == "buy"]
        to_defer = [x for x in wanted if x.decision == "defer"]

        # 1. 直買（Ctrl+左鍵直接進背包，須先確認不在延後模式）
        failed_buy: list[RitualEvaluatedItem] = []
        if to_buy:
            self._ensure_defer_mode(
                False,
                defer_pt=defer_pt,
                defer_in_frame=defer_in_frame,
                screen_rect=screen_rect,
            )
        for rec in to_buy:
            self._emit(f"Ctrl+左鍵直買：{rec.item.display_title}（≈ {rec.total_divine:.2f} Div）")
            self._mk.click(rec.screen_pos[0], rec.screen_pos[1], button="left", ctrl=True)
            self._mk.sleep_jitter(self.config.action_delay_sec)

            # 檢查該格是否已被買走；若仍存在（貢禮不足）則改排入延後備援！
            chk_frame = self._grab_frame(screen_rect)
            still_occ = detect_occupied_cells(chk_frame, grid, frame_origin=frame_origin)
            if (rec.col, rec.row) not in still_occ:
                report.bought_count += 1
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "bought"})
                report.records.append(done)
                if self._on_item is not None:
                    self._on_item(done)
            else:
                failed_buy.append(rec)

        # 2. 延後（Defer）：點右上進入延後模式 → 逐一點選商品（偵測是否無法再延）→ 點下方「暫緩道具」確認
        defer_queue = to_defer + failed_buy
        if not defer_queue:
            return

        self._emit(f"進入延後模式，點選 {len(defer_queue)} 件高價品並確認「暫緩道具」…")
        self._ensure_defer_mode(
            True,
            defer_pt=defer_pt,
            defer_in_frame=defer_in_frame,
            screen_rect=screen_rect,
        )
        selected_for_defer: list[RitualEvaluatedItem] = []
        cannot_defer_items: list[RitualEvaluatedItem] = []
        try:
            for rec in defer_queue:
                self._emit(f"選取延後：{rec.item.display_title}（≈ {rec.total_divine:.2f} Div）")
                # 先移到該格再抓點擊前影格，確保懸停提示框位置完全一致，不受提示框遮擋干擾
                self._mk.move_to(rec.screen_pos[0], rec.screen_pos[1], jitter_px=2)
                self._mk.sleep_jitter(0.035)
                before_f = self._grab_frame(screen_rect)

                self._mk.click(rec.screen_pos[0], rec.screen_pos[1], button="left", jitter_px=0)
                self._mk.sleep_jitter(max(0.11, self.config.action_delay_sec))
                after_f = self._grab_frame(screen_rect)

                if self._did_defer_selection_succeed(
                    before_f,
                    after_f,
                    grid=grid,
                    screen_rect=screen_rect,
                    frame_origin=frame_origin,
                    tribute_bar_1080=tribute_bar_1080,
                ):
                    selected_for_defer.append(rec)
                else:
                    # 無法再延後（常見：同一物品已延後太多次達上限，已打折到極低價）→ 改排入立即直買！
                    self._emit(
                        f"⚠ {rec.item.display_title} 無法再延後（可能已達延後上限），稍後立刻 Ctrl+左鍵直買！"
                    )
                    cannot_defer_items.append(rec)

            # 僅在確實有勾選到可延後商品時，點擊下方「暫緩道具」一次送出
            if selected_for_defer:
                self._emit(f"點擊下方「暫緩道具」確認延後 {len(selected_for_defer)} 件…")
                self._mk.click(bottom_pt[0], bottom_pt[1], button="left")
                self._mk.sleep_jitter(max(0.2, self.config.action_delay_sec))
                for rec in selected_for_defer:
                    report.deferred_count += 1
                    exec_tag = "deferred_fallback" if rec in failed_buy else "deferred"
                    done = RitualEvaluatedItem(**{**rec.__dict__, "executed": exec_tag})
                    report.records.append(done)
                    if self._on_item is not None:
                        self._on_item(done)
        finally:
            # 確保退出延後模式再進行後續直買或刷新
            try:
                if not self.stop_event.is_set():
                    self._ensure_defer_mode(
                        False,
                        defer_pt=defer_pt,
                        defer_in_frame=defer_in_frame,
                        screen_rect=screen_rect,
                    )
            except SafetyAbortError:
                pass

        # 3. 針對「非最後一頁但無法再延後」的高價品（排除剛剛已經買失敗的），立刻 Ctrl+左鍵直買避免刷新洗掉！
        urgent_buy = [rec for rec in cannot_defer_items if rec not in failed_buy]
        for rec in urgent_buy:
            self._emit(f"立即 Ctrl+左鍵直買（無法再延）：{rec.item.display_title}")
            self._mk.click(rec.screen_pos[0], rec.screen_pos[1], button="left", ctrl=True)
            self._mk.sleep_jitter(self.config.action_delay_sec)
            chk_frame = self._grab_frame(screen_rect)
            still_occ = detect_occupied_cells(chk_frame, grid, frame_origin=frame_origin)
            if (rec.col, rec.row) not in still_occ:
                report.bought_count += 1
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "bought_cant_defer"})
            else:
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "failed_defer"})
            report.records.append(done)
            if self._on_item is not None:
                self._on_item(done)

        # 對於原本直買失敗且延後也失敗（貢禮完全見底）的項目，記錄狀態回報
        for rec in cannot_defer_items:
            if rec in failed_buy:
                done = RitualEvaluatedItem(**{**rec.__dict__, "executed": "failed_defer"})
                report.records.append(done)
                if self._on_item is not None:
                    self._on_item(done)

    @classmethod
    def _did_defer_selection_succeed(
        cls,
        before_frame: np.ndarray,
        after_frame: np.ndarray,
        *,
        grid: GridRect,
        screen_rect: dict[str, int],
        frame_origin: tuple[int, int],
        tribute_bar_1080: Optional[dict[str, int]] = None,
    ) -> bool:
        """
        判斷在延後模式點選該格後是否成功選中（出現亮金選取框，或上方貢禮列出現 (-XX) 變動）。
        """
        if before_frame.shape != after_frame.shape:
            return True
        g_before = cls._crop_grid(before_frame, grid, frame_origin)
        g_after = cls._crop_grid(after_frame, grid, frame_origin)
        gold_delta = count_gold_selection_pixels(g_after) - count_gold_selection_pixels(g_before)
        if gold_delta >= 12:
            return True

        # 同步檢查上方貢禮數字列是否出現 (-XX) 變動
        bar = tribute_bar_1080 or RITUAL_TRIBUTE_BAR_1080
        sy = float(screen_rect.get("height", 1080)) / 1080.0
        tx1 = max(0, int(round(bar["left"] * sy)))
        ty1 = max(0, int(round(bar["top"] * sy)))
        tx2 = min(before_frame.shape[1], tx1 + int(round(bar["width"] * sy)))
        ty2 = min(before_frame.shape[0], ty1 + int(round(bar["height"] * sy)))
        if tx2 > tx1 and ty2 > ty1:
            tb_diff = float(
                np.mean(
                    np.abs(
                        after_frame[ty1:ty2, tx1:tx2].astype(np.int16)
                        - before_frame[ty1:ty2, tx1:tx2].astype(np.int16)
                    )
                    > 20
                )
            )
            if tb_diff >= 0.004:
                return True
        return False

    @staticmethod
    def _crop_grid(
        frame: np.ndarray, grid: GridRect, frame_origin: tuple[int, int]
    ) -> np.ndarray:
        fh, fw = frame.shape[:2]
        ox, oy = frame_origin
        x1 = max(0, int(round(grid.left)) - ox)
        y1 = max(0, int(round(grid.top)) - oy)
        x2 = min(fw, int(round(grid.left + grid.width)) - ox)
        y2 = min(fh, int(round(grid.top + grid.height)) - oy)
        return frame[y1:y2, x1:x2]
