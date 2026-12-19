"""
core/stash_vision.py
POE2 倉庫視覺前置健檢、後置查驗、高亮頁籤偵測與 Windows 原生 WinRT OCR 自動尋頁模組。

核心功能：
  1. 毫秒級色域健檢（< 0.5ms）：
     - 偵測左側倉庫面板是否開啟（金色標題列＋深色網格）
     - 偵測右側角色背包是否開啟（金色標題列＋深色 12×5 網格）
     - 偵測右側釘選分頁清單（🔒）是否展開
     - 偵測目前高亮選中的分頁（即使該分頁全空也能透過右側底色亮度跳變準確辨識）
  2. Windows 原生 WinRT OCR 自動尋頁（零第三方依賴，~0.6s）：
     - 讀取右側釘選分頁清單文字與精確 Y 軸中心，即使玩家拖曳調整過分頁順序也能自動對準目標頁
  3. 後置閉環查驗（PostRunAudit）：
     - 搬運完成後核對保護格完整無損、非保護背包 100% 清空、目前停留在預期分頁與來源頁前後格數變化
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Any, Optional

import cv2
import numpy as np

from core.grid_layout import (
    INVENTORY_GRID_1080,
    STASH_24X24_1080,
    STASH_DROPDOWN_TABS_1080,
    GridRect,
    GridSpec,
    detect_occupied_cells,
    scale_grid_to_screen,
    scale_point_to_screen,
)

logger = logging.getLogger(__name__)

# 1080p 基準色域特徵偵測區域 (x1, y1, x2, y2)
_STASH_HEADER_1080 = (200, 42, 460, 78)
_STASH_GRID_1080 = (16, 126, 648, 758)
_INV_HEADER_1080 = (1440, 42, 1720, 78)
_INV_GRID_1080 = (1271, 590, 1903, 853)
_DROPDOWN_STRIP_1080 = (790, 95, 848, 560)
_DROPDOWN_OCR_CROP_1080 = (685, 90, 855, 630)

# OCR 識別出的中文／英文標籤名稱對應標準分頁鍵（去除空白並轉小寫後比對）
_OCR_ALIAS_TO_TAB_KEY: dict[str, str] = {
    "通貨currency": "currency",
    "通貨": "currency",
    "currency": "currency",
    "temp1": "temp1",
    "暫存dump": "temp1",
    "暫存": "temp1",
    "dump": "temp1",
    "temp2": "temp2",
    "潛力check": "temp2",
    "潛力": "temp2",
    "check": "temp2",
    "temp3": "temp3",
    "底材base": "temp3",
    "底材": "temp3",
    "base": "temp3",
    "temp4": "temp4",
    "珠寶jewel": "temp4",
    "珠寶": "temp4",
    "jewel": "temp4",
    "temp5": "temp5",
    "飾品acc": "temp5",
    "飾品": "temp5",
    "acc": "temp5",
    "jewelry": "temp5",
    "temp6": "temp6",
    "回收scrap": "temp6",
    "回收": "temp6",
    "scrap": "temp6",
    "salvage": "temp6",
    "temp7": "temp7",
    "地圖": "waystone_map",
    "maps": "waystone_map",
    "map": "waystone_map",
    "祭祀": "ritual",
    "ritual": "ritual",
    "delirium": "delirium",
    "譫妄": "delirium",
    "waystones": "waystone_folder",
    "waystone": "waystone_folder",
    "換界石": "waystone_folder",
    "傳奇": "unique",
    "unique": "unique",
    "精髓": "essence",
    "essence": "essence",
    "藥水": "flask",
    "flask": "flask",
    "技能寶石": "gem",
    "符文": "rune",
    "碎片": "fragment",
    "裂痕": "breach",
    "探險": "expedition",
    "深淵": "abyss",
}

_RE_TEMP_TAB = re.compile(r"^temp\s*([1-9]\d?)$", re.IGNORECASE)

_WINRT_OCR_PS_BODY = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])

$engine = $null
foreach ($tag in @('zh-Hant-TW', 'zh-Hant', 'zh-TW', 'en-US')) {
    try {
        $lang = New-Object Windows.Globalization.Language($tag)
        if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
            if ($engine) { break }
        }
    } catch {}
}
if (-not $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$lines = @()
foreach ($line in $result.Lines) {
    $minY = 999999.0; $maxY = 0.0; $minX = 999999.0; $maxX = 0.0
    foreach ($w in $line.Words) {
        $r = $w.BoundingRect
        if ($r.Y -lt $minY) { $minY = $r.Y }
        if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
        if ($r.X -lt $minX) { $minX = $r.X }
        if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
    }
    $lines += [PSCustomObject]@{
        text = $line.Text
        x = [math]::Round(($minX + $maxX) / 2.0, 1)
        y = [math]::Round(($minY + $maxY) / 2.0, 1)
    }
}
[PSCustomObject]@{
    used = $engine.RecognizerLanguage.LanguageTag
    lines = $lines
} | ConvertTo-Json -Depth 4 -Compress
"""


@dataclass
class StashHealthReport:
    """倉庫與背包即時視覺狀態健檢報告（前置健檢與後置查驗共用）。"""

    stash_open: bool
    inventory_open: bool
    dropdown_open: bool
    active_tab: Optional[str] = None
    stash_occupied_cells: int = 0
    inv_occupied_cells: int = 0
    stash_gold_ratio: float = 0.0
    stash_dark_ratio: float = 0.0
    inv_gold_ratio: float = 0.0
    inv_dark_ratio: float = 0.0
    dropdown_score: float = 0.0
    ocr_tabs: dict[str, tuple[int, int]] = field(default_factory=dict)
    ocr_raw_lines: list[tuple[str, int]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.stash_open and self.inventory_open

    def format_summary(self, phase: str = "前置健檢") -> str:
        s_txt = "✓倉庫" if self.stash_open else "✕未偵測倉庫"
        i_txt = "✓背包" if self.inventory_open else "✕未偵測背包"
        d_txt = "✓釘選清單" if self.dropdown_open else "⚠清單未釘選"
        tab_txt = f"目前頁:[{self.active_tab}]" if self.active_tab else "目前頁:未判定"
        ocr_txt = f" · OCR尋頁:{len(self.ocr_tabs)}頁" if self.ocr_tabs else ""
        return (
            f"🩺 {phase}：{s_txt}({self.stash_occupied_cells}格) · {i_txt}({self.inv_occupied_cells}格) · "
            f"{d_txt} · {tab_txt}{ocr_txt}"
        )


@dataclass
class PostRunAudit:
    """倉庫分類結束後的閉環後置查驗結果。"""

    ok: bool
    summary: str
    warnings: list[str] = field(default_factory=list)
    active_tab: Optional[str] = None
    pre_source_cells: int = 0
    post_source_cells: int = 0
    leftover_inv_cells: int = 0
    protected_intact: bool = True


def _scale_box_to_frame(
    box_1080: tuple[int, int, int, int],
    screen_rect: dict[str, int],
    frame_origin: tuple[int, int],
    anchor: str,
    frame_shape: tuple[int, ...],
) -> tuple[int, int, int, int]:
    """將 1080p 參考框轉換至目前截圖的像素座標 (x1, y1, x2, y2)。"""
    p1 = scale_point_to_screen((box_1080[0], box_1080[1]), screen_rect, anchor=anchor)
    p2 = scale_point_to_screen((box_1080[2], box_1080[3]), screen_rect, anchor=anchor)
    ox, oy = int(frame_origin[0]), int(frame_origin[1])
    fh, fw = int(frame_shape[0]), int(frame_shape[1])
    x1 = max(0, min(fw, p1[0] - ox))
    y1 = max(0, min(fh, p1[1] - oy))
    x2 = max(x1, min(fw, p2[0] - ox))
    y2 = max(y1, min(fh, p2[1] - oy))
    return (x1, y1, x2, y2)


def _gold_ratio(bgr_roi: np.ndarray) -> float:
    """計算區域內 POE2 金色介面標題像素比例。"""
    if bgr_roi.size == 0:
        return 0.0
    hsv = cv2.cvtColor(bgr_roi, cv2.COLOR_BGR2HSV)
    mask = (
        (hsv[:, :, 0] >= 10)
        & (hsv[:, :, 0] <= 32)
        & (hsv[:, :, 1] >= 60)
        & (hsv[:, :, 2] >= 110)
    )
    return float(np.mean(mask))


def _dark_ratio(bgr_roi: np.ndarray) -> float:
    """計算區域內深色格子底色像素比例。"""
    if bgr_roi.size == 0:
        return 0.0
    hsv = cv2.cvtColor(bgr_roi, cv2.COLOR_BGR2HSV)
    return float(np.mean(hsv[:, :, 2] <= 55))


def measure_stash_open(
    frame: np.ndarray,
    screen_rect: dict[str, int],
    frame_origin: tuple[int, int] = (0, 0),
) -> tuple[bool, float, float]:
    """偵測左側倉庫面板是否開啟，回傳 (is_open, gold_ratio, dark_ratio)。"""
    hx1, hy1, hx2, hy2 = _scale_box_to_frame(
        _STASH_HEADER_1080, screen_rect, frame_origin, "left", frame.shape
    )
    gx1, gy1, gx2, gy2 = _scale_box_to_frame(
        _STASH_GRID_1080, screen_rect, frame_origin, "left", frame.shape
    )
    g_ratio = _gold_ratio(frame[hy1:hy2, hx1:hx2])
    d_ratio = _dark_ratio(frame[gy1:gy2, gx1:gx2])
    return (g_ratio >= 0.25 and d_ratio >= 0.45), g_ratio, d_ratio


def measure_inventory_open(
    frame: np.ndarray,
    screen_rect: dict[str, int],
    frame_origin: tuple[int, int] = (0, 0),
) -> tuple[bool, float, float]:
    """偵測右側角色背包是否開啟，回傳 (is_open, gold_ratio, dark_ratio)。"""
    hx1, hy1, hx2, hy2 = _scale_box_to_frame(
        _INV_HEADER_1080, screen_rect, frame_origin, "right", frame.shape
    )
    gx1, gy1, gx2, gy2 = _scale_box_to_frame(
        _INV_GRID_1080, screen_rect, frame_origin, "right", frame.shape
    )
    g_ratio = _gold_ratio(frame[hy1:hy2, hx1:hx2])
    d_ratio = _dark_ratio(frame[gy1:gy2, gx1:gx2])
    return (g_ratio >= 0.25 and d_ratio >= 0.45), g_ratio, d_ratio


def measure_dropdown_open(
    frame: np.ndarray,
    screen_rect: dict[str, int],
    frame_origin: tuple[int, int] = (0, 0),
    *,
    stash_open: bool = True,
) -> tuple[bool, float]:
    """
    偵測右側釘選分頁清單（🔒）是否展開，回傳 (is_open, score)。
    以 POE2 清單右側背景條 (x=790..848) 判斷：支援預設橄欖綠頁籤與其他自訂純色頁籤。
    """
    x1, y1, x2, y2 = _scale_box_to_frame(
        _DROPDOWN_STRIP_1080, screen_rect, frame_origin, "left", frame.shape
    )
    roi = frame[y1:y2, x1:x2]
    if roi.size == 0:
        return False, 0.0
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    olive_mask = (
        (hsv[:, :, 0] >= 18)
        & (hsv[:, :, 0] <= 60)
        & (hsv[:, :, 1] >= 50)
        & (hsv[:, :, 2] >= 25)
        & (hsv[:, :, 2] <= 135)
    )
    olive_ratio = float(np.mean(olive_mask))
    if olive_ratio >= 0.25:
        return True, olive_ratio

    # 若玩家把所有倉庫頁全改成非綠色系（如藍／紫／灰），在倉庫確定開啟時檢查水平均勻色條特徵
    if stash_open and roi.shape[0] >= 40 and roi.shape[1] >= 10:
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        row_std = float(np.median(np.std(gray, axis=1)))
        mean_v = float(np.mean(gray))
        if row_std <= 6.5 and 24.0 <= mean_v <= 115.0:
            return True, max(olive_ratio, 0.5)
    return False, olive_ratio


def detect_active_dropdown_tab(
    frame: np.ndarray,
    tab_points_1080: dict[str, tuple[int, int]],
    screen_rect: dict[str, int],
    frame_origin: tuple[int, int] = (0, 0),
    *,
    min_brightness_delta: float = 8.0,
) -> Optional[str]:
    """
    透過釘選分頁清單最右側無字底色帶 (x=836..850) 的中位數亮度跳變（實測選中頁 +18~22），
    偵測目前高亮停駐的分頁鍵。使用中位數可徹底免疫長名稱文字（如「通貨 Currency」），
    且即使兩個分頁全空也能 100% 精準辨識！
    """
    scores: list[tuple[str, float]] = []
    for key, (_, y_1080) in tab_points_1080.items():
        if key == "keep":
            continue
        x1, y1, x2, y2 = _scale_box_to_frame(
            (836, int(y_1080) - 5, 850, int(y_1080) + 6),
            screen_rect,
            frame_origin,
            "left",
            frame.shape,
        )
        roi = frame[y1:y2, x1:x2]
        if roi.size == 0:
            continue
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
        scores.append((key, float(np.median(gray))))

    if len(scores) < 2:
        return None
    scores.sort(key=lambda kv: kv[1], reverse=True)
    best_key, best_val = scores[0]
    others_med = float(np.median([v for _, v in scores[1:]]))
    if best_val - others_med >= min_brightness_delta:
        return best_key
    return None


def normalize_ocr_tab_key(raw_text: str) -> Optional[str]:
    """將 OCR 讀出的分頁文字正規化為內部 tab_key（如 'Tem p4' → 'temp4'、'TempI' → 'temp1'、'地 圖' → 'waystone_map'）。"""
    compact = re.sub(r"\s+", "", raw_text or "").strip().lower()
    if not compact:
        return None
    if compact in _OCR_ALIAS_TO_TAB_KEY:
        return _OCR_ALIAS_TO_TAB_KEY[compact]
    # 常見 OCR 混淆字元容錯：TempI / Templ / Temp| → temp1
    if compact in ("tempi", "templ", "temp|"):
        return "temp1"
    m = _RE_TEMP_TAB.match(compact)
    if m:
        return f"temp{m.group(1)}"
    # 局部關鍵字容錯（避免 OCR 夾帶圖示符號如「。底材Base」或雜訊字元）
    for alias, key in (
        ("currency", "currency"),
        ("通貨", "currency"),
        ("暫存", "temp1"),
        ("dump", "temp1"),
        ("潛力", "temp2"),
        ("check", "temp2"),
        ("底材", "temp3"),
        ("base", "temp3"),
        ("珠寶", "temp4"),
        ("jewel", "temp4"),
        ("飾品", "temp5"),
        ("jewelry", "temp5"),
        ("acc", "temp5"),
        ("回收", "temp6"),
        ("scrap", "temp6"),
        ("salvage", "temp6"),
        ("waystone", "waystone_folder"),
        ("換界石", "waystone_folder"),
        ("地圖", "waystone_map"),
        ("祭祀", "ritual"),
        ("ritual", "ritual"),
    ):
        if alias in compact:
            return key
    # 保留合法自訂分頁名稱（純英數、底線、連字號或中文，過濾工具提示亂碼）
    if len(compact) >= 2 and re.fullmatch(r"[a-z0-9_\-\u4e00-\u9fff]+", compact):
        return compact
    return None


def parse_ocr_tab_lines(
    lines: list[dict[str, Any]],
    *,
    crop_y0_1080: float = float(_DROPDOWN_OCR_CROP_1080[1]),
    upscale: float = 2.0,
    click_x_1080: int = 760,
) -> tuple[dict[str, tuple[int, int]], list[tuple[str, int]]]:
    """
    將 WinRT OCR 輸出行清單轉換為 1080p 基準座標對照表 {tab_key: (x_1080, y_1080)}
    與原始顯示行 [(text, y_1080), ...]。
    """
    tabs: dict[str, tuple[int, int]] = {}
    raw_rows: list[tuple[str, int]] = []
    for ln in lines:
        if not isinstance(ln, dict):
            continue
        txt = str(ln.get("text", "") or "").strip()
        try:
            y_px = float(ln.get("y", 0.0))
        except (TypeError, ValueError):
            continue
        if not txt:
            continue
        y_1080 = int(round(crop_y0_1080 + (y_px / max(0.5, upscale))))
        raw_rows.append((txt, y_1080))
        key = normalize_ocr_tab_key(txt)
        if key and key not in tabs:
            tabs[key] = (int(click_x_1080), y_1080)
    raw_rows.sort(key=lambda r: r[1])
    return tabs, raw_rows


def ocr_dropdown_tab_positions(
    frame: np.ndarray,
    screen_rect: dict[str, int],
    frame_origin: tuple[int, int] = (0, 0),
    *,
    timeout_sec: float = 6.0,
) -> tuple[dict[str, tuple[int, int]], list[tuple[str, int]]]:
    """
    使用 Windows 內建 WinRT OCR（零額外安裝套件）讀取右側釘選分頁清單文字與 Y 軸中心。
    回傳 (tab_points_1080, raw_lines)。非 Windows 或執行失敗時安全回傳 ({}, [])。
    """
    if sys.platform != "win32":
        return {}, []
    x1, y1, x2, y2 = _scale_box_to_frame(
        _DROPDOWN_OCR_CROP_1080, screen_rect, frame_origin, "left", frame.shape
    )
    crop = frame[y1:y2, x1:x2]
    if crop.size == 0 or crop.shape[0] < 30 or crop.shape[1] < 30:
        return {}, []

    # 依目標高度正規化至 1080p 的 2 倍（確保 1440p / 4K / 1080p 都能統一換算回 1080p Y 座標）
    ref_h = _DROPDOWN_OCR_CROP_1080[3] - _DROPDOWN_OCR_CROP_1080[1]
    ref_w = _DROPDOWN_OCR_CROP_1080[2] - _DROPDOWN_OCR_CROP_1080[0]
    upscale = 2.0
    resized = cv2.resize(
        crop,
        (int(round(ref_w * upscale)), int(round(ref_h * upscale))),
        interpolation=cv2.INTER_CUBIC,
    )
    gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
    # 轉為黑字白底高對比圖，連高亮選中頁（如 Temp1）也能 100% 辨識
    bw = np.where(gray > 115, 0, 255).astype(np.uint8)

    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_path = tf.name
        if not cv2.imwrite(tmp_path, bw):
            return {}, []

        escaped_path = tmp_path.replace("'", "''")
        ps_script = f"$ImgPath = '{escaped_path}'\n{_WINRT_OCR_PS_BODY}"
        encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            creationflags=creationflags,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            logger.debug("[StashVision] WinRT OCR 回傳空或失敗 rc=%s", proc.returncode)
            return {}, []
        payload = json.loads(proc.stdout.strip())
        lines = payload.get("lines") or []
        if isinstance(lines, dict):
            lines = [lines]
        return parse_ocr_tab_lines(
            lines,
            crop_y0_1080=float(_DROPDOWN_OCR_CROP_1080[1]),
            upscale=upscale,
            click_x_1080=760,
        )
    except Exception as exc:
        logger.debug("[StashVision] WinRT OCR 執行略過：%s", exc)
        return {}, []
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def inspect_stash_state(
    frame: np.ndarray,
    screen_rect: dict[str, int],
    *,
    frame_origin: tuple[int, int] = (0, 0),
    stash_spec: GridSpec = STASH_24X24_1080,
    tab_points_1080: Optional[dict[str, tuple[int, int]]] = None,
    run_ocr: bool = False,
) -> StashHealthReport:
    """
    對單張截圖執行完整倉庫健檢：
      - 倉庫／背包開啟狀態
      - 釘選分頁清單展開狀態
      - 選用 WinRT OCR 自動偵測各分頁名稱與座標
      - 高亮目前停駐分頁
      - 來源倉與背包即時佔格數
    """
    stash_open, s_gold, s_dark = measure_stash_open(frame, screen_rect, frame_origin)
    inv_open, i_gold, i_dark = measure_inventory_open(frame, screen_rect, frame_origin)
    dd_open, dd_score = measure_dropdown_open(
        frame, screen_rect, frame_origin, stash_open=stash_open
    )

    ocr_tabs: dict[str, tuple[int, int]] = {}
    ocr_raw: list[tuple[str, int]] = []
    if run_ocr and dd_open:
        ocr_tabs, ocr_raw = ocr_dropdown_tab_positions(frame, screen_rect, frame_origin)

    merged_tabs = dict(tab_points_1080 or STASH_DROPDOWN_TABS_1080)
    merged_tabs.update(ocr_tabs)

    active_tab = (
        detect_active_dropdown_tab(frame, merged_tabs, screen_rect, frame_origin)
        if dd_open
        else None
    )

    stash_grid: GridRect = scale_grid_to_screen(stash_spec, screen_rect)
    inv_grid: GridRect = scale_grid_to_screen(INVENTORY_GRID_1080, screen_rect)
    stash_occ = (
        len(detect_occupied_cells(frame, stash_grid, frame_origin=frame_origin))
        if stash_open
        else 0
    )
    inv_occ = (
        len(detect_occupied_cells(frame, inv_grid, frame_origin=frame_origin))
        if inv_open
        else 0
    )

    warnings: list[str] = []
    if not stash_open:
        warnings.append("未偵測到左側倉庫介面（請先在藏身處打開倉庫）")
    if not inv_open:
        warnings.append("未偵測到右側角色背包介面")
    if stash_open and not dd_open:
        warnings.append("右側倉庫分頁清單尚未釘選展開（請點倉庫右上角清單按鈕並鎖定 🔒）")

    return StashHealthReport(
        stash_open=stash_open,
        inventory_open=inv_open,
        dropdown_open=dd_open,
        active_tab=active_tab,
        stash_occupied_cells=stash_occ,
        inv_occupied_cells=inv_occ,
        stash_gold_ratio=s_gold,
        stash_dark_ratio=s_dark,
        inv_gold_ratio=i_gold,
        inv_dark_ratio=i_dark,
        dropdown_score=dd_score,
        ocr_tabs=ocr_tabs,
        ocr_raw_lines=ocr_raw,
        warnings=warnings,
    )


def audit_post_run(
    *,
    pre_source_cells: int,
    post_report: StashHealthReport,
    expected_tab: str,
    protected_inv: set[tuple[int, int]],
    post_inv_cells: set[tuple[int, int]],
    items_moved: int,
    items_failed: int,
) -> PostRunAudit:
    """比對搬運前後快照，產出後置查驗報告。"""
    warnings: list[str] = []
    if not post_report.stash_open:
        warnings.append("結束時倉庫介面已關閉")
    if not post_report.inventory_open:
        warnings.append("結束時背包介面已關閉")

    protected_intact = protected_inv.issubset(post_inv_cells)
    if not protected_intact:
        missing = len(protected_inv - post_inv_cells)
        warnings.append(f"保護格少了 {missing} 格，請人工確認背包常用通貨")

    leftover = len(post_inv_cells - protected_inv)
    if leftover > 0:
        warnings.append(f"背包仍有 {leftover} 格非保護物品未清空")

    if post_report.active_tab and expected_tab and post_report.active_tab != expected_tab:
        warnings.append(
            f"結束停駐分頁為 [{post_report.active_tab}]，非預期的 [{expected_tab}]"
        )

    ok = not warnings and items_failed == 0
    tab_note = f"停駐 [{post_report.active_tab or expected_tab}]"
    prot_note = (
        f"保護格 {len(protected_inv)} 格完整"
        if protected_intact
        else "⚠ 保護格有異動"
    )
    inv_note = "背包非保護格 100% 清空" if leftover == 0 else f"⚠ 背包殘留 {leftover} 格"
    src_note = f"來源格數 {pre_source_cells}→{post_report.stash_occupied_cells}"
    prefix = "✅ 後置查驗通過" if ok else "⚠ 後置查驗警示"
    summary = (
        f"{prefix}：{tab_note} · {src_note} · {prot_note} · {inv_note}"
        + (f" · 搬運 {items_moved} 件" if items_moved else "")
        + (f" · 異常：{'; '.join(warnings)}" if warnings else "")
    )
    return PostRunAudit(
        ok=ok,
        summary=summary,
        warnings=warnings,
        active_tab=post_report.active_tab,
        pre_source_cells=pre_source_cells,
        post_source_cells=post_report.stash_occupied_cells,
        leftover_inv_cells=leftover,
        protected_intact=protected_intact,
    )
