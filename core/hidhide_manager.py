"""
HidHide 管理器 (HidHide Manager)

封裝與 HidHide CLI 工具的互動，用於解決「Double Input」問題：
當實體手把與虛擬手把同時連接時，遊戲會收到雙重輸入訊號。
HidHide 可將實體手把對其他應用程式隱藏，只讓本程式（白名單）看到它。

HidHide 下載：https://github.com/nefarius/HidHide/releases

運作流程：
  1. setup()       - 將本程式加入白名單 + 啟用 Cloaking
  2. hide_device() - 將實體手把加入隱藏清單（對遊戲隱形）
  3. cleanup()     - 程式關閉時停用 Cloaking + 移除白名單

若系統未安裝 HidHide，所有方法皆安全空轉，不拋出例外。

重要：所有 CLI 操作均需以系統管理員身份執行。
裝置枚舉改用 Windows Registry API，無需管理員且不會掛起。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

# HidHide CLI 可能的安裝路徑（按優先序嘗試）
_CLI_CANDIDATES: list[str] = [
    r"C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe",
    r"C:\Program Files (x86)\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe",
]

# ──────────────────────────────────────────────────────────────────────────────
# 裝置廠商識別表
# ──────────────────────────────────────────────────────────────────────────────

# VID（4 位 16 進位大寫）→ 廠商友善名稱
_VID_VENDOR: dict[str, str] = {
    "045E": "Microsoft",
    "054C": "Sony",
    "057E": "Nintendo",
    "0738": "Mad Catz",
    "046D": "Logitech",
    "1532": "Razer",
    "0F0D": "HORI",
    "2DC8": "8BitDo",
    "0079": "DragonRise",
    "044F": "Thrustmaster",
    "28DE": "Valve (Steam)",
    "0E6F": "PDP",
    "24C6": "PowerA",
}

# 透過廠商 VID 或描述判斷是否為遊戲控制器類別
_GAMING_DESC_KEYWORDS = frozenset(
    ("game controller", "gamepad", "joystick", "xinput", "rumble", "vibration")
)
_EXCLUDE_DESC_KEYWORDS = frozenset(
    ("keyboard", " mouse", " pointer", "system controller",
     "consumer control", "touchpad")
)
# 這些 VID 的裝置幾乎確定是遊戲控制器（遊戲主機廠商），無論描述如何
_CONSOLE_MAKER_VIDS = frozenset({"057E", "054C", "0F0D", "2DC8"})
# VID_057E PID_2009/2007 = Switch Pro Controller；用於自動建議
_SWITCH_VIDS = frozenset({"057E"})


def _find_cli() -> str | None:
    """尋找 HidHideCLI.exe，若不存在則返回 None。"""
    for path in _CLI_CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


def _vid_from_key(vid_pid_str: str) -> str:
    """從 'VID_XXXX&PID_YYYY' 字串中提取 VID（大寫 4 字元）。"""
    m = re.search(r"VID_([0-9A-Fa-f]{4})", vid_pid_str, re.IGNORECASE)
    return m.group(1).upper() if m else ""


def _is_gaming_device(vid_pid_key: str, desc: str, is_virtual: bool) -> bool:
    """
    判斷此 HID 裝置是否屬於遊戲控制器類型，用於過濾無關的 HID 裝置
    （鍵盤、滑鼠、USB Hub、指紋辦識器等）。

    過濾規則（優先順序）：
      1. 描述含排除關鍵字（keyboard / mouse / pointer / system controller…）→ 排除
      2. 是 ViGEm 虛擬手把（IG_ 標識）→ 納入
      3. VID 屬於遊戲主機廠商（Nintendo / Sony / HORI / 8BitDo）→ 納入
      4. 描述含遊戲控制器關鍵字 → 納入
      5. 其他 → 排除
    """
    desc_lower = desc.lower()
    # 步驟 1：排除明確的非遊戲裝置
    if any(kw in desc_lower for kw in _EXCLUDE_DESC_KEYWORDS):
        return False
    # 步驟 2：ViGEm 虛擬手把
    if is_virtual:
        return True
    # 步驟 3：遊戲主機廠商 VID
    vid = _vid_from_key(vid_pid_key)
    if vid in _CONSOLE_MAKER_VIDS:
        return True
    # 步驟 4：描述關鍵字
    return any(kw in desc_lower for kw in _GAMING_DESC_KEYWORDS)


def _enumerate_hid_devices() -> list[dict]:
    """
    透過 Windows Registry 枚舉 HID 裝置。

    比 HidHide CLI `--dev-gaming`（已知在某些組態下掛死）更可靠：
      - 不需要管理員權限
      - 不呼叫 HidHide Filter Driver，不會掛起
      - 直接讀取系統裝置登錄，資料即時且準確

    Returns:
        裝置列表，每項為：
          {
            "name":       str   - 裝置友善名稱
            "instance_id": str  - Windows Device Instance ID
                                  格式：HID\\VID_XXXX&PID_XXXX[&IG_NN]\\INSTANCEID
                                  此格式與 HidHide --dev-hide 相容
            "is_virtual": bool  - True = ViGEm 虛擬手把（含 IG_ 識別符）
            "vendor":     str   - 廠商名稱（Nintendo / Microsoft / Sony …）
          }
    """
    if sys.platform != "win32":
        return []

    devices: list[dict] = []
    try:
        import winreg

        enum_root = r"SYSTEM\CurrentControlSet\Enum\HID"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, enum_root) as root:
            i = 0
            while True:
                try:
                    vid_pid_key = winreg.EnumKey(root, i)
                    i += 1
                except OSError:
                    break  # 枚舉完畢
                try:
                    with winreg.OpenKey(root, vid_pid_key) as vp_key:
                        j = 0
                        while True:
                            try:
                                instance = winreg.EnumKey(vp_key, j)
                                j += 1
                            except OSError:
                                break
                            try:
                                with winreg.OpenKey(vp_key, instance) as inst_key:
                                    # 讀取裝置描述（可能含 "@...,;" 前綴，取最後一段）
                                    try:
                                        desc = winreg.QueryValueEx(inst_key, "DeviceDesc")[0]
                                        if ";" in desc:
                                            desc = desc.rsplit(";", 1)[-1].strip()
                                    except OSError:
                                        desc = vid_pid_key

                                    # ViGEm 虛擬手把的 VID/PID 組包含 IG_XX 子字串
                                    is_virtual = "IG_" in vid_pid_key.upper()

                                    if not _is_gaming_device(vid_pid_key, desc, is_virtual):
                                        continue

                                    # Windows Device Instance ID（HidHide 相容格式）
                                    instance_id = f"HID\\{vid_pid_key}\\{instance}"

                                    vid = _vid_from_key(vid_pid_key)
                                    vendor = _VID_VENDOR.get(vid, "Unknown")

                                    devices.append({
                                        "name":        desc,
                                        "instance_id": instance_id,
                                        "is_virtual":  is_virtual,
                                        "vendor":      vendor,
                                    })
                            except OSError:
                                continue
                except OSError:
                    continue
    except Exception as e:
        print(f"[HidHideManager] Registry 枚舉 HID 裝置失敗：{e}")
    return devices


class HidHideManager:
    """
    HidHide CLI 的 Python 封裝。

    所有公開方法在 HidHide 不可用時皆安全空轉並輸出提示，
    呼叫端無需判斷 available 屬性即可安全呼叫任何方法。
    """

    def __init__(self) -> None:
        self._cli: str | None = _find_cli()
        self._cloaking_active = False
        self._registered = False

        if self._cli:
            print(f"[HidHideManager] 已找到 HidHide CLI：{self._cli}")
        else:
            print(
                "[HidHideManager] 未偵測到 HidHide，屏蔽功能無效。\n"
                "  若需使用，請從以下網址安裝：\n"
                "  https://github.com/nefarius/HidHide/releases"
            )

    # ── 屬性 ──────────────────────────────────────────────────────────

    @property
    def available(self) -> bool:
        """HidHide CLI 是否存在於系統上。"""
        return self._cli is not None

    @property
    def cloaking_active(self) -> bool:
        """本管理器追蹤的 Cloaking 狀態（快取值，非即時查詢）。"""
        return self._cloaking_active

    # ── 高階操作 ──────────────────────────────────────────────────────

    def setup(self) -> bool:
        """
        一鍵完成隱藏準備：
          1. 將 sys.executable 加入白名單。
          2. 啟用 Cloaking。

        Returns:
            True = 全部成功；False = HidHide 不可用或有步驟失敗。
        """
        if not self.available:
            return False
        return self.register_process() and self.enable_cloaking()

    def cleanup(self) -> None:
        """
        清理所有 HidHide 設定，在程式關閉時呼叫。
        確保其他應用程式可以重新看到實體手把。
        """
        if not self.available:
            return
        if self._cloaking_active:
            self.disable_cloaking()
        if self._registered:
            self.unregister_process()

    # ── 白名單管理 ────────────────────────────────────────────────────

    def register_process(self) -> bool:
        """將目前 Python 執行檔加入 HidHide 白名單（允許看到被隱藏的裝置）。"""
        exe = sys.executable
        ok, out = self._run("--app-reg", exe)
        if ok:
            self._registered = True
            print(f"[HidHideManager] 已加入白名單：{exe}")
        else:
            print(f"[HidHideManager] 加入白名單失敗：{out}")
        return ok

    def unregister_process(self) -> bool:
        """將目前 Python 執行檔從 HidHide 白名單移除。"""
        exe = sys.executable
        ok, out = self._run("--app-unreg", exe)
        if ok:
            self._registered = False
            print(f"[HidHideManager] 已從白名單移除：{exe}")
        else:
            print(f"[HidHideManager] 移除白名單失敗：{out}")
        return ok

    # ── Cloaking 控制 ─────────────────────────────────────────────────

    def enable_cloaking(self) -> bool:
        """啟用 Cloaking（非白名單程式無法看到被隱藏的裝置）。"""
        ok, out = self._run("--cloak-on")
        if ok:
            self._cloaking_active = True
            print("[HidHideManager] Cloaking 已啟用。")
        else:
            print(f"[HidHideManager] 啟用 Cloaking 失敗：{out}")
        return ok

    def disable_cloaking(self) -> bool:
        """停用 Cloaking（所有程式均可看到所有裝置）。"""
        ok, out = self._run("--cloak-off")
        if ok:
            self._cloaking_active = False
            print("[HidHideManager] Cloaking 已停用。")
        else:
            print(f"[HidHideManager] 停用 Cloaking 失敗：{out}")
        return ok

    def get_cloak_state(self) -> bool | None:
        """
        向 CLI 查詢 Cloaking 的實際狀態（非快取值）。

        Returns:
            True = 啟用中, False = 已停用, None = 查詢失敗。
        """
        ok, output = self._run("--cloak-state")
        if not ok:
            return None
        lower = output.strip().lower()
        if any(kw in lower for kw in ("true", "on", "active", "1")):
            return True
        if any(kw in lower for kw in ("false", "off", "inactive", "0")):
            return False
        return None

    # ── 裝置隱藏管理 ─────────────────────────────────────────────────

    def get_gaming_devices(self) -> list[dict]:
        """
        枚舉系統上的遊戲控制器 HID 裝置。

        使用 Windows Registry 直接枚舉（取代原本掛死的 --dev-gaming）：
          - 不需要管理員權限
          - 不會掛死
          - 自動標記 ViGEm 虛擬手把（is_virtual=True）與廠商名稱

        Returns:
            裝置列表，每項為：
              {
                "name":        str   - 裝置友善名稱
                "instance_id": str   - HidHide 相容的 Device Instance ID
                "is_virtual":  bool  - True = ViGEm 虛擬手把
                "vendor":      str   - 廠商（Nintendo / Microsoft / Sony …）
              }
            若平台非 Windows 或枚舉失敗，返回空列表。
        """
        return _enumerate_hid_devices()

    def hide_device(self, instance_id: str) -> bool:
        """將指定 Instance ID 的裝置加入 HidHide 隱藏清單。"""
        ok, out = self._run("--dev-hide", instance_id)
        if ok:
            print(f"[HidHideManager] 裝置已加入隱藏清單：{instance_id}")
        else:
            print(f"[HidHideManager] 隱藏裝置失敗：{out}")
        return ok

    def unhide_device(self, instance_id: str) -> bool:
        """將指定裝置從 HidHide 隱藏清單移除。"""
        ok, out = self._run("--dev-unhide", instance_id)
        if ok:
            print(f"[HidHideManager] 裝置已取消隱藏：{instance_id}")
        else:
            print(f"[HidHideManager] 取消隱藏失敗：{out}")
        return ok

    def get_blacklisted_devices(self) -> list[str]:
        """
        查詢目前 HidHide 已隱藏（黑名單）的裝置 Instance ID 列表。

        Returns:
            Instance ID 列表；HidHide 不可用或查詢失敗時返回空列表。
        """
        if not self.available:
            return []
        ok, output = self._run("--dev-list")
        if not ok or not output.strip():
            return []
        return [line.strip() for line in output.splitlines() if line.strip()]

    # ── 私有工具 ──────────────────────────────────────────────────────

    def _run(self, *args: str) -> tuple[bool, str]:
        """
        執行 HidHide CLI 並返回 (success, combined_output)。
        任何執行期錯誤都被捕捉並轉為 (False, error_message)。

        注意：CLI 操作（隱藏/白名單/Cloaking）均需以管理員身份執行。
        裝置枚舉請使用 get_gaming_devices()（Registry 方式，無需管理員）。
        """
        if not self._cli:
            return False, "HidHide CLI not found"
        try:
            result = subprocess.run(
                [self._cli, *args],
                capture_output=True,
                text=True,
                timeout=15,
            )
            combined = (result.stdout + result.stderr).strip()
            return result.returncode == 0, combined
        except subprocess.TimeoutExpired:
            return False, "CLI 執行逾時（>15 秒）"
        except PermissionError:
            return False, "權限不足，請以系統管理員身份執行"
        except Exception as e:
            return False, str(e)
