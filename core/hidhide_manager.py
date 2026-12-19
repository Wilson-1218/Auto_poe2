"""
core/hidhide_manager.py
整合官方開源核心驅動 Nefarius HidHide（與 ViGEmBus 同作者），實現「僅對 POE2 隱藏實體手把」：
  - 採用 HidHide 反向黑名單模式（--inv-on）：
      將 PathOfExile*.exe 加入封鎖清單、隱藏實體手把後開啟 cloak，
      POE2 只會看到 Auto_POE2 建立的兩支虛擬 Xbox 360 手把（P1/P2），完全不會收到實體手把重複輸入；
      而 Auto_POE2 本身與電腦上所有其他遊戲仍正常讀取實體手把！
  - 亦支援標準白名單模式（--inv-off：只放行 Auto_POE2，對其他所有程式隱藏）。
  - 內建一鍵下載／安裝官方 HidHide v1.5.230（UAC 提權執行，免手動找載點）與自動偵測 POE2 主程式路徑。
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core.paths import app_base_dir

logger = logging.getLogger(__name__)

HIDHIDE_VERSION = "1.5.230"
HIDHIDE_FILENAME = f"HidHide_{HIDHIDE_VERSION}_x64.exe"
HIDHIDE_DOWNLOAD_URL = (
    f"https://github.com/nefarius/HidHide/releases/download/"
    f"v{HIDHIDE_VERSION}.0/{HIDHIDE_FILENAME}"
)
HIDHIDE_RELEASES_PAGE = "https://github.com/nefarius/HidHide/releases/latest"

_POE2_EXE_NAMES = (
    "PathOfExileSteam.exe",
    "PathOfExile.exe",
    "PathOfExile_x64Steam.exe",
    "PathOfExile_x64.exe",
    "PathOfExile_KG.exe",
    "Client.exe",
)

_VID_PID_RE = re.compile(r"(VID_[0-9A-F]{4}&PID_[0-9A-F]{4})", re.IGNORECASE)

_MSI_EXIT_OK = 0
_MSI_EXIT_REBOOT_REQUIRED = 3010
_MSI_EXIT_REBOOT_INITIATED = 1641
_WIN_ERR_CANCELLED = 1223


@dataclass(frozen=True)
class HidDeviceInfo:
    """可由 HidHide 隱藏的單一實體手把裝置（自動彙整同 VID/PID 的 XInput XnaComposite + HID 介面）。"""

    friendly_name: str
    description: str
    instance_path: str
    present: bool = True
    is_hidden: bool = False
    is_likely_virtual: bool = False
    related_instance_paths: tuple[str, ...] = ()

    @property
    def all_instance_paths(self) -> list[str]:
        """回傳此手把所有需要一併隱藏的實例路徑（含 XnaComposite XInput 與 HID 介面）。"""
        out: list[str] = []
        seen: set[str] = set()
        for p in (self.instance_path, *self.related_instance_paths):
            c = (p or "").strip()
            if c and c.upper() not in seen:
                seen.add(c.upper())
                out.append(c)
        return out


@dataclass(frozen=True)
class HidHideStatus:
    """本機 HidHide 驅動與目前隱藏狀態摘要。"""

    installed: bool
    service_running: bool
    cli_path: Optional[Path]
    cloak_on: bool = False
    inverse_mode: bool = False
    hidden_devices: list[str] = field(default_factory=list)
    registered_apps: list[str] = field(default_factory=list)
    gaming_devices: list[HidDeviceInfo] = field(default_factory=list)
    error: str = ""


@dataclass(frozen=True)
class HidHideActionResult:
    ok: bool
    message: str
    needs_reboot: bool = False
    cancelled: bool = False


def find_hidhide_cli() -> Optional[Path]:
    """尋找本機已安裝的 HidHideCLI.exe。"""
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    candidates = [
        Path(prog_files) / "Nefarius Software Solutions" / "HidHide" / "x64" / "HidHideCLI.exe",
        Path(prog_files) / "Nefarius Software Solutions" / "HidHide" / "HidHideCLI.exe",
        Path(r"C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def check_hidhide_service() -> tuple[bool, str]:
    """檢查 Windows 系統服務 HidHide 是否已安裝且運行中（純 ctypes，免子程序）。"""
    if sys.platform != "win32":
        return False, "非 Windows 環境"
    try:
        import ctypes
        from ctypes import wintypes

        advapi32 = ctypes.windll.advapi32
        SC_MANAGER_CONNECT = 0x0001
        SERVICE_QUERY_STATUS = 0x0004
        SERVICE_RUNNING = 0x00000004

        class _SERVICE_STATUS(ctypes.Structure):
            _fields_ = [
                ("dwServiceType", wintypes.DWORD),
                ("dwCurrentState", wintypes.DWORD),
                ("dwControlsAccepted", wintypes.DWORD),
                ("dwWin32ExitCode", wintypes.DWORD),
                ("dwServiceSpecificExitCode", wintypes.DWORD),
                ("dwCheckPoint", wintypes.DWORD),
                ("dwWaitHint", wintypes.DWORD),
            ]

        advapi32.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
        advapi32.OpenSCManagerW.restype = wintypes.HANDLE
        advapi32.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
        advapi32.OpenServiceW.restype = wintypes.HANDLE
        advapi32.QueryServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(_SERVICE_STATUS)]
        advapi32.QueryServiceStatus.restype = wintypes.BOOL
        advapi32.CloseServiceHandle.argtypes = [wintypes.HANDLE]
        advapi32.CloseServiceHandle.restype = wintypes.BOOL

        scm = advapi32.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
        if not scm:
            return False, "無法查詢系統服務"
        try:
            svc = advapi32.OpenServiceW(scm, "HidHide", SERVICE_QUERY_STATUS)
            if not svc:
                return False, "尚未安裝 HidHide 驅動"
            try:
                st = _SERVICE_STATUS()
                if advapi32.QueryServiceStatus(svc, ctypes.byref(st)):
                    if st.dwCurrentState == SERVICE_RUNNING:
                        return True, "HidHide 驅動服務運行中"
                    return False, f"HidHide 服務未啟動（狀態碼 {st.dwCurrentState}）"
                return False, "無法取得 HidHide 服務狀態"
            finally:
                advapi32.CloseServiceHandle(svc)
        finally:
            advapi32.CloseServiceHandle(scm)
    except Exception as exc:
        return False, f"查詢失敗：{exc}"


def _run_cli(cli_path: Path, args: list[str], *, timeout: float = 5.0) -> tuple[int, str, str]:
    """呼叫 HidHideCLI.exe（隱藏黑窗且關閉 stdin，避免卡住）。"""
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        [str(cli_path), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=creation_flags,
    )
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def _is_likely_vigem_virtual(friendly_name: str, description: str, instance_path: str) -> bool:
    """判斷該 HID 實例是否極可能為 ViGEmBus 建立的虛擬 Xbox 360 手把（避免誤藏 P1/P2）。"""
    up_path = (instance_path or "").upper()
    up_name = f"{friendly_name} {description}".upper()
    if "VIGEM" in up_path or "VIGEM" in up_name:
        return True
    # ViGEm 預設模擬微軟有線 Xbox 360 控制器（VID_045E&PID_028E）
    if "VID_045E" in up_path and "PID_028E" in up_path:
        return True
    return False


def _extract_vid_pid(instance_path: str) -> str:
    m = _VID_PID_RE.search(instance_path or "")
    return m.group(1).upper() if m else ""


def _enumerate_present_game_hid_devices(
    *, hidden_set: set[str] | None = None
) -> list[HidDeviceInfo]:
    """
    透過 Windows SetupAPI（DIGCF_PRESENT，純系統登錄列舉、零 USB I/O、耗時 < 15ms）
    同時掃描三大遊戲手把裝置類別：
      1. XnaComposite ({d61ca365-...}) — XInput 介面（POE2 實際讀取的 Xbox 360 / GameSir 介面！）
      2. XboxComposite ({05f5cfe2-...}) — Xbox One / Series 手把介面
      3. HIDClass ({745a17a0-...}) — DirectInput / HID / XUSB(IG_) 介面
    並依 VID_xxxx&PID_xxxx 自動合併同支手把的所有子介面，確保一鍵同時隱藏 XInput ＋ HID。
    """
    if sys.platform != "win32":
        return []
    hidden_upper = {h.strip().upper() for h in (hidden_set or set()) if h.strip()}
    raw_entries: list[tuple[str, str, str, str, bool]] = []  # (kind, display_name, desc, inst, is_xinput)
    seen_inst: set[str] = set()

    try:
        import ctypes
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class _SP_DEVINFO_DATA(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("ClassGuid", _GUID),
                ("DevInst", wintypes.DWORD),
                ("Reserved", ctypes.c_void_p),
            ]

        # 1. XnaComposite (XInput Xbox 360 / 第三方 XInput 手把)
        xna_guid = _GUID(
            0xD61CA365,
            0x5AF4,
            0x4486,
            (ctypes.c_ubyte * 8)(0x99, 0x8B, 0x9D, 0xB4, 0x73, 0x4C, 0x6C, 0xA3),
        )
        # 2. XboxComposite (Xbox One / Series 手把)
        xbox_guid = _GUID(
            0x05F5CFE2,
            0x4733,
            0x4950,
            (ctypes.c_ubyte * 8)(0xA6, 0xBB, 0x07, 0xAA, 0xD0, 0x1A, 0x3A, 0x84),
        )
        # 3. HIDClass (DirectInput / HID / XUSB IG_00)
        hid_guid = _GUID(
            0x745A17A0,
            0x74D3,
            0x11D0,
            (ctypes.c_ubyte * 8)(0xB6, 0xFE, 0x00, 0xA0, 0xC9, 0x0F, 0x57, 0xDA),
        )
        DIGCF_PRESENT = 0x00000002
        SPDRP_DEVICEDESC = 0x00000000
        SPDRP_HARDWAREID = 0x00000001
        SPDRP_FRIENDLYNAME = 0x0000000C
        SPDRP_MFG = 0x0000000B

        setupapi = ctypes.windll.setupapi
        setupapi.SetupDiGetClassDevsW.argtypes = [
            ctypes.POINTER(_GUID),
            wintypes.LPCWSTR,
            wintypes.HWND,
            wintypes.DWORD,
        ]
        setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
        setupapi.SetupDiEnumDeviceInfo.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_SP_DEVINFO_DATA),
        ]
        setupapi.SetupDiEnumDeviceInfo.restype = wintypes.BOOL
        setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_SP_DEVINFO_DATA),
            wintypes.LPWSTR,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        setupapi.SetupDiGetDeviceInstanceIdW.restype = wintypes.BOOL
        setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_SP_DEVINFO_DATA),
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        setupapi.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL
        setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
        setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

        def _read_prop(hdev, dev_data, prop_id: int) -> str:
            buf = ctypes.create_unicode_buffer(512)
            req = wintypes.DWORD(0)
            ok = setupapi.SetupDiGetDeviceRegistryPropertyW(
                hdev,
                ctypes.byref(dev_data),
                prop_id,
                None,
                buf,
                ctypes.sizeof(buf),
                ctypes.byref(req),
            )
            if not ok:
                return ""
            raw = ctypes.wstring_at(buf, min(512, max(0, req.value // 2)))
            return " ".join(part for part in raw.split("\x00") if part).strip()

        def _scan_class(cls_guid: _GUID, *, is_xinput_class: bool) -> None:
            hdev = setupapi.SetupDiGetClassDevsW(
                ctypes.byref(cls_guid), None, None, DIGCF_PRESENT
            )
            if not hdev or hdev == ctypes.c_void_p(-1).value:
                return
            try:
                idx = 0
                dev_data = _SP_DEVINFO_DATA()
                dev_data.cbSize = ctypes.sizeof(_SP_DEVINFO_DATA)
                while setupapi.SetupDiEnumDeviceInfo(hdev, idx, ctypes.byref(dev_data)):
                    idx += 1
                    id_buf = ctypes.create_unicode_buffer(512)
                    if not setupapi.SetupDiGetDeviceInstanceIdW(
                        hdev, ctypes.byref(dev_data), id_buf, 512, None
                    ):
                        continue
                    inst = id_buf.value.strip()
                    if not inst:
                        continue
                    up_inst = inst.upper()
                    if up_inst in seen_inst:
                        continue

                    hw_id = _read_prop(hdev, dev_data, SPDRP_HARDWAREID)
                    desc = _read_prop(hdev, dev_data, SPDRP_DEVICEDESC)
                    friendly = _read_prop(hdev, dev_data, SPDRP_FRIENDLYNAME)
                    mfg = _read_prop(hdev, dev_data, SPDRP_MFG)

                    if not is_xinput_class:
                        up_hw = hw_id.upper()
                        up_desc = f"{friendly} {desc}".upper()
                        is_game_hid = (
                            "HID_DEVICE_SYSTEM_GAME" in up_hw
                            or "GAME CONTROLLER" in up_desc
                            or "遊戲控制器" in up_desc
                            or "GAMEPAD" in up_desc
                            or "JOYSTICK" in up_desc
                            or "&IG_" in up_inst
                        )
                        if not is_game_hid and up_inst not in hidden_upper:
                            continue

                    seen_inst.add(up_inst)
                    display_name = friendly or desc or "遊戲手把"
                    if mfg and mfg.lower() not in (
                        "(standard system devices)",
                        "(標準系統裝置)",
                        "microsoft",
                    ):
                        if mfg.lower() not in display_name.lower():
                            display_name = f"{display_name} ({mfg})"
                    vp = _extract_vid_pid(inst)
                    raw_entries.append((vp, display_name, desc, inst, is_xinput_class))
            finally:
                setupapi.SetupDiDestroyDeviceInfoList(hdev)

        _scan_class(xna_guid, is_xinput_class=True)
        _scan_class(xbox_guid, is_xinput_class=True)
        _scan_class(hid_guid, is_xinput_class=False)
    except Exception as exc:
        logger.debug("SetupAPI 列舉手把失敗：%s", exc)

    # 依 VID/PID 合併同一支實體手把的 XInput (XnaComposite) + HID 介面，讓使用者只需勾 1 格就全部隱藏！
    grouped: dict[str, list[tuple[str, str, str, bool]]] = {}
    ungrouped: list[tuple[str, str, str, bool]] = []
    for vp, dname, desc, inst, is_xi in raw_entries:
        # 虛擬 ViGEm 手把各自獨立顯示避免與真 Xbox 360 混併
        if vp and not _is_likely_vigem_virtual(dname, desc, inst):
            grouped.setdefault(vp, []).append((dname, desc, inst, is_xi))
        else:
            ungrouped.append((dname, desc, inst, is_xi))

    out: list[HidDeviceInfo] = []
    covered_hidden: set[str] = set()

    for vp, members in grouped.items():
        # 優先讓 XInput (XnaComposite) 作為主項目，其餘 HID / XUSB 介面收進 related_instance_paths
        members.sort(key=lambda m: (0 if m[3] else 1, m[2]))
        primary_name = next((m[0] for m in members if m[3]), members[0][0])
        inst_list = [m[2] for m in members]
        has_xi = any(m[3] for m in members)
        has_hid = any(not m[3] for m in members)
        proto_tag = "XInput+HID" if (has_xi and has_hid) else ("XInput" if has_xi else "HID")
        all_hidden = all(p.upper() in hidden_upper for p in inst_list)
        any_hidden = any(p.upper() in hidden_upper for p in inst_list)
        for p in inst_list:
            if p.upper() in hidden_upper:
                covered_hidden.add(p.upper())

        out.append(
            HidDeviceInfo(
                friendly_name=f"{primary_name} [{vp} · {proto_tag} 共 {len(inst_list)} 介面]",
                description=members[0][1],
                instance_path=inst_list[0],
                present=True,
                is_hidden=all_hidden or (any_hidden and len(inst_list) == 1),
                is_likely_virtual=False,
                related_instance_paths=tuple(inst_list[1:]),
            )
        )

    for dname, desc, inst, _is_xi in ungrouped:
        if inst.upper() in hidden_upper:
            covered_hidden.add(inst.upper())
        out.append(
            HidDeviceInfo(
                friendly_name=dname,
                description=desc,
                instance_path=inst,
                present=True,
                is_hidden=inst.upper() in hidden_upper,
                is_likely_virtual=_is_likely_vigem_virtual(dname, desc, inst),
            )
        )

    # 補充顯示目前已在 HidHide 隱藏名單內（但暫時拔除／休眠）的裝置，確保隨時可取消隱藏
    for h_inst in sorted(hidden_set or set()):
        if h_inst.strip().upper() not in covered_hidden:
            out.append(
                HidDeviceInfo(
                    friendly_name="已隱藏的實體手把裝置（目前未連接／休眠中）",
                    description="HidHide 目前封鎖中",
                    instance_path=h_inst.strip(),
                    present=False,
                    is_hidden=True,
                    is_likely_virtual=_is_likely_vigem_virtual("", "", h_inst),
                )
            )
    return out


def parse_hidhide_devices_json(
    raw_json: str, *, hidden_set: set[str] | None = None
) -> list[HidDeviceInfo]:
    """解析 HidHideCLI --dev-gaming 輸出的 JSON（相容分組陣列與扁平清單格式）。"""
    if not raw_json:
        return []
    hidden_upper = {h.strip().upper() for h in (hidden_set or set()) if h.strip()}
    try:
        data = json.loads(raw_json)
    except Exception:
        return []

    out: list[HidDeviceInfo] = []
    seen: set[str] = set()

    def _add(fname: str, desc: str, inst: str, present: bool) -> None:
        inst_clean = (inst or "").strip()
        if not inst_clean:
            return
        key = inst_clean.upper()
        if key in seen:
            return
        seen.add(key)
        out.append(
            HidDeviceInfo(
                friendly_name=(fname or desc or "遊戲手把").strip(),
                description=(desc or "").strip(),
                instance_path=inst_clean,
                present=bool(present),
                is_hidden=key in hidden_upper,
                is_likely_virtual=_is_likely_vigem_virtual(fname, desc, inst_clean),
            )
        )

    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("devices"), list):
                grp_name = str(item.get("friendlyName") or item.get("name") or "")
                for dev in item["devices"]:
                    if not isinstance(dev, dict):
                        continue
                    _add(
                        grp_name or str(dev.get("friendlyName") or ""),
                        str(dev.get("description") or dev.get("product") or ""),
                        str(
                            dev.get("deviceInstancePath")
                            or dev.get("baseContainerDeviceInstancePath")
                            or ""
                        ),
                        bool(dev.get("present", True)),
                    )
            else:
                _add(
                    str(item.get("friendlyName") or item.get("name") or ""),
                    str(item.get("description") or ""),
                    str(item.get("deviceInstancePath") or ""),
                    bool(item.get("present", True)),
                )
    return out


def parse_cli_flag_lines(raw_text: str, flag_prefix: str) -> list[str]:
    """解析 HidHideCLI --dev-list / --app-list 輸出的每行參數值。"""
    vals: list[str] = []
    for line in (raw_text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith(flag_prefix):
            s = s[len(flag_prefix) :].strip()
        s = s.strip('"').strip("'")
        if s:
            vals.append(s)
    return vals


def get_hidhide_status() -> HidHideStatus:
    """查詢本機 HidHide 安裝、服務與即時隱藏狀態。"""
    cli = find_hidhide_cli()
    svc_ok, svc_msg = check_hidhide_service()
    if cli is None:
        return HidHideStatus(
            installed=False,
            service_running=svc_ok,
            cli_path=None,
            error="" if not svc_ok else svc_msg,
        )

    try:
        rc1, cloak_out, err1 = _run_cli(cli, ["--cloak-state"])
        _, inv_out, _ = _run_cli(cli, ["--inv-state"])
        _, dev_list_out, _ = _run_cli(cli, ["--dev-list"])
        _, app_list_out, _ = _run_cli(cli, ["--app-list"])

        cloak_on = "--cloak-on" in cloak_out.lower()
        inverse_mode = "--inv-on" in inv_out.lower()
        hidden_devs = parse_cli_flag_lines(dev_list_out, "--dev-hide")
        reg_apps = parse_cli_flag_lines(app_list_out, "--app-reg")
        # 改用 10ms 零阻塞 SetupAPI 列舉遊戲手把，徹底避開 HidHideCLI --dev-gaming 卡死問題
        gaming_devs = _enumerate_present_game_hid_devices(hidden_set=set(hidden_devs))
        cli_err = ""
        if rc1 != 0:
            cli_err = err1 or f"HidHideCLI 回傳錯誤碼 {rc1}（請確認以管理員身分執行且未開啟 HidHide 設定視窗）"
        return HidHideStatus(
            installed=True,
            service_running=svc_ok,
            cli_path=cli,
            cloak_on=cloak_on,
            inverse_mode=inverse_mode,
            hidden_devices=hidden_devs,
            registered_apps=reg_apps,
            gaming_devices=gaming_devs,
            error=cli_err if cli_err else ("" if svc_ok else svc_msg),
        )
    except Exception as exc:
        return HidHideStatus(
            installed=True,
            service_running=svc_ok,
            cli_path=cli,
            gaming_devices=_enumerate_present_game_hid_devices(),
            error=f"讀取 HidHideCLI 狀態失敗：{exc}",
        )


def detect_poe2_exe_paths() -> list[str]:
    """自動偵測本機 POE2 主程式路徑（優先掃描執行中程序，其次掃描常見 Steam / 官方資料夾）。"""
    found: list[str] = []
    seen: set[str] = set()

    def _add(p: str) -> None:
        clean = str(Path(p).resolve()) if p else ""
        if clean and Path(clean).is_file() and clean.lower() not in seen:
            seen.add(clean.lower())
            found.append(clean)

    # 1. 掃描正在執行的 POE2 遊戲行程（最準確，無論裝在任何磁碟都抓得到）
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            TH32CS_SNAPPROCESS = 0x00000002
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

            class _PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260),
                ]

            kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            kernel32.Process32FirstW.restype = wintypes.BOOL
            kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            kernel32.Process32NextW.restype = wintypes.BOOL
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE,
                wintypes.DWORD,
                wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            ]
            kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
            if snap and snap != wintypes.HANDLE(-1).value:
                try:
                    entry = _PROCESSENTRY32W()
                    entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
                    ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
                    while ok:
                        exe_name = str(entry.szExeFile)
                        if exe_name.lower().startswith("pathofexile") and exe_name.lower().endswith(".exe"):
                            hproc = kernel32.OpenProcess(
                                PROCESS_QUERY_LIMITED_INFORMATION, False, entry.th32ProcessID
                            )
                            if hproc:
                                try:
                                    buf = ctypes.create_unicode_buffer(1024)
                                    sz = wintypes.DWORD(1024)
                                    if kernel32.QueryFullProcessImageNameW(
                                        hproc, 0, buf, ctypes.byref(sz)
                                    ):
                                        _add(buf.value)
                                finally:
                                    kernel32.CloseHandle(hproc)
                        ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
                finally:
                    kernel32.CloseHandle(snap)
        except Exception:
            pass

    # 2. 掃描各磁碟常見 Steam / GGG 安裝路徑
    common_subpaths = [
        r"Program Files (x86)\Steam\steamapps\common\Path of Exile 2",
        r"SteamLibrary\steamapps\common\Path of Exile 2",
        r"Games\SteamLibrary\steamapps\common\Path of Exile 2",
        r"Program Files (x86)\Grinding Gear Games\Path of Exile 2",
        r"Grinding Gear Games\Path of Exile 2",
    ]
    for drive in ("C", "D", "E", "F", "G"):
        for sub in common_subpaths:
            base = Path(f"{drive}:\\{sub}")
            if not base.is_dir():
                continue
            for exe in _POE2_EXE_NAMES:
                cand = base / exe
                if cand.is_file():
                    _add(str(cand))

    return found


def apply_hide_for_poe2(
    *,
    device_instances: list[str],
    poe2_exe_paths: list[str],
    inverse_only_poe2: bool = True,
) -> HidHideActionResult:
    """
    透過 HidHideCLI 套用隱藏規則：
      - inverse_only_poe2=True（推薦）：開啟 --inv-on，僅對 poe2_exe_paths 隱藏指定實體手把，
        Auto_POE2 與其他遊戲依然完全正常讀取實體手把！
      - inverse_only_poe2=False（標準白名單）：關閉 --inv-off，只放行目前 Auto_POE2 執行檔，
        對所有其他程式隱藏實體手把。
    """
    cli = find_hidhide_cli()
    if cli is None:
        return HidHideActionResult(False, "找不到 HidHideCLI.exe，請先安裝 HidHide 驅動。")
    if not device_instances:
        return HidHideActionResult(False, "請至少勾選一支要隱藏的實體手把。")

    try:
        # 先清掉舊的 app 清單與舊隱藏裝置，避免殘留規則互相干擾
        st = get_hidhide_status()
        for old_app in st.registered_apps:
            _run_cli(cli, ["--app-unreg", old_app])
        for old_dev in st.hidden_devices:
            _run_cli(cli, ["--dev-unhide", old_dev])

        if inverse_only_poe2:
            raw_exes = [p.strip() for p in poe2_exe_paths if p and p.strip()]
            if not raw_exes:
                return HidHideActionResult(
                    False,
                    "請先指定或自動偵測 Path of Exile 2 主程式（PathOfExileSteam.exe / PathOfExile.exe）。",
                )
            # 同資料夾內所有 POE2 執行檔（如 PathOfExile.exe + PathOfExile_x64.exe + Client.exe）一併註冊，避免啟動器與 64 位元本體漏網！
            expanded_exes: list[str] = []
            seen_exe: set[str] = set()
            for exe_p in raw_exes:
                p_obj = Path(exe_p)
                candidates = [p_obj]
                if p_obj.parent.is_dir():
                    for sib_name in _POE2_EXE_NAMES:
                        sib = p_obj.parent / sib_name
                        if sib.is_file():
                            candidates.append(sib)
                for cand in candidates:
                    cs = str(cand)
                    if cs.lower() not in seen_exe:
                        seen_exe.add(cs.lower())
                        expanded_exes.append(cs)
            for exe_p in expanded_exes:
                _run_cli(cli, ["--app-reg", exe_p])
            _run_cli(cli, ["--inv-on"])
        else:
            # 標準白名單：放行本程式（python.exe / pythonw.exe / Auto_POE2.exe）
            allow_exes = {str(Path(sys.executable).resolve())}
            exe_dir = Path(sys.executable).resolve().parent
            for sibling in ("python.exe", "pythonw.exe", "Auto_POE2.exe"):
                sp = exe_dir / sibling
                if sp.is_file():
                    allow_exes.add(str(sp))
            for exe_p in sorted(allow_exes):
                _run_cli(cli, ["--app-reg", exe_p])
            _run_cli(cli, ["--inv-off"])

        for dev_inst in device_instances:
            _run_cli(cli, ["--dev-hide", dev_inst])

        rc, _, err = _run_cli(cli, ["--cloak-on"])
        if rc != 0:
            return HidHideActionResult(False, f"啟用 HidHide 隱藏失敗：{err or f'exit={rc}'}")

        mode_desc = "僅對 POE2 隱藏（反向黑名單）" if inverse_only_poe2 else "對全部隱藏（僅放行 Auto_POE2）"
        return HidHideActionResult(
            True,
            f"已套用「{mode_desc}」，共隱藏 {len(device_instances)} 個實體手把裝置。\n"
            "若 POE2 正在執行，請重插手把或重啟 POE2 讓新規則立即生效！",
        )
    except Exception as exc:
        return HidHideActionResult(False, f"呼叫 HidHideCLI 失敗：{exc}")


def disable_hidhide_cloak() -> HidHideActionResult:
    """一鍵關閉 HidHide 隱藏（立即恢復所有程式可見實體手把）。"""
    cli = find_hidhide_cli()
    if cli is None:
        return HidHideActionResult(False, "找不到 HidHideCLI.exe。")
    try:
        rc, _, err = _run_cli(cli, ["--cloak-off"])
        if rc != 0:
            return HidHideActionResult(False, f"關閉隱藏失敗：{err or f'exit={rc}'}")
        return HidHideActionResult(True, "已取消實體手把隱藏，所有程式皆已恢復正常可見。")
    except Exception as exc:
        return HidHideActionResult(False, f"呼叫 HidHideCLI 失敗：{exc}")


def download_and_install_hidhide(
    on_progress: Optional[Callable[[str], None]] = None,
) -> HidHideActionResult:
    """下載官方簽章 HidHide v1.5.230 安裝程式並以 UAC 提權執行。"""
    if sys.platform != "win32":
        return HidHideActionResult(False, "HidHide 僅支援 Windows 作業系統。")

    def _emit(msg: str) -> None:
        if on_progress is not None:
            on_progress(msg)

    target_dir = app_base_dir() / "drivers"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        installer_path = target_dir / HIDHIDE_FILENAME
    except OSError:
        tmp_dir = Path(tempfile.gettempdir()) / "Auto_POE2"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        installer_path = tmp_dir / HIDHIDE_FILENAME

    if not installer_path.is_file() or installer_path.stat().st_size < 1_000_000:
        _emit(f"正在從 GitHub 官方下載 {HIDHIDE_FILENAME}…")
        part = installer_path.with_suffix(".part")
        try:
            req = urllib.request.Request(
                HIDHIDE_DOWNLOAD_URL,
                headers={"User-Agent": "Auto_POE2/2.2"},
            )
            with urllib.request.urlopen(req, timeout=45) as resp, open(part, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
            os.replace(part, installer_path)
        except Exception as exc:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            return HidHideActionResult(
                False,
                f"下載 HidHide 安裝檔失敗：{exc}\n可改由瀏覽器前往 {HIDHIDE_RELEASES_PAGE} 手動下載。",
            )

    _emit("正在以系統管理員身分啟動 HidHide 安裝程式（請於 UAC 視窗點選「是」）…")
    try:
        import ctypes
        from ctypes import wintypes

        class _SHELLEXECUTEINFOW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("fMask", wintypes.ULONG),
                ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR),
                ("lpFile", wintypes.LPCWSTR),
                ("lpParameters", wintypes.LPCWSTR),
                ("lpDirectory", wintypes.LPCWSTR),
                ("nShow", ctypes.c_int),
                ("hInstApp", wintypes.HINSTANCE),
                ("lpIDList", ctypes.c_void_p),
                ("lpClass", wintypes.LPCWSTR),
                ("hkeyClass", wintypes.HKEY),
                ("dwHotKey", wintypes.DWORD),
                ("hIcon", wintypes.HANDLE),
                ("hProcess", wintypes.HANDLE),
            ]

        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        sei = _SHELLEXECUTEINFOW()
        sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
        sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
        sei.lpVerb = "runas"
        sei.lpFile = str(installer_path)
        sei.lpParameters = "/passive /norestart"
        sei.lpDirectory = str(installer_path.parent)
        sei.nShow = 1

        if not shell32.ShellExecuteExW(ctypes.byref(sei)):
            err_code = ctypes.GetLastError()
            if err_code == _WIN_ERR_CANCELLED:
                return HidHideActionResult(False, "使用者已取消 UAC 安裝授權。", cancelled=True)
            return HidHideActionResult(False, f"無法啟動 HidHide 安裝程式（Win32 錯誤碼 {err_code}）。")

        exit_code = wintypes.DWORD(0)
        if sei.hProcess:
            try:
                kernel32.WaitForSingleObject(sei.hProcess, 180_000)
                kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(exit_code))
            finally:
                kernel32.CloseHandle(sei.hProcess)

        code = int(exit_code.value)
        if code in (_MSI_EXIT_REBOOT_REQUIRED, _MSI_EXIT_REBOOT_INITIATED):
            return HidHideActionResult(
                True,
                "HidHide 驅動已安裝完成！因為是 Windows 核心過濾驅動，請「重新開機一次」後即可啟用對 POE2 隱藏實體手把。",
                needs_reboot=True,
            )
        if code == _MSI_EXIT_OK:
            return HidHideActionResult(
                True,
                "HidHide 驅動已安裝完成！建議重新開機一次以確保過濾驅動完整載入，隨後即可一鍵對 POE2 隱藏實體手把。",
                needs_reboot=False,
            )
        return HidHideActionResult(False, f"HidHide 安裝程式回傳代碼 {code}，請確認系統權限後再試。")
    except Exception as exc:
        return HidHideActionResult(False, f"執行 HidHide 安裝程式失敗：{exc}")
