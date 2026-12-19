"""
core/grid_layout.py
POE2 視窗網格座標系統與極速空格濾除器（支援 720p–4K / 21:9 超寬螢幕 / 多螢幕）。

1080p 基準座標已於真實 POE2 截圖（恩賜之物 12×10、背包 12×5）精確校準，
並遵循 POE2「視窗高度等比例縮放 + 左／右緣對齊」規則自動適配所有螢幕解析度。
同時提供「兩點快速校準（左上格中心＋右下格中心）」，方便未來新介面即時自訂。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from core.calibration_store import (
    get_calibrated_grid_1080,
    get_calibrated_point_1080,
)
from core.display_utils import REF_SCREEN_H, REF_SCREEN_W


@dataclass(frozen=True)
class GridSpec:
    """1080p 參考座標系下的 POE2 介面網格規格。"""

    name: str
    cols: int
    rows: int
    left: int
    top: int
    width: int
    height: int
    anchor: str = "left"  # "left"（祭祀／倉庫）| "right"（背包）


@dataclass(frozen=True)
class GridRect:
    """已換算為實際螢幕（或影格）物理像素的網格幾何。"""

    left: float
    top: float
    width: float
    height: float
    cols: int
    rows: int

    @property
    def cell_w(self) -> float:
        return self.width / max(1, self.cols)

    @property
    def cell_h(self) -> float:
        return self.height / max(1, self.rows)

    def cell_center(self, col: int, row: int) -> tuple[int, int]:
        """回傳指定格 (col, row) 的中心物理座標（0-based）。"""
        cx = self.left + (col + 0.5) * self.cell_w
        cy = self.top + (row + 0.5) * self.cell_h
        return (int(round(cx)), int(round(cy)))

    def cell_box(self, col: int, row: int) -> tuple[int, int, int, int]:
        """回傳指定格 (col, row) 的 (x1, y1, x2, y2) 邊界框。"""
        x1 = int(round(self.left + col * self.cell_w))
        y1 = int(round(self.top + row * self.cell_h))
        x2 = int(round(self.left + (col + 1) * self.cell_w))
        y2 = int(round(self.top + (row + 1) * self.cell_h))
        return (x1, y1, x2, y2)

    @classmethod
    def from_two_corners(
        cls,
        top_left_center: tuple[int, int],
        bottom_right_center: tuple[int, int],
        cols: int,
        rows: int,
    ) -> GridRect:
        """
        由使用者點擊「左上角第一格中心」與「右下角最後一格中心」反推整面精確網格。
        """
        c = max(1, int(cols))
        r = max(1, int(rows))
        cw = (
            abs(bottom_right_center[0] - top_left_center[0]) / (c - 1)
            if c > 1
            else 52.7
        )
        ch = (
            abs(bottom_right_center[1] - top_left_center[1]) / (r - 1)
            if r > 1
            else 52.7
        )
        x0 = min(top_left_center[0], bottom_right_center[0]) - 0.5 * cw
        y0 = min(top_left_center[1], bottom_right_center[1]) - 0.5 * ch
        return cls(
            left=x0,
            top=y0,
            width=cw * c,
            height=ch * r,
            cols=c,
            rows=r,
        )


# ── 1080p 實機截圖校準常數 ────────────────────────────────────────────────

# 祭祀視窗「恩賜之物」12×10 網格（實測 User_remarks/ritual.png 校準）
RITUAL_GRID_1080 = GridSpec(
    name="ritual_12x10",
    cols=12,
    rows=10,
    left=306,
    top=266,
    width=632,
    height=527,
    anchor="left",
)

# 玩家右側背包 12×5 網格（實測 User_remarks/ritual.png 校準，右緣對齊相容 21:9）
INVENTORY_GRID_1080 = GridSpec(
    name="inventory_12x5",
    cols=12,
    rows=5,
    left=1271,
    top=590,
    width=632,
    height=263,
    anchor="right",
)

# 左側標準倉庫頁（12×12）與四倍倉（24×24）預設參考範圍（可由兩點校準微調）
STASH_12X12_1080 = GridSpec(
    name="stash_12x12",
    cols=12,
    rows=12,
    left=16,
    top=126,
    width=632,
    height=632,
    anchor="left",
)

STASH_24X24_1080 = GridSpec(
    name="stash_24x24",
    cols=24,
    rows=24,
    left=16,
    top=126,
    width=632,
    height=632,
    anchor="left",
)

# 資料夾內倉庫頁（上方多一層子頁籤列，網格整體下移 34px，實測 folder.png 校準）
STASH_FOLDER_12X12_1080 = GridSpec(
    name="stash_folder_12x12",
    cols=12,
    rows=12,
    left=16,
    top=160,
    width=632,
    height=632,
    anchor="left",
)

STASH_FOLDER_24X24_1080 = GridSpec(
    name="stash_folder_24x24",
    cols=24,
    rows=24,
    left=16,
    top=160,
    width=632,
    height=632,
    anchor="left",
)

# 換界石專用倉庫頁下方 12×8 網格（實測 waystone.png 校準）
WAYSTONE_TAB_12X8_1080 = GridSpec(
    name="waystone_tab_12x8",
    cols=12,
    rows=8,
    left=41,
    top=338,
    width=585,
    height=390,
    anchor="left",
)

# 釘選倉庫頁下拉清單預設 1080p 座標（實測實機截圖文字中心精準校準，每列步距 ~23.7px，可由 UI 一鍵校準覆寫）
STASH_DROPDOWN_TABS_1080: dict[str, tuple[int, int]] = {
    "currency": (760, 104),
    "temp1": (760, 130),
    "temp2": (760, 153),
    "temp3": (760, 177),
    "temp4": (760, 201),
    "temp5": (760, 224),
    "temp6": (760, 248),
    "temp7": (760, 272),
    "waystone_map": (760, 296),
    "ritual": (760, 415),
    "waystone_folder": (760, 582),
}

# 地圖倉內 T1～T16 階級按鈕 1080p 中心座標（2 列 × 8 欄，實測 waystone.png 校準）
WAYSTONE_TIER_SLOTS_1080: dict[int, tuple[int, int]] = {
    **{t: (87 + (t - 1) * 70, 182) for t in range(1, 9)},
    **{t: (87 + (t - 9) * 70, 247) for t in range(9, 17)},
}

# 地圖倉內階級子頁 1～6 按鈕 1080p 中心座標（實測 waystone.png 校準）
WAYSTONE_MAP_SUBTABS_1080: tuple[tuple[int, int], ...] = tuple(
    (184 + i * 60, 319) for i in range(6)
)

# WayStones 資料夾內子頁 1～6 按鈕 1080p 中心座標（實測 folder.png 校準）
WAYSTONE_FOLDER_SUBTABS_1080: tuple[tuple[int, int], ...] = tuple(
    (183 + i * 59, 144) for i in range(6)
)

# 祭祀倉庫頁預兆格 1080p 中心座標（優先列出混沌換界石四預兆槽位，再列其餘預兆槽作為改版備援）
RITUAL_STASH_OMEN_SLOTS_1080: tuple[tuple[int, int], ...] = (
    # 第 4 列右側（混沌石區下方 4 格：混沌數量／稀有度／怪物／效用之兆）
    (344, 424),
    (406, 424),
    (468, 424),
    (530, 424),
    # 第 3 列右側（混沌石區上方 3 格）
    (344, 366),
    (406, 366),
    (468, 366),
    # 其餘預兆槽位（備援掃描）
    (222, 266),
    (369, 266),
    (431, 266),
    (132, 366),
    (194, 366),
    (256, 366),
    (38, 424),
    (163, 424),
    (225, 424),
    (148, 509),
    (210, 509),
    (297, 509),
    (359, 509),
    (447, 509),
    (509, 509),
    (148, 594),
    (210, 594),
    (132, 694),
    (194, 694),
    (256, 694),
    (344, 694),
    (406, 694),
    (468, 694),
    (530, 694),
)

# 通貨倉 1080p 常用做裝通貨與中央置放格中心座標（實測 currency.png 校準，新季若有變動可直接更新此表）
CURRENCY_TAB_SLOTS_1080: dict[str, tuple[int, int]] = {
    "transmute_1": (63, 178),
    "transmute_2": (125, 178),
    "transmute_3": (188, 178),
    "augment_1": (63, 244),
    "augment_2": (125, 244),
    "augment_3": (188, 244),
    "regal_1": (63, 311),
    "regal_2": (125, 311),
    "regal_3": (188, 311),
    "exalted_1": (63, 378),
    "exalted_2": (125, 378),
    "exalted_3": (188, 378),
    "chaos_1": (63, 444),
    "chaos_2": (125, 444),
    "chaos_3": (188, 444),
    "alchemy": (268, 178),
    "vaal": (333, 178),
    "annul": (398, 178),
    "chance": (268, 244),
    "divine": (398, 244),
    "craft_slot": (331, 445),
}

# 祭祀視窗上方與下方按鈕 1080p 中心座標（左緣對齊，實測 ritual.png / ritual4.png 校準）
RITUAL_REROLL_BTN_1080: tuple[int, int] = (384, 222)
RITUAL_DEFER_BTN_1080: tuple[int, int] = (860, 222)
# 下方主確認鈕：延後模式顯示「暫緩道具」，一般模式顯示「向王上貢」
RITUAL_BOTTOM_BTN_1080: tuple[int, int] = (624, 880)
# 上方貢禮數字列（用於偵測延後點選是否觸發 (-XX) 變動）
RITUAL_TRIBUTE_BAR_1080: dict[str, int] = {"left": 460, "top": 195, "width": 350, "height": 50}

# ── 手把模式（Gamepad Mode）祭祀介面 1080p 實測校準常數（User_remarks/Ritual/main.png~3.png & p2.png）──
RITUAL_GAMEPAD_GRID_1080 = GridSpec(
    name="ritual_gamepad_12x10",
    cols=12,
    rows=10,
    left=79,
    top=84,
    width=526,
    height=438,
    anchor="left",
)
RITUAL_GAMEPAD_REROLL_BTN_1080: tuple[int, int] = (146, 50)
RITUAL_GAMEPAD_DEFER_BTN_1080: tuple[int, int] = (539, 50)
RITUAL_GAMEPAD_TRIBUTE_BAR_1080: dict[str, int] = {"left": 188, "top": 26, "width": 308, "height": 46}

# P2 右側雙人同屏祭祀介面（實測 p2.png：水平平移 +1229px，右緣對齊相容 21:9）
RITUAL_GAMEPAD_P2_GRID_1080 = GridSpec(
    name="ritual_gamepad_p2_12x10",
    cols=12,
    rows=10,
    left=1308,
    top=84,
    width=526,
    height=438,
    anchor="right",
)
RITUAL_GAMEPAD_P2_REROLL_BTN_1080: tuple[int, int] = (1375, 50)
RITUAL_GAMEPAD_P2_DEFER_BTN_1080: tuple[int, int] = (1768, 50)
RITUAL_GAMEPAD_P2_TRIBUTE_BAR_1080: dict[str, int] = {"left": 1424, "top": 26, "width": 308, "height": 46}

# 手把模式中央確認彈窗（P1 與 P2 位置完全相同，實測 4.png 重骰與 5/6.png 向王上貢校準，center 對齊相容 21:9）
# 共用暗底核心區（覆蓋 2 行重骰窗與 1 行上貢窗交集）
RITUAL_GAMEPAD_CONFIRM_DIALOG_1080: dict[str, int] = {
    "left": 740,
    "top": 468,
    "width": 440,
    "height": 142,
}
# 2 行「重骰恩賜之物」確認窗左側「接受 (A)」按鈕（4.png）
RITUAL_GAMEPAD_CONFIRM_ACCEPT_1080: dict[str, int] = {
    "left": 715,
    "top": 572,
    "width": 145,
    "height": 46,
}
# 1 行「向王上貢」確認窗左側「接受 (A)」按鈕（5.png / 6.png）
RITUAL_GAMEPAD_TRIBUTE_ACCEPT_1080: dict[str, int] = {
    "left": 750,
    "top": 558,
    "width": 142,
    "height": 44,
}


def scale_grid_to_screen(spec: GridSpec, screen_rect: dict[str, int]) -> GridRect:
    """
    將 1080p 參考 GridSpec 轉換至任意解析度／多螢幕／POE2 遊戲視窗矩形。
    若本機已於 config/machine_calibration.json 校準該網格，則自動套用校準值。
    """
    sl = float(screen_rect.get("left", 0))
    st = float(screen_rect.get("top", 0))
    sw = float(screen_rect.get("width", REF_SCREEN_W))
    sh = float(screen_rect.get("height", REF_SCREEN_H))
    sy = sh / float(REF_SCREEN_H)

    ov = get_calibrated_grid_1080(spec.name)
    s_left = ov["left"] if ov is not None else spec.left
    s_top = ov["top"] if ov is not None else spec.top
    s_width = ov["width"] if ov is not None else spec.width
    s_height = ov["height"] if ov is not None else spec.height

    w = s_width * sy
    h = s_height * sy
    top = st + s_top * sy

    if spec.anchor == "right":
        right_margin_1080 = REF_SCREEN_W - (s_left + s_width)
        left = sl + sw - right_margin_1080 * sy - w
    else:
        left = sl + s_left * sy

    return GridRect(
        left=left,
        top=top,
        width=w,
        height=h,
        cols=spec.cols,
        rows=spec.rows,
    )


def scale_point_to_screen(
    pt_1080: tuple[int, int],
    screen_rect: dict[str, int],
    *,
    anchor: str = "left",
    point_key: str | None = None,
) -> tuple[int, int]:
    """將 1080p 基準按鈕座標縮放至目標視窗物理座標（自動套用本機 machine_calibration.json 覆寫）。"""
    eff_pt = get_calibrated_point_1080(pt_1080, point_key=point_key)
    sl = float(screen_rect.get("left", 0))
    st = float(screen_rect.get("top", 0))
    sw = float(screen_rect.get("width", REF_SCREEN_W))
    sh = float(screen_rect.get("height", REF_SCREEN_H))
    sy = sh / float(REF_SCREEN_H)

    if anchor == "right":
        right_off = REF_SCREEN_W - eff_pt[0]
        x = sl + sw - right_off * sy
    else:
        x = sl + eff_pt[0] * sy
    y = st + eff_pt[1] * sy
    return (int(round(x)), int(round(y)))


def detect_occupied_cells(
    frame_bgr: np.ndarray,
    grid_rect: GridRect,
    *,
    frame_origin: tuple[int, int] = (0, 0),
    std_threshold: float = 14.0,
    mean_threshold: float = 22.0,
    inset_ratio: float = 0.16,
) -> list[tuple[int, int]]:
    """
    極速掃描網格中「有物品佔用」的格子座標清單 [(col, row), ...]，跳過空白格（耗時 < 2ms）。

    原理：POE2 祭祀與背包空白格為低亮度均勻暗花底紋（mean < 16, std < 10）；
    任何物品圖示、堆疊數字或紅／藍底框皆會顯著提高格內標準差或平均亮度。
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return []
    fh, fw = frame_bgr.shape[:2]
    ox, oy = int(frame_origin[0]), int(frame_origin[1])
    pad_x = max(2, int(round(grid_rect.cell_w * inset_ratio)))
    pad_y = max(2, int(round(grid_rect.cell_h * inset_ratio)))

    occupied: list[tuple[int, int]] = []
    for row in range(grid_rect.rows):
        for col in range(grid_rect.cols):
            x1, y1, x2, y2 = grid_rect.cell_box(col, row)
            rx1 = max(0, x1 - ox + pad_x)
            ry1 = max(0, y1 - oy + pad_y)
            rx2 = min(fw, x2 - ox - pad_x)
            ry2 = min(fh, y2 - oy - pad_y)
            if rx2 <= rx1 or ry2 <= ry1:
                continue
            patch = frame_bgr[ry1:ry2, rx1:rx2]
            if float(patch.std()) > std_threshold or float(patch.mean()) > mean_threshold:
                occupied.append((col, row))
    return occupied
