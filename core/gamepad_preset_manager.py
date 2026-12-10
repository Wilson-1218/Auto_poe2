"""
實體手把預設設定檔管理器 (Gamepad Preset Manager)

管理兩類預設：
  - 內建預設（presets/*.json）：隨程式發布，唯讀
  - 使用者自訂（config/gamepad_presets/*.json）：可新增、刪除

預設 JSON 格式：
{
  "name": "顯示名稱",
  "description": "說明文字",
  "physical_bindings": [
    {"physical_button": "BTN_SOUTH", "button": "A"},
    ...
  ]
}
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from core.paths import app_base_dir

logger = logging.getLogger(__name__)

# ── 路徑常數 ────────────────────────────────────────────────────────────
BUILTIN_DIR: Path = app_base_dir() / "presets"
USER_DIR: Path = app_base_dir() / "config" / "gamepad_presets"


def _name_to_slug(name: str) -> str:
    """將顯示名稱轉為安全的檔名（小寫英數字與底線）。"""
    slug = name.lower().strip()
    slug = re.sub(r"[^a-z0-9]+", "_", slug)
    slug = slug.strip("_")
    return slug or "custom"


class GamepadPresetManager:
    """
    實體手把預設設定檔管理器。

    使用方式：
        gpm = GamepadPresetManager()
        presets = gpm.list_all()             # 取得所有預設（內建 + 使用者）
        bindings = gpm.load(presets[0]["path"])  # 載入某預設的 physical_bindings
        gpm.save_user("我的手把", "說明", bindings)  # 儲存自訂預設
        gpm.delete_user(path)                # 刪除使用者預設
    """

    # ── 公開 API ─────────────────────────────────────────────────────────

    def list_all(self) -> list[dict]:
        """
        回傳所有可用預設的摘要清單（先內建，再使用者自訂）。

        每項格式：
            {
              "name":        str,   # 顯示名稱
              "description": str,   # 說明文字（可為空字串）
              "is_builtin":  bool,  # True = 內建；False = 使用者自訂
              "path":        Path,  # JSON 檔案完整路徑
            }
        """
        results: list[dict] = []

        for src_dir, is_builtin in [(BUILTIN_DIR, True), (USER_DIR, False)]:
            if not src_dir.exists():
                continue
            for json_path in sorted(src_dir.glob("*.json")):
                try:
                    meta = self._read_meta(json_path)
                    meta["is_builtin"] = is_builtin
                    meta["path"] = json_path
                    results.append(meta)
                except Exception as e:
                    logger.info(f"[GamepadPresetManager] 無法讀取 {json_path.name}：{e}")

        return results

    def load(self, path: Path | str) -> list[dict]:
        """
        讀取指定預設檔，返回 physical_bindings 清單。

        Args:
            path: 預設 JSON 檔案路徑。

        Returns:
            physical_bindings 清單，每項格式為
            {"physical_button": str, "button": str}。

        Raises:
            FileNotFoundError: 檔案不存在。
            ValueError: JSON 格式錯誤或缺少 physical_bindings 欄位。
        """
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"預設檔不存在：{path}")

        with open(path, encoding="utf-8") as f:
            data = json.load(f)

        if "physical_bindings" not in data:
            raise ValueError(f"預設檔缺少 physical_bindings 欄位：{path.name}")

        bindings = data["physical_bindings"]
        if not isinstance(bindings, list):
            raise ValueError(f"physical_bindings 必須是陣列：{path.name}")

        return bindings

    def save_user(
        self,
        name: str,
        description: str,
        bindings: list[dict],
    ) -> Path:
        """
        將目前 physical_bindings 儲存為使用者自訂預設。

        名稱相同的預設會被覆蓋。

        Args:
            name:        顯示名稱（不可為空）。
            description: 說明文字。
            bindings:    physical_bindings 清單。

        Returns:
            儲存後的 JSON 檔案路徑。
        """
        name = name.strip()
        if not name:
            raise ValueError("預設名稱不可為空。")

        USER_DIR.mkdir(parents=True, exist_ok=True)

        slug = _name_to_slug(name)
        dest = USER_DIR / f"{slug}.json"

        # 若 slug 衝突但名稱不同，加上序號避免覆蓋錯誤的檔案
        if dest.exists():
            try:
                existing = self._read_meta(dest)
                if existing.get("name", "") != name:
                    for i in range(2, 100):
                        candidate = USER_DIR / f"{slug}_{i}.json"
                        if not candidate.exists():
                            dest = candidate
                            break
            except Exception:
                pass

        data = {
            "name":              name,
            "description":       description,
            "physical_bindings": bindings,
        }
        with open(dest, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

        logger.info(f"[GamepadPresetManager] 已儲存自訂預設：{dest.name}")
        return dest

    def delete_user(self, path: Path | str) -> None:
        """
        刪除使用者自訂預設。拒絕刪除內建預設。

        Args:
            path: 要刪除的 JSON 檔案路徑。

        Raises:
            PermissionError: 嘗試刪除內建預設時拋出。
            FileNotFoundError: 檔案不存在。
        """
        path = Path(path).resolve()
        user_dir_resolved = USER_DIR.resolve()

        try:
            path.relative_to(user_dir_resolved)
        except ValueError:
            raise PermissionError(f"無法刪除內建預設：{path.name}")

        if not path.exists():
            raise FileNotFoundError(f"預設檔不存在：{path}")

        path.unlink()
        logger.info(f"[GamepadPresetManager] 已刪除使用者預設：{path.name}")

    # ── 私有 ─────────────────────────────────────────────────────────────

    @staticmethod
    def _read_meta(path: Path) -> dict:
        """讀取 JSON 檔並返回 {name, description} 摘要（不含 physical_bindings）。"""
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return {
            "name":        data.get("name", path.stem),
            "description": data.get("description", ""),
        }
