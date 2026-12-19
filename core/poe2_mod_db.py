"""
core/poe2_mod_db.py
POE2 官方繁體中文詞綴資料庫（串接 GGG 官方 pathofexile.tw/api/trade2/data/stats）。

特性：
  - 免 API Key、免手動打字：一次拉取官方全部隨機屬性（2,500+ 條）、基底詞綴、褻瀆詞綴、附魔與符文詞綴。
  - 本地快取於 config/poe2_mod_cache.json（< 5ms 載入），支援空白分隔多關鍵字模糊搜尋（例：「友方 傷害」）。
  - 自動為含「更多／增加」之負面地圖詞綴補上對應「更少／減少」搜尋條目，完美涵蓋換界石危險詞。
"""

from __future__ import annotations

import json
import logging
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from core.paths import app_base_dir

logger = logging.getLogger(__name__)

_USER_AGENT = "Auto_POE2/2.0 (Mod-Catalog; github.com/Wilson-1218/Auto_poe2)"
_GGG_STATS_TW_URL = "https://pathofexile.tw/api/trade2/data/stats"
MOD_CACHE_PATH = app_base_dir() / "config" / "poe2_mod_cache.json"

_KEEP_GROUPS: dict[str, str] = {
    "explicit": "隨機屬性",
    "implicit": "基底詞綴",
    "desecrated": "褻瀆詞綴",
    "fractured": "破裂詞綴",
    "enchant": "附魔詞綴",
    "rune": "符文／魂核",
}

_WAYSTONE_HINTS: tuple[str, ...] = (
    "區域中",
    "怪物",
    "玩家",
    "地圖",
    "點燃地面",
    "冰緩地面",
    "感電地面",
    "藥劑充能",
    "冷卻時間恢復率",
    "無法回復",
    "無法偷取",
    "元素要害",
    "時間鎖鏈",
    "脆弱",
    "衰弱",
    "怪群大小",
    "換界石",
    "首領",
    "傳奇怪物",
    "稀有怪物",
)


@dataclass(frozen=True)
class ModEntry:
    """單條官方 POE2 詞綴資料。"""

    id: str
    text: str          # 官方詞綴模板（以 # 代表數值，例如「增加#%精魂」）
    group: str         # explicit | implicit | desecrated | fractured | enchant | rune
    group_label: str   # 隨機屬性 | 基底詞綴 | …
    is_waystone: bool = False


def _looks_like_waystone_mod(text: str) -> bool:
    return any(tok in text for tok in _WAYSTONE_HINTS)


class Poe2ModDatabase:
    """POE2 官方繁體中文詞綴目錄與模糊搜尋器。"""

    def __init__(self, cache_path: Optional[Path] = None) -> None:
        self.cache_path = cache_path or MOD_CACHE_PATH
        self.updated_at: float = 0.0
        self._entries: list[ModEntry] = []

    @property
    def is_loaded(self) -> bool:
        return bool(self._entries)

    @property
    def count(self) -> int:
        return len(self._entries)

    def all_entries(self) -> list[ModEntry]:
        """回傳全部已載入的官方詞綴條目清單副本。"""
        return list(self._entries)

    def load_cache(self) -> bool:
        if not self.cache_path.is_file():
            return False
        try:
            with open(self.cache_path, encoding="utf-8") as f:
                data = json.load(f)
            self.updated_at = float(data.get("updated_at", 0.0))
            entries: list[ModEntry] = []
            for row in data.get("entries") or []:
                txt = str(row.get("text", "")).strip()
                if not txt:
                    continue
                entries.append(
                    ModEntry(
                        id=str(row.get("id", "")),
                        text=txt,
                        group=str(row.get("group", "explicit")),
                        group_label=str(row.get("group_label", "隨機屬性")),
                        is_waystone=bool(row.get("is_waystone", False)),
                    )
                )
            self._entries = entries
            return bool(self._entries)
        except Exception as exc:
            logger.warning("讀取詞綴快取失敗：%s", exc)
            return False

    def save_cache(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": self.updated_at,
            "entries": [
                {
                    "id": e.id,
                    "text": e.text,
                    "group": e.group,
                    "group_label": e.group_label,
                    "is_waystone": e.is_waystone,
                }
                for e in self._entries
            ],
        }
        with open(self.cache_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)

    def sync_from_online(
        self, *, on_status: Optional[Callable[[str], None]] = None
    ) -> int:
        """從 GGG 官方繁中交易網拉取全部 POE2 詞綴並寫入本地快取。"""
        if on_status is not None:
            on_status("正在從 POE2 官方 API 同步繁體中文詞綴庫…")
        req = urllib.request.Request(
            _GGG_STATS_TW_URL,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))

        groups = raw.get("result") or []
        seen_text_per_group: set[tuple[str, str]] = set()
        entries: list[ModEntry] = []

        for grp in groups:
            gid = str(grp.get("id") or "")
            if gid not in _KEEP_GROUPS:
                continue
            glabel = _KEEP_GROUPS[gid]
            for row in grp.get("entries") or []:
                txt = str(row.get("text") or "").strip()
                if not txt or "\n" in txt:
                    # 跳過多行合成描述，保留單行標準詞綴；若為雙行則逐行拆分
                    if "\n" in txt:
                        for sub in txt.splitlines():
                            sub = sub.strip()
                            if sub and (gid, sub) not in seen_text_per_group:
                                seen_text_per_group.add((gid, sub))
                                entries.append(
                                    ModEntry(
                                        id=str(row.get("id") or ""),
                                        text=sub,
                                        group=gid,
                                        group_label=glabel,
                                        is_waystone=_looks_like_waystone_mod(sub),
                                    )
                                )
                    continue

                if (gid, txt) not in seen_text_per_group:
                    seen_text_per_group.add((gid, txt))
                    is_ws = _looks_like_waystone_mod(txt)
                    entries.append(
                        ModEntry(
                            id=str(row.get("id") or ""),
                            text=txt,
                            group=gid,
                            group_label=glabel,
                            is_waystone=is_ws,
                        )
                    )
                    # GGG 負面詞常以「更多／增加」存於同一 id，為地圖玩家詞補上「更少／減少」便於搜尋
                    if is_ws and "玩家" in txt:
                        for pos_tok, neg_tok in (("更多", "更少"), ("增加", "減少")):
                            if pos_tok in txt:
                                inv = txt.replace(pos_tok, neg_tok, 1)
                                if (gid, inv) not in seen_text_per_group:
                                    seen_text_per_group.add((gid, inv))
                                    entries.append(
                                        ModEntry(
                                            id=str(row.get("id") or "") + ":neg",
                                            text=inv,
                                            group=gid,
                                            group_label=glabel,
                                            is_waystone=True,
                                        )
                                    )

        self._entries = entries
        self.updated_at = time.time()
        self.save_cache()
        if on_status is not None:
            on_status(f"詞綴庫同步完成！共 {len(entries)} 條官方繁中詞綴")
        return len(entries)

    def search(
        self,
        query: str = "",
        *,
        group: str = "explicit",
        waystone_only: bool = False,
        limit: int = 300,
    ) -> list[ModEntry]:
        """
        多關鍵字（空白分隔）即時搜尋詞綴。
        group 可為 "all" | "explicit" | "implicit" | "desecrated" | "fractured" | "enchant" | "rune"。
        """
        tokens = [t.strip().lower() for t in (query or "").split() if t.strip()]
        out: list[ModEntry] = []
        seen_text: set[str] = set()
        for e in self._entries:
            if group != "all" and e.group != group:
                continue
            if waystone_only and not e.is_waystone:
                continue
            if tokens:
                tl = e.text.lower()
                if not all(tok in tl for tok in tokens):
                    continue
            if e.text in seen_text:
                continue
            seen_text.add(e.text)
            out.append(e)
            if len(out) >= limit:
                break
        return out
