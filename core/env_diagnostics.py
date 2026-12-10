"""
core/env_diagnostics.py
跨電腦系統環境一鍵體檢工具（純 ctypes + 現有模組，免外部子程序）。

檢查項目：
  1. 系統管理員權限（確保全域鍵盤熱鍵不被 UAC 攔截）
  2. ViGEmBus 虛擬手把驅動服務與 vgamepad 套件狀態
  3. 顯示器解析度、多螢幕配置與 POE2 遊戲視窗自動偵測
  4. 實體手把連線狀態（SDL HID / XInput）
  5. 視覺模板完整度與中文／特殊字元路徑讀圖驗證
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass

import cv2

from core.display_utils import find_game_window_rect, list_monitors
from core.physical_gamepad_factory import probe_physical_devices
from core.platform import is_admin
from vision.follow_types import cv_imread, template_dir


@dataclass(frozen=True)
class DiagnosticItem:
    """單一系統環境檢查項目結果。"""

    key: str
    title: str
    status: str   # "ok" | "warn" | "error"
    detail: str
    hint: str = ""


def check_vigembus_service() -> tuple[str, str, str]:
    """
    查詢 Windows 系統服務中的 ViGEmBus 驅動狀態（使用 advapi32，免呼叫外部指令）。

    Returns:
        (status, detail, hint)
    """
    has_vgamepad = importlib.util.find_spec("vgamepad") is not None
    if not has_vgamepad:
        return (
            "error",
            "找不到 vgamepad 套件",
            "請執行 pip install -r requirements.txt 安裝相依套件。",
        )

    if sys.platform != "win32":
        return ("warn", "非 Windows 環境（無法建立虛擬手把）", "請於 Windows 10/11 執行。")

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

        advapi32.OpenSCManagerW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
        ]
        advapi32.OpenSCManagerW.restype = wintypes.HANDLE
        advapi32.OpenServiceW.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCWSTR,
            wintypes.DWORD,
        ]
        advapi32.OpenServiceW.restype = wintypes.HANDLE
        advapi32.QueryServiceStatus.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_SERVICE_STATUS),
        ]
        advapi32.QueryServiceStatus.restype = wintypes.BOOL
        advapi32.CloseServiceHandle.argtypes = [wintypes.HANDLE]
        advapi32.CloseServiceHandle.restype = wintypes.BOOL

        scm = advapi32.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
        if not scm:
            return (
                "warn",
                "已安裝 vgamepad（無法查詢服務狀態）",
                "若啟動模擬失敗，請確認已安裝 ViGEmBus 驅動。",
            )
        try:
            svc = advapi32.OpenServiceW(scm, "ViGEmBus", SERVICE_QUERY_STATUS)
            if not svc:
                return (
                    "error",
                    "未偵測到 ViGEmBus 驅動程式",
                    "請點擊下方「下載 ViGEm Bus Driver」安裝後重新啟動電腦。",
                )
            try:
                st = _SERVICE_STATUS()
                if advapi32.QueryServiceStatus(svc, ctypes.byref(st)):
                    if st.dwCurrentState == SERVICE_RUNNING:
                        return ("ok", "ViGEmBus 驅動已安裝且運行中", "")
                    return (
                        "warn",
                        f"ViGEmBus 服務已安裝但未啟動（狀態碼 {st.dwCurrentState}）",
                        "請重新開機或於裝置管理員重新啟用 ViGEm Bus Driver。",
                    )
            finally:
                advapi32.CloseServiceHandle(svc)
        finally:
            advapi32.CloseServiceHandle(scm)
    except Exception:
        return (
            "warn",
            "已安裝 vgamepad（驅動狀態未確認）",
            "若啟動模擬報錯，請確認已安裝 ViGEmBus Driver。",
        )

    return ("ok", "ViGEmBus 驅動已就緒", "")


def run_environment_diagnostics(
    *,
    game_window_keyword: str = "Path of Exile",
    probe_hardware: bool = True,
) -> list[DiagnosticItem]:
    """執行完整跨電腦相容性體檢並回傳結構化項目清單。"""
    items: list[DiagnosticItem] = []

    # 1. 系統管理員權限
    if is_admin():
        items.append(
            DiagnosticItem(
                key="admin",
                title="管理員權限",
                status="ok",
                detail="已取得系統管理員權限，全域鍵盤熱鍵可穩定運作",
            )
        )
    else:
        items.append(
            DiagnosticItem(
                key="admin",
                title="管理員權限",
                status="warn",
                detail="目前為一般使用者權限",
                hint="若遊戲內 F6/F9/F12 熱鍵無反應，請右鍵以「系統管理員身分執行」。",
            )
        )

    # 2. ViGEmBus 驅動
    vg_status, vg_detail, vg_hint = check_vigembus_service()
    items.append(
        DiagnosticItem(
            key="vigem",
            title="ViGEmBus 驅動",
            status=vg_status,
            detail=vg_detail,
            hint=vg_hint,
        )
    )

    # 3. 顯示器與 POE2 遊戲視窗偵測
    mons = list_monitors()
    win_rect = find_game_window_rect(game_window_keyword)
    if mons:
        mon_summary = " / ".join(f"螢幕{m.index} {m.width}×{m.height}" for m in mons)
        if win_rect is not None:
            w, h = win_rect["width"], win_rect["height"]
            scale_note = "原生 1080p" if h == 1080 else f"自動縮放適配 ({w}×{h}→高1080)"
            items.append(
                DiagnosticItem(
                    key="display",
                    title="顯示器與遊戲視窗",
                    status="ok",
                    detail=f"已鎖定遊戲視窗 {w}×{h}（{scale_note}）· 偵測到 {mon_summary}",
                )
            )
        else:
            items.append(
                DiagnosticItem(
                    key="display",
                    title="顯示器與遊戲視窗",
                    status="ok",
                    detail=f"偵測到 {mon_summary}（支援 720p–4K / 21:9 自動適配）",
                    hint="目前尚未開啟 POE2 視窗；遊戲啟動後會自動鎖定其所在螢幕。",
                )
            )
    else:
        items.append(
            DiagnosticItem(
                key="display",
                title="顯示器與遊戲視窗",
                status="warn",
                detail="無法列舉實體顯示器，將使用預設 1920×1080 擷取區域",
            )
        )

    # 4. 實體手把連線狀態
    if probe_hardware:
        try:
            probe = probe_physical_devices()
            hid_phys = probe.get("hid_physical", [])
            x_slots = probe.get("xinput_slots", [])
            if hid_phys:
                name = str(hid_phys[0].get("name", "HID 手把"))
                items.append(
                    DiagnosticItem(
                        key="gamepad",
                        title="實體手把",
                        status="ok",
                        detail=f"已連線：{name}（SDL HID 直讀）",
                    )
                )
            elif x_slots:
                items.append(
                    DiagnosticItem(
                        key="gamepad",
                        title="實體手把",
                        status="ok",
                        detail=f"已連線：XInput Slot {x_slots[0]}",
                    )
                )
            else:
                items.append(
                    DiagnosticItem(
                        key="gamepad",
                        title="實體手把",
                        status="warn",
                        detail="未偵測到實體手把（仍可使用鍵盤映射與巨集）",
                        hint="插上手把後可點擊左側欄「重連」即可使用。",
                    )
                )
        except Exception as exc:
            items.append(
                DiagnosticItem(
                    key="gamepad",
                    title="實體手把",
                    status="warn",
                    detail=f"偵測實體手把時發生例外：{exc}",
                )
            )

    # 5. 視覺模板完整度與中文路徑安全讀圖驗證
    td = template_dir()
    required = ("screen_p1.png", "screen_p2.png", "minimap_p1.png", "minimap_p2.png")
    loaded = [name for name in required if cv_imread(td / name, cv2.IMREAD_COLOR) is not None]
    if len(loaded) == len(required):
        items.append(
            DiagnosticItem(
                key="vision",
                title="視覺模板與路徑",
                status="ok",
                detail="4/4 原版模板讀取正常（支援中文資料夾路徑）",
            )
        )
    else:
        missing = [n for n in required if n not in loaded]
        items.append(
            DiagnosticItem(
                key="vision",
                title="視覺模板與路徑",
                status="warn",
                detail=f"模板載入 {len(loaded)}/4（缺少：{', '.join(missing)}）",
                hint="請前往「🧭 自動跟隨 v2」點擊「🎯 一鍵校準」重新產生模板。",
            )
        )

    return items
