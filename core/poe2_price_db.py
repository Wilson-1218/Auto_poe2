"""
core/poe2_price_db.py
POE2 線上物價資料庫（串接 api.poe2scout.com + Exiled-Exchange-2 / GGG 官方繁中↔英文自動對照）。

設計重點：
  - 免 API Key、免額外套件（純標準庫 urllib + json），附友善 User-Agent 與本地快取。
  - 自動偵測最新活躍賽季（IsCurrent=True）與 Divine ↔ Exalted 即時匯率。
  - 同步全部祭祀預兆（ritual）、通貨（currency）與全部分類傳奇（Uniques）的即時 Divine / Exalted 估價。
  - 自動合併 Exiled-Exchange-2（3,500+ 筆繁中↔英文）與 GGG 官方 trade2/data/static，
    繁中客戶端 Ctrl+Alt+C 複製出的物品名稱可直接零設定查到精準市價。
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from core.item_parser import ParsedItem
from core.paths import app_base_dir

logger = logging.getLogger(__name__)

_USER_AGENT = "Auto_POE2/2.0 (Ritual-Assistant; github.com/Wilson-1218/Auto_poe2_1.0)"
_POE2SCOUT_BASE = "https://api.poe2scout.com/poe2"
_EE2_ZH_ITEMS_URL = (
    "https://raw.githubusercontent.com/Kvan7/Exiled-Exchange-2/"
    "master/renderer/public/data/cmn-Hant/items.ndjson"
)
_GGG_STATIC_EN_URL = "https://www.pathofexile.com/api/trade2/data/static"
_GGG_STATIC_TW_URL = "https://pathofexile.tw/api/trade2/data/static"

PRICE_CACHE_PATH = app_base_dir() / "config" / "poe2_price_cache.json"


@dataclass(frozen=True)
class PriceEntry:
    """單一物品的線上市場估價。"""

    name_en: str
    category: str
    price_divine: float
    price_exalted: float
    base_type: str = ""
    quantity: int = 0


@dataclass(frozen=True)
class CatalogItem:
    """供 UI 黑白名單選單顯示的雙語物品目錄列。"""

    name_zh: str
    name_en: str
    category: str
    group: str          # "ritual" | "unique" | "currency"
    price_divine: float
    price_exalted: float


def _http_get_text(url: str, *, timeout: float = 18.0) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/json, text/plain, */*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _http_get_json(url: str, *, timeout: float = 18.0):
    return json.loads(_http_get_text(url, timeout=timeout))


def fetch_available_leagues() -> list[dict]:
    """從 api.poe2scout.com 取得所有 POE2 賽季清單（含 IsCurrent 與 DivinePrice）。"""
    data = _http_get_json(f"{_POE2SCOUT_BASE}/Leagues")
    return data if isinstance(data, list) else []


def fetch_zh_to_en_dictionary() -> dict[str, str]:
    """
    建立繁體中文 → 英文物品名稱對照表（合併 Exiled-Exchange-2 全物品表 + GGG 官方靜態通貨／預兆表）。
    任一來源暫時不可用時會自動容錯使用另一來源。
    """
    zh2en: dict[str, str] = {}

    # 1. Exiled-Exchange-2 cmn-Hant items.ndjson（涵蓋全部傳奇、基底、預兆與通貨）
    try:
        raw = _http_get_text(_EE2_ZH_ITEMS_URL, timeout=20.0)
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            name_zh = str(obj.get("name") or "").strip()
            ref_en = str(obj.get("refName") or "").strip()
            if name_zh and ref_en:
                zh2en[name_zh] = ref_en
    except Exception as exc:
        logger.warning("下載 Exiled-Exchange-2 繁中字典失敗（將嘗試 GGG 官方靜態表）：%s", exc)

    # 2. GGG 官方 trade2/data/static（以完全一致的 API id 補齊最新賽季預兆與通貨）
    try:
        st_en = _http_get_json(_GGG_STATIC_EN_URL, timeout=15.0).get("result", [])
        st_tw = _http_get_json(_GGG_STATIC_TW_URL, timeout=15.0).get("result", [])
        id2en: dict[str, str] = {}
        for cat in st_en:
            for entry in cat.get("entries", []):
                eid = entry.get("id")
                txt = entry.get("text")
                if eid and txt:
                    id2en[str(eid)] = str(txt)
        for cat in st_tw:
            for entry in cat.get("entries", []):
                eid = entry.get("id")
                txt = entry.get("text")
                if eid and txt and str(eid) in id2en:
                    zh2en[str(txt)] = id2en[str(eid)]
    except Exception as exc:
        logger.warning("下載 GGG trade2 靜態字典失敗：%s", exc)

    return zh2en


class Poe2PriceDatabase:
    """
    POE2 祭祀與全物品即時物價查詢庫（內建 JSON 快取與繁中自動翻譯）。
    """

    def __init__(self, cache_path: Optional[Path] = None) -> None:
        self.cache_path = cache_path or PRICE_CACHE_PATH
        self.league: str = ""
        self.available_leagues: list[str] = []
        self.divine_in_exalted: float = 100.0
        self.updated_at: float = 0.0
        self.source: str = ""
        # key = normalized lowercase English name
        self._prices: dict[str, PriceEntry] = {}
        # key = Traditional Chinese name -> English name
        self._zh_to_en: dict[str, str] = {}

    @property
    def item_count(self) -> int:
        return len(self._prices)

    @property
    def zh_dict_count(self) -> int:
        return len(self._zh_to_en)

    @property
    def is_loaded(self) -> bool:
        return bool(self._prices)

    def load_cache(self) -> bool:
        """從本地 JSON 快取載入上次同步的市價與繁中字典（耗時 < 5ms）。"""
        if not self.cache_path.is_file():
            return False
        try:
            with open(self.cache_path, encoding="utf-8") as f:
                data = json.load(f)
            self.league = str(data.get("league", ""))
            self.available_leagues = [str(x) for x in data.get("available_leagues", [])]
            self.divine_in_exalted = max(1.0, float(data.get("divine_in_exalted", 100.0)))
            self.updated_at = float(data.get("updated_at", 0.0))
            self.source = str(data.get("source", ""))
            self._zh_to_en = {
                str(k): str(v) for k, v in (data.get("zh_to_en") or {}).items()
            }
            self._prices = {}
            for k, v in (data.get("prices") or {}).items():
                if not isinstance(v, dict):
                    continue
                self._prices[str(k).lower()] = PriceEntry(
                    name_en=str(v.get("name_en", k)),
                    category=str(v.get("category", "")),
                    price_divine=float(v.get("price_divine", 0.0)),
                    price_exalted=float(v.get("price_exalted", 0.0)),
                    base_type=str(v.get("base_type", "")),
                    quantity=int(v.get("quantity", 0)),
                )
            return bool(self._prices)
        except Exception as exc:
            logger.warning("讀取物價快取失敗：%s", exc)
            return False

    def save_cache(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "league": self.league,
            "available_leagues": self.available_leagues,
            "divine_in_exalted": self.divine_in_exalted,
            "updated_at": self.updated_at,
            "source": self.source,
            "zh_to_en": self._zh_to_en,
            "prices": {
                k: {
                    "name_en": v.name_en,
                    "category": v.category,
                    "price_divine": round(v.price_divine, 5),
                    "price_exalted": round(v.price_exalted, 2),
                    "base_type": v.base_type,
                    "quantity": v.quantity,
                }
                for k, v in self._prices.items()
            },
        }
        with open(self.cache_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)

    def sync_from_online(
        self,
        *,
        league: Optional[str] = None,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> dict[str, int | str | float]:
        """
        雙來源同步 POE2 即時市價：優先使用 poe.ninja POE2 API（季初穩定快速、含完整預兆／通貨／傳奇），
        若 poe.ninja 失敗則自動退回 poe2scout，並更新繁體中文對照字典。
        """
        def _emit(msg: str) -> None:
            if on_status is not None:
                on_status(msg)

        lname = ""
        div_rate = 100.0
        avail_leagues: list[str] = []
        new_prices: dict[str, PriceEntry] = {}
        used_source = ""
        ninja_err: Exception | None = None

        try:
            lname, div_rate, avail_leagues, new_prices = self._sync_from_poe_ninja(
                league=league, emit=_emit
            )
            used_source = "poe.ninja"
        except Exception as exc:
            ninja_err = exc
            logger.warning("poe.ninja POE2 同步失敗，自動切換至 poe2scout：%s", exc)
            _emit("poe.ninja 連線異常，自動切換至 poe2scout 備援來源…")

        if not new_prices:
            try:
                lname, div_rate, avail_leagues, new_prices = self._sync_from_poe2scout(
                    league=league, emit=_emit
                )
                used_source = "poe2scout"
            except Exception as scout_exc:
                raise RuntimeError(
                    f"雙物價來源皆無法連線（poe.ninja：{ninja_err}；poe2scout：{scout_exc}）"
                ) from scout_exc

        # 繁體中文 ↔ 英文物品名稱對照表（若本地已有大量條目且本次抓失敗仍保留舊表）
        _emit("正在同步繁體中文 ↔ 英文物品字典…")
        fetched_dict = fetch_zh_to_en_dictionary()
        if fetched_dict:
            self._zh_to_en.update(fetched_dict)

        self.league = lname
        self.available_leagues = avail_leagues
        self.divine_in_exalted = div_rate
        self.source = used_source
        self._prices = new_prices
        self.updated_at = time.time()
        self.save_cache()

        _emit(
            f"同步完成 [{used_source}]！賽季 {lname} · 1 Div ≈ {div_rate:.0f} Ex · "
            f"共 {len(new_prices)} 筆市價 · {len(self._zh_to_en)} 筆繁中對照"
        )
        return {
            "league": self.league,
            "source": self.source,
            "items": len(self._prices),
            "zh_dict": len(self._zh_to_en),
            "divine_in_exalted": self.divine_in_exalted,
        }

    @staticmethod
    def _sync_from_poe_ninja(
        *,
        league: Optional[str],
        emit: Callable[[str], None],
    ) -> tuple[str, float, list[str], dict[str, PriceEntry]]:
        """從 poe.ninja POE2 API 抓取即時匯率、祭祀預兆、通貨與全分類傳奇報價。"""
        base = "https://poe.ninja/poe2/api"
        emit("正在連線 poe.ninja 查詢 POE2 活躍賽季…")
        idx_data = _http_get_json(f"{base}/data/index-state", timeout=12.0)
        econ_leagues = idx_data.get("economyLeagues") or []
        if not econ_leagues:
            raise RuntimeError("poe.ninja 未回傳任何活躍經濟賽季")

        avail = [str(lg.get("name")) for lg in econ_leagues if lg.get("name")]
        chosen_name = ""
        if league:
            for nm in avail:
                if nm.lower() == league.lower():
                    chosen_name = nm
                    break
        if not chosen_name:
            chosen_name = avail[0]

        q_lg = urllib.parse.quote(chosen_name)
        div_rate = 100.0
        new_prices: dict[str, PriceEntry] = {}

        # 1. Exchange 通貨與祭祀預兆（Currency / Ritual / Fragments）
        for ex_type, cat_name in (
            ("Currency", "currency"),
            ("Ritual", "ritual"),
            ("Fragments", "fragments"),
        ):
            emit(f"[poe.ninja] 正在同步 {ex_type}（{chosen_name}）…")
            try:
                data = _http_get_json(
                    f"{base}/economy/exchange/current/overview?league={q_lg}&type={ex_type}",
                    timeout=14.0,
                )
            except Exception as exc:
                logger.warning("poe.ninja Exchange %s 失敗：%s", ex_type, exc)
                continue

            core = data.get("core") or {}
            rates = core.get("rates") or {}
            if rates.get("exalted"):
                try:
                    r_val = float(rates["exalted"])
                    if r_val > 1.0:
                        div_rate = r_val
                except (TypeError, ValueError):
                    pass
            primary_cur = str(core.get("primary") or "divine").lower()

            id_to_meta: dict[str, dict] = {
                str(it.get("id")): it
                for it in (data.get("items") or [])
                if isinstance(it, dict) and it.get("id")
            }
            for line in data.get("lines") or []:
                if not isinstance(line, dict):
                    continue
                lid = str(line.get("id") or "")
                meta = id_to_meta.get(lid)
                if not meta:
                    continue
                name_en = str(meta.get("name") or "").strip()
                if not name_en:
                    continue
                pv = float(line.get("primaryValue") or 0.0)
                if pv <= 0.0:
                    continue
                if primary_cur == "exalted":
                    ex_val = pv
                    div_val = pv / max(1.0, div_rate)
                else:
                    div_val = pv
                    ex_val = pv * div_rate
                key = name_en.lower()
                prev = new_prices.get(key)
                if prev is None or ex_val > prev.price_exalted:
                    new_prices[key] = PriceEntry(
                        name_en=name_en,
                        category=cat_name,
                        price_divine=div_val,
                        price_exalted=ex_val,
                        base_type="",
                        quantity=int(line.get("volumePrimaryValue") or 0),
                    )

        # Divine / Exalted 本體保底值（避免 Exchange 主貨幣省略自身）
        new_prices.setdefault(
            "divine orb",
            PriceEntry("Divine Orb", "currency", 1.0, div_rate),
        )
        new_prices.setdefault(
            "exalted orb",
            PriceEntry("Exalted Orb", "currency", 1.0 / max(1.0, div_rate), 1.0),
        )

        # 2. 全分類傳奇裝備（Stash Item Overview）
        unique_types = (
            ("UniqueArmours", "unique:armour"),
            ("UniqueWeapons", "unique:weapon"),
            ("UniqueAccessories", "unique:accessory"),
            ("UniqueJewels", "unique:jewel"),
            ("UniqueFlasks", "unique:flask"),
            ("UniqueCharms", "unique:charm"),
        )
        for idx_u, (u_type, cat_name) in enumerate(unique_types, start=1):
            emit(f"[poe.ninja] 正在同步傳奇 ({idx_u}/{len(unique_types)})：{u_type}…")
            try:
                data = _http_get_json(
                    f"{base}/economy/stash/current/item/overview?league={q_lg}&type={u_type}",
                    timeout=14.0,
                )
            except Exception as exc:
                logger.warning("poe.ninja Unique %s 失敗：%s", u_type, exc)
                continue

            core = data.get("core") or {}
            primary_cur = str(core.get("primary") or "divine").lower()
            for line in data.get("lines") or []:
                if not isinstance(line, dict):
                    continue
                name_en = str(line.get("name") or "").strip()
                if not name_en:
                    continue
                pv = float(line.get("primaryValue") or 0.0)
                if pv <= 0.0:
                    continue
                if primary_cur == "exalted":
                    ex_val = pv
                    div_val = pv / max(1.0, div_rate)
                else:
                    div_val = pv
                    ex_val = pv * div_rate
                key = name_en.lower()
                # 傳奇若有多個變體（含已腐化或不同基底），優先取非腐化或較合理代表價（保留最高 listingCount）
                qty = int(line.get("listingCount") or 0)
                prev = new_prices.get(key)
                if prev is None or (not line.get("corrupted") and qty >= prev.quantity):
                    new_prices[key] = PriceEntry(
                        name_en=name_en,
                        category=cat_name,
                        price_divine=div_val,
                        price_exalted=ex_val,
                        base_type=str(line.get("baseType") or ""),
                        quantity=qty,
                    )

        if len(new_prices) < 20:
            raise RuntimeError(f"poe.ninja 回傳報價過少（僅 {len(new_prices)} 筆）")
        return chosen_name, div_rate, avail, new_prices

    def _sync_from_poe2scout(
        self,
        *,
        league: Optional[str],
        emit: Callable[[str], None],
    ) -> tuple[str, float, list[str], dict[str, PriceEntry]]:
        """備援來源：從 api.poe2scout.com 同步祭祀預兆、通貨與傳奇市價。"""
        emit("正在查詢 poe2scout 活躍賽季與 Divine 匯率…")
        leagues = fetch_available_leagues()
        if not leagues:
            raise RuntimeError("無法從 poe2scout 取得賽季清單")

        avail = [str(lg.get("Value")) for lg in leagues if lg.get("Value")]
        chosen = None
        if league:
            chosen = next(
                (lg for lg in leagues if str(lg.get("Value")).lower() == league.lower()),
                None,
            )
        if chosen is None:
            chosen = next((lg for lg in leagues if lg.get("IsCurrent")), leagues[0])

        lname = str(chosen.get("Value") or "Standard")
        div_rate = float(chosen.get("DivinePrice") or 100.0)
        if div_rate <= 0:
            div_rate = 100.0
        q_league = urllib.parse.quote(lname)

        emit(f"[poe2scout] 賽季：{lname}（1 Div ≈ {div_rate:.0f} Ex），正在載入分類目錄…")
        cats_resp = _http_get_json(f"{_POE2SCOUT_BASE}/Leagues/{q_league}/Items/Categories")
        unique_cats = [
            str(c.get("ApiId"))
            for c in (cats_resp.get("UniqueCategories") or [])
            if c.get("ApiId")
        ]
        if not unique_cats:
            unique_cats = ["accessory", "armour", "flask", "jewel", "map", "weapon"]

        new_prices: dict[str, PriceEntry] = {}
        for cur_cat in ("ritual", "currency", "fragments"):
            emit(f"[poe2scout] 正在同步 {cur_cat} 市價…")
            self._fetch_paginated_category(
                new_prices,
                endpoint=f"{_POE2SCOUT_BASE}/Leagues/{q_league}/Currencies/ByCategory",
                category=cur_cat,
                is_unique=False,
                div_rate=div_rate,
            )

        unique_before = len(new_prices)
        for idx, ucat in enumerate(unique_cats, start=1):
            emit(f"[poe2scout] 正在同步傳奇分類 ({idx}/{len(unique_cats)})：{ucat}…")
            self._fetch_paginated_category(
                new_prices,
                endpoint=f"{_POE2SCOUT_BASE}/Leagues/{q_league}/Uniques/ByCategory",
                category=ucat,
                is_unique=True,
                div_rate=div_rate,
            )

        if len(new_prices) == unique_before and leagues:
            ref_league = str(leagues[0].get("Value") or "")
            if ref_league and ref_league.lower() != lname.lower():
                q_ref = urllib.parse.quote(ref_league)
                emit(f"{lname} 無傳奇報價，自動以 {ref_league} Divine 價補齊傳奇參考…")
                for ucat in unique_cats:
                    self._fetch_paginated_category(
                        new_prices,
                        endpoint=f"{_POE2SCOUT_BASE}/Leagues/{q_ref}/Uniques/ByCategory",
                        category=ucat,
                        is_unique=True,
                        div_rate=div_rate,
                    )

        return lname, div_rate, avail, new_prices

    @staticmethod
    def _fetch_paginated_category(
        out: dict[str, PriceEntry],
        *,
        endpoint: str,
        category: str,
        is_unique: bool,
        div_rate: float,
        max_pages: int = 12,
    ) -> None:
        page = 1
        while page <= max_pages:
            qs = urllib.parse.urlencode(
                {
                    "category": category,
                    "page": page,
                    "perPage": 250,
                    "referenceCurrency": "divine",
                }
            )
            try:
                resp = _http_get_json(f"{endpoint}?{qs}", timeout=18.0)
            except Exception as exc:
                logger.warning("拉取 %s 第 %d 頁失敗：%s", category, page, exc)
                break
            items = resp.get("Items") or []
            for row in items:
                name = str(
                    (row.get("Name") if is_unique else row.get("Text"))
                    or row.get("Text")
                    or ""
                ).strip()
                if not name:
                    continue
                p_div = row.get("CurrentPrice")
                if p_div is None:
                    continue
                try:
                    p_div_f = max(0.0, float(p_div))
                except (TypeError, ValueError):
                    continue
                p_ex = p_div_f * div_rate
                base = str(row.get("Type") or "")
                qty = int(row.get("CurrentQuantity") or 0)
                key = name.lower()
                # 若同名傳奇有多個變體（如腐化／不同基底），取較高價或現有較高參考避免漏高價
                prev = out.get(key)
                if prev is None or p_div_f > prev.price_divine:
                    out[key] = PriceEntry(
                        name_en=name,
                        category=category,
                        price_divine=p_div_f,
                        price_exalted=p_ex,
                        base_type=base,
                        quantity=qty,
                    )
            total_pages = int(resp.get("Pages") or 1)
            if page >= total_pages or not items:
                break
            page += 1

    def translate_to_english(self, name: str) -> str:
        """若為繁體中文名稱則自動翻譯為官方英文名稱，否則原樣回傳。"""
        clean = (name or "").strip()
        if not clean:
            return ""
        return self._zh_to_en.get(clean, clean)

    def _build_en_to_zh_map(self) -> dict[str, str]:
        rev: dict[str, str] = {}
        for zh, en in self._zh_to_en.items():
            key = en.strip().lower()
            if key and key not in rev:
                rev[key] = zh
        return rev

    def translate_to_chinese(self, name: str) -> str:
        """若為英文名稱則查反向字典回傳繁體中文名稱，找不到則原樣回傳。"""
        clean = (name or "").strip()
        if not clean:
            return ""
        rev = self._build_en_to_zh_map()
        return rev.get(clean.lower(), clean)

    def list_catalog_items(self) -> list[CatalogItem]:
        """
        輸出目前物價庫內所有物品（含繁中譯名、英文原名、大分類與即時估價），
        依 Divine 市價由高到低排序，供祭祀黑白名單選單直接使用。
        """
        rev = self._build_en_to_zh_map()
        out: list[CatalogItem] = []
        for key, entry in self._prices.items():
            cat_l = entry.category.lower()
            if cat_l == "ritual":
                group = "ritual"
            elif cat_l in ("currency", "fragments"):
                group = "currency"
            else:
                group = "unique"
            out.append(
                CatalogItem(
                    name_zh=rev.get(key, ""),
                    name_en=entry.name_en,
                    category=entry.category,
                    group=group,
                    price_divine=entry.price_divine,
                    price_exalted=entry.price_exalted,
                )
            )
        out.sort(key=lambda it: (it.price_divine, it.name_en.lower()), reverse=True)
        return out

    def lookup_name(self, name: str) -> Optional[PriceEntry]:
        """以中文或英文名稱查詢即時市價。"""
        clean = (name or "").strip()
        if not clean:
            return None
        direct = self._prices.get(clean.lower())
        if direct is not None:
            return direct
        en_name = self._zh_to_en.get(clean)
        if en_name:
            return self._prices.get(en_name.lower())
        return None

    def lookup_item(self, item: ParsedItem) -> Optional[PriceEntry]:
        """從 ParsedItem 查詢市價（依序嘗試名稱、基底與英文翻譯）。"""
        if item.name:
            hit = self.lookup_name(item.name)
            if hit is not None:
                return hit
        if item.base_type and item.base_type != item.name:
            hit = self.lookup_name(item.base_type)
            if hit is not None:
                return hit
        return None
