"""
core/asset_collector_core.py
新賽季素材快速收集核心（無損 PNG 截圖、1080p 座標＋色彩點位標記、物品原文去重歸檔與清單輸出）。

所有產出預設存於 User_remarks/season_pack_YYYYMMDD/（已被 .gitignore 忽略，絕不污染 Git 版控）：
  - screenshots/<category>/*.png  ：原始無損 PNG 截圖（絕不壓縮）
  - points/pt_XXX_*.png           ：帶紅十字準星的 2× 局部放大圖
  - points.json                   ：精準物理座標、1080p 正規化座標與 RGB/BGR/HSV 色彩值
  - items_samples.txt / .json     ：遊戲內 Ctrl+Alt+C 物品原文（自動解析與去重）
  - manifest.md                   ：自動更新的總覽索引（直接把路徑貼給 AI 即可快速核對）
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from core.item_parser import parse_poe2_item
from core.paths import app_base_dir

SEASON_CAPTURE_PRESETS: list[tuple[str, str, str]] = [
    ("stash", "stash_currency", "通貨倉整頁（Currency）"),
    ("stash", "stash_waystone_map", "地圖倉 T15 頁（Map Stash）"),
    ("stash", "stash_waystone_folder", "WayStones 資料夾分頁（1~6 頁）"),
    ("stash", "stash_ritual_omen", "祭祀倉預兆頁（Ritual / Omen）"),
    ("ritual", "ritual_shop", "祭祀恩賜介面（主頁＋價格）"),
    ("ritual", "ritual_defer_mode", "祭祀延後模式（右上角＋暫緩按鈕）"),
    ("minimap", "minimap_sample", "小地圖實戰樣本（角色圖示／配色）"),
    ("hud", "hud_globes", "左下／右下血盾球 HUD 樣本"),
    ("other", "custom", "其他自訂素材"),
]

_SAFE_NAME_RE = re.compile(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+")


def _slugify(name: str, fallback: str = "sample") -> str:
    cleaned = _SAFE_NAME_RE.sub("_", (name or "").strip()).strip("_")
    return cleaned[:48] if cleaned else fallback


def cv_imwrite_png(path: Path, bgr: np.ndarray) -> None:
    """以 Unicode 路徑安全方式寫入無損 PNG（不經 OpenCV C++ 路徑編碼）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", bgr, [cv2.IMWRITE_PNG_COMPRESSION, 3])
    if not ok:
        raise RuntimeError(f"無法編碼 PNG：{path}")
    path.write_bytes(buf.tobytes())


def normalize_to_1080p(
    x: int, y: int, rect: dict[str, int]
) -> tuple[int, int, float, float]:
    """將物理螢幕座標換算為擷取矩形內的 (x_1080, y_1080, rx, ry)。"""
    left = int(rect.get("left", 0))
    top = int(rect.get("top", 0))
    width = max(1, int(rect.get("width", 1920)))
    height = max(1, int(rect.get("height", 1080)))
    rx = (float(x) - left) / float(width)
    ry = (float(y) - top) / float(height)
    x1080 = int(round(rx * 1920.0))
    y1080 = int(round(ry * 1080.0))
    return x1080, y1080, round(rx, 5), round(ry, 5)


def sample_pixel_colors(
    bgr: np.ndarray, local_x: int, local_y: int
) -> tuple[list[int], list[int], list[int]]:
    """取得影像內指定像素的 (BGR, RGB, OpenCV_HSV)。"""
    h, w = bgr.shape[:2]
    cx = max(0, min(w - 1, int(local_x)))
    cy = max(0, min(h - 1, int(local_y)))
    pix_bgr = bgr[cy, cx]
    b, g, r = int(pix_bgr[0]), int(pix_bgr[1]), int(pix_bgr[2])
    hsv_arr = cv2.cvtColor(np.uint8([[[b, g, r]]]), cv2.COLOR_BGR2HSV)[0, 0]
    hsv = [int(hsv_arr[0]), int(hsv_arr[1]), int(hsv_arr[2])]
    return [b, g, r], [r, g, b], hsv


def make_crosshair_crop(
    bgr: np.ndarray, local_x: int, local_y: int, *, radius: int = 44, zoom: int = 2
) -> np.ndarray:
    """擷取點位周圍局部畫面、放大並畫上醒目紅十字準星，方便人工與 AI 精準覆核。"""
    h, w = bgr.shape[:2]
    cx = max(0, min(w - 1, int(local_x)))
    cy = max(0, min(h - 1, int(local_y)))
    x0 = max(0, cx - radius)
    y0 = max(0, cy - radius)
    x1 = min(w, cx + radius + 1)
    y1 = min(h, cy + radius + 1)
    patch = bgr[y0:y1, x0:x1].copy()
    if patch.size == 0:
        return np.zeros((radius * 2 * zoom, radius * 2 * zoom, 3), dtype=np.uint8)
    zoomed = cv2.resize(
        patch,
        (patch.shape[1] * zoom, patch.shape[0] * zoom),
        interpolation=cv2.INTER_NEAREST,
    )
    zx = int((cx - x0) * zoom + zoom // 2)
    zy = int((cy - y0) * zoom + zoom // 2)
    zh, zw = zoomed.shape[:2]
    cv2.line(zoomed, (0, zy), (zw - 1, zy), (40, 40, 255), 1)
    cv2.line(zoomed, (zx, 0), (zx, zh - 1), (40, 40, 255), 1)
    cv2.circle(zoomed, (zx, zy), 6, (0, 220, 255), 1)
    return zoomed


@dataclass(frozen=True)
class CapturedScreenshot:
    path: Path
    category: str
    tag: str
    width: int
    height: int
    timestamp: str


@dataclass(frozen=True)
class CapturedPoint:
    index: int
    category: str
    label: str
    raw_xy: tuple[int, int]
    norm_1080_xy: tuple[int, int]
    rel_xy: tuple[float, float]
    rgb: list[int]
    hsv: list[int]
    crop_path: Path
    timestamp: str


@dataclass(frozen=True)
class CapturedItemSample:
    index: int
    name: str
    item_class: str
    rarity: str
    duplicate: bool
    timestamp: str


class SeasonAssetSession:
    """管理單一新賽季素材收集目錄（無損截圖、點位座標與物品樣本）。"""

    def __init__(self, session_dir: Path | None = None) -> None:
        if session_dir is None:
            stamp = datetime.now().strftime("%Y%m%d")
            session_dir = app_base_dir() / "User_remarks" / f"season_pack_{stamp}"
        self.root = session_dir
        self.screenshots_dir = self.root / "screenshots"
        self.points_dir = self.root / "points"
        self.points_json_path = self.root / "points.json"
        self.items_txt_path = self.root / "items_samples.txt"
        self.items_json_path = self.root / "items_samples.json"
        self.manifest_path = self.root / "manifest.md"

        self.root.mkdir(parents=True, exist_ok=True)
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        self.points_dir.mkdir(parents=True, exist_ok=True)

        self._points: list[dict[str, Any]] = self._load_json_list(self.points_json_path)
        self._items: list[dict[str, Any]] = self._load_json_list(self.items_json_path)
        self._item_hashes: set[str] = {
            str(it.get("sha1", "")) for it in self._items if it.get("sha1")
        }
        self._screenshots: list[dict[str, Any]] = self._scan_existing_screenshots()
        self.write_manifest()

    @staticmethod
    def _load_json_list(path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _scan_existing_screenshots(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.screenshots_dir.is_dir():
            return out
        for p in sorted(self.screenshots_dir.rglob("*.png")):
            rel = p.relative_to(self.root).as_posix()
            cat = p.parent.name if p.parent != self.screenshots_dir else "other"
            out.append({"rel_path": rel, "category": cat, "tag": p.stem})
        return out

    @property
    def counts(self) -> tuple[int, int, int]:
        """回傳 (截圖數, 點位數, 物品樣本數)。"""
        return (len(self._screenshots), len(self._points), len(self._items))

    def save_screenshot(
        self,
        bgr: np.ndarray,
        *,
        category: str = "other",
        tag: str = "sample",
    ) -> CapturedScreenshot:
        cat_slug = _slugify(category, "other")
        tag_slug = _slugify(tag, "sample")
        h, w = bgr.shape[:2]
        seq = len(self._screenshots) + 1
        ts = datetime.now().strftime("%H:%M:%S")
        fname = f"{seq:03d}_{tag_slug}_{w}x{h}.png"
        out_path = self.screenshots_dir / cat_slug / fname
        cv_imwrite_png(out_path, bgr)

        rel = out_path.relative_to(self.root).as_posix()
        self._screenshots.append(
            {
                "rel_path": rel,
                "category": cat_slug,
                "tag": tag_slug,
                "size": f"{w}x{h}",
                "timestamp": ts,
            }
        )
        self.write_manifest()
        return CapturedScreenshot(
            path=out_path,
            category=cat_slug,
            tag=tag_slug,
            width=w,
            height=h,
            timestamp=ts,
        )

    def record_point(
        self,
        bgr: np.ndarray,
        *,
        cursor_xy: tuple[int, int],
        capture_rect: dict[str, int],
        category: str = "other",
        label: str = "point",
    ) -> CapturedPoint:
        cat_slug = _slugify(category, "other")
        lbl_clean = (label or "point").strip() or "point"
        lbl_slug = _slugify(lbl_clean, "point")
        x, y = int(cursor_xy[0]), int(cursor_xy[1])
        x1080, y1080, rx, ry = normalize_to_1080p(x, y, capture_rect)

        local_x = x - int(capture_rect.get("left", 0))
        local_y = y - int(capture_rect.get("top", 0))
        bgr_c, rgb_c, hsv_c = sample_pixel_colors(bgr, local_x, local_y)
        crop = make_crosshair_crop(bgr, local_x, local_y)

        idx = len(self._points) + 1
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        crop_path = self.points_dir / f"pt_{idx:03d}_{lbl_slug}_{x1080}x{y1080}.png"
        cv_imwrite_png(crop_path, crop)

        entry = {
            "index": idx,
            "timestamp": ts,
            "category": cat_slug,
            "label": lbl_clean,
            "raw_xy": [x, y],
            "norm_1080_xy": [x1080, y1080],
            "rel_xy": [rx, ry],
            "capture_rect": dict(capture_rect),
            "bgr": bgr_c,
            "rgb": rgb_c,
            "hsv": hsv_c,
            "crop_rel_path": crop_path.relative_to(self.root).as_posix(),
        }
        self._points.append(entry)
        self.points_json_path.write_text(
            json.dumps(self._points, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        self.write_manifest()
        return CapturedPoint(
            index=idx,
            category=cat_slug,
            label=lbl_clean,
            raw_xy=(x, y),
            norm_1080_xy=(x1080, y1080),
            rel_xy=(rx, ry),
            rgb=rgb_c,
            hsv=hsv_c,
            crop_path=crop_path,
            timestamp=ts,
        )

    def record_item_text(self, raw_text: str, *, note: str = "") -> CapturedItemSample:
        cleaned = (raw_text or "").replace("\r\n", "\n").strip()
        if not cleaned:
            raise ValueError("剪貼簿內容為空，請先將游標移到遊戲物品上再按 F4。")
        digest = hashlib.sha1(cleaned.encode("utf-8")).hexdigest()
        parsed = parse_poe2_item(cleaned)
        name = parsed.name or parsed.base_type or "未識別物品"
        item_class = parsed.item_class or "未知種類"
        rarity = parsed.rarity or "未知稀有度"
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if digest in self._item_hashes:
            return CapturedItemSample(
                index=len(self._items),
                name=name,
                item_class=item_class,
                rarity=rarity,
                duplicate=True,
                timestamp=ts,
            )

        idx = len(self._items) + 1
        self._item_hashes.add(digest)
        entry = {
            "index": idx,
            "timestamp": ts,
            "sha1": digest,
            "note": note.strip(),
            "name": name,
            "base_type": parsed.base_type,
            "item_class": item_class,
            "rarity": rarity,
            "item_level": parsed.item_level,
            "waystone_tier": parsed.waystone_tier,
            "corrupted": parsed.corrupted,
            "mod_count": len(parsed.mods),
            "raw_text": cleaned,
        }
        self._items.append(entry)
        self.items_json_path.write_text(
            json.dumps(self._items, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        header = f"=== [{idx:03d}] {name} ({rarity} · {item_class}) @ {ts}"
        if note.strip():
            header += f" | 備註：{note.strip()}"
        header += " ==="
        with self.items_txt_path.open("a", encoding="utf-8") as f:
            f.write(f"{header}\n{cleaned}\n\n")

        self.write_manifest()
        return CapturedItemSample(
            index=idx,
            name=name,
            item_class=item_class,
            rarity=rarity,
            duplicate=False,
            timestamp=ts,
        )

    def write_manifest(self) -> None:
        """生成／更新 manifest.md 索引，方便新賽季開服後整包交付核對。"""
        lines: list[str] = [
            f"# POE2 新賽季素材包（{self.root.name}）",
            "",
            f"- 最後更新：`{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}`",
            f"- 無損截圖：`{len(self._screenshots)}` 張",
            f"- 標記點位：`{len(self._points)}` 筆（見 `points.json`）",
            f"- 物品樣本：`{len(self._items)}` 筆（見 `items_samples.txt` / `items_samples.json`）",
            "",
            "## 1. 無損截圖清單",
        ]
        if self._screenshots:
            for s in self._screenshots:
                lines.append(
                    f"- `{s['rel_path']}` ({s.get('category', '')} · {s.get('size', '')})"
                )
        else:
            lines.append("- （尚無截圖）")

        lines.extend(["", "## 2. 點位座標與色彩清單（已正規化至 1080p）"])
        if self._points:
            lines.append("| # | 分類 | 標籤 | 1080p 座標 | 相對座標 | RGB | OpenCV HSV | 放大對照 |")
            lines.append("|---|------|------|------------|----------|-----|------------|----------|")
            for p in self._points:
                nx, ny = p["norm_1080_xy"]
                rx, ry = p["rel_xy"]
                lines.append(
                    f"| {p['index']} | `{p['category']}` | {p['label']} | "
                    f"`({nx}, {ny})` | `({rx:.4f}, {ry:.4f})` | "
                    f"`{p['rgb']}` | `{p['hsv']}` | `{p['crop_rel_path']}` |"
                )
        else:
            lines.append("- （尚無標記點位）")

        lines.extend(["", "## 3. 物品文字樣本（Ctrl+Alt+C）"])
        if self._items:
            for it in self._items:
                cor = " [已腐化]" if it.get("corrupted") else ""
                lines.append(
                    f"- `#{it['index']:03d}` **{it['name']}**（{it['rarity']} · {it['item_class']}{cor} · 詞綴 {it.get('mod_count', 0)} 條）"
                )
        else:
            lines.append("- （尚無物品樣本）")

        self.manifest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
