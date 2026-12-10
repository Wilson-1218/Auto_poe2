"""
core/vigem_installer.py
ViGEmBus 驅動內建一鍵安裝器（優先使用隨附離線檔，缺乏時自動下載官方簽章檔並驗算 SHA-256）。

設計重點：
  - 零額外依賴：僅使用標準庫 urllib.request + hashlib + Win32 ShellExecuteExW (runas)。
  - 離線優先：可攜版 Release 隨附 drivers/ViGEmBus_1.22.0_x64_x86_arm64.exe，免連網直接安裝。
  - 安全校驗：下載與啟用前強制比對官方最終版 v1.22.0 SHA-256，防止中間人或損毀檔。
  - 64 位元安全：所有 Win32 ctypes API 皆完整宣告 argtypes / restype。
"""

from __future__ import annotations

import hashlib
import logging
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from core.env_diagnostics import check_vigembus_service
from core.paths import app_base_dir

logger = logging.getLogger(__name__)

VIGEM_VERSION = "1.22.0"
VIGEM_FILENAME = "ViGEmBus_1.22.0_x64_x86_arm64.exe"
VIGEM_DOWNLOAD_URL = (
    "https://github.com/nefarius/ViGEmBus/releases/download/"
    f"v{VIGEM_VERSION}/{VIGEM_FILENAME}"
)
VIGEM_RELEASES_PAGE = "https://github.com/nefarius/ViGEmBus/releases/latest"
VIGEM_SHA256 = "89220a7865076b342892f98865f3499fb7c4cfd673159e89d352c360fd014c6a"

# MSI / WiX 成功與需重開機代碼
_MSI_EXIT_OK = 0
_MSI_EXIT_REBOOT_REQUIRED = 3010
_MSI_EXIT_REBOOT_INITIATED = 1641
_WIN_ERR_CANCELLED = 1223


@dataclass(frozen=True)
class InstallResult:
    """一鍵安裝 ViGEmBus 結果。"""

    ok: bool
    needs_reboot: bool
    cancelled: bool
    message: str
    service_status: str  # "ok" | "warn" | "error"


def bundled_installer_path() -> Path:
    """隨附驅動安裝檔預設路徑（與 exe / 專案根目錄同層的 drivers/ 資料夾）。"""
    return app_base_dir() / "drivers" / VIGEM_FILENAME


def temp_cache_installer_path() -> Path:
    """若程式目錄唯讀（如 Program Files）時退回的暫存快取路徑。"""
    return Path(tempfile.gettempdir()) / "Auto_POE2" / VIGEM_FILENAME


def compute_sha256(path: Path) -> str:
    """以 64KB 串流分塊計算檔案 SHA-256 十六進位雜湊值。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def verify_installer_sha256(path: Path, expected: str = VIGEM_SHA256) -> bool:
    """驗證安裝檔 SHA-256 是否與官方簽章版完全相符。"""
    if not path.is_file():
        return False
    try:
        return compute_sha256(path) == expected.strip().lower()
    except OSError:
        return False


def find_local_installer(*, require_sha256: bool = True) -> Optional[Path]:
    """
    尋找本機可用的官方 ViGEmBus 安裝檔（優先 exe 同層 drivers/、其次 _internal/drivers/ 與暫存快取）。
    """
    candidates: list[Path] = [bundled_installer_path()]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "drivers" / VIGEM_FILENAME)
    candidates.append(temp_cache_installer_path())

    for cand in candidates:
        if not cand.is_file():
            continue
        if require_sha256:
            if verify_installer_sha256(cand):
                return cand
            logger.warning("本機驅動檔 %s SHA-256 校驗不符，略過。", cand)
        else:
            if cand.stat().st_size > 1_000_000:
                return cand
    return None


def _pick_writable_target(preferred: Optional[Path]) -> Path:
    """選擇可寫入的目標儲存路徑（優先 drivers/，唯讀時自動改存 %TEMP%）。"""
    if preferred is not None:
        preferred.parent.mkdir(parents=True, exist_ok=True)
        return preferred
    bundled = bundled_installer_path()
    try:
        bundled.parent.mkdir(parents=True, exist_ok=True)
        probe = bundled.parent / ".write_test"
        probe.write_bytes(b"")
        probe.unlink(missing_ok=True)
        return bundled
    except OSError:
        fallback = temp_cache_installer_path()
        fallback.parent.mkdir(parents=True, exist_ok=True)
        return fallback


def download_vigem_installer(
    dest_path: Optional[Path] = None,
    *,
    url: str = VIGEM_DOWNLOAD_URL,
    expected_sha256: str = VIGEM_SHA256,
    on_progress: Optional[Callable[[int, int], None]] = None,
    timeout: float = 45.0,
) -> Path:
    """
    從官方 GitHub Release 下載 ViGEmBus 安裝檔並進行 SHA-256 完整性校驗。
    下載失敗或雜湊不符時會自動清理暫存檔並拋出 RuntimeError。
    """
    target = _pick_writable_target(dest_path)
    part_path = target.with_suffix(target.suffix + ".part")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Auto_POE2/2.0 (ViGEmBus-Installer)"},
    )
    hasher = hashlib.sha256()
    downloaded = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total_hdr = resp.headers.get("Content-Length")
            total_bytes = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
            with open(part_path, "wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total_bytes)

        actual_hash = hasher.hexdigest().lower()
        if expected_sha256 and actual_hash != expected_sha256.strip().lower():
            part_path.unlink(missing_ok=True)
            raise RuntimeError(
                f"下載的驅動檔 SHA-256 校驗失敗（實際 {actual_hash[:12]}…），已中止安裝以策安全。"
            )
        part_path.replace(target)
        return target
    except Exception as exc:
        part_path.unlink(missing_ok=True)
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError(f"下載 ViGEmBus 安裝檔失敗：{exc}") from exc


def launch_elevated_installer(
    installer_path: Path,
    *,
    silent: bool = True,
    timeout_sec: float = 180.0,
) -> tuple[bool, int, str]:
    """
    透過 Windows ShellExecuteExW(runas) 提權執行 ViGEmBus 官方安裝檔並等待完成。

    Returns:
        (ok, exit_code, detail_message)
    """
    if sys.platform != "win32":
        return (False, -1, "僅支援於 Windows 系統安裝 ViGEmBus 驅動。")
    if not installer_path.is_file():
        return (False, -1, f"找不到驅動安裝檔：{installer_path}")

    import ctypes
    from ctypes import wintypes

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SW_SHOWNORMAL = 1
    SW_HIDE = 0
    WAIT_OBJECT_0 = 0x00000000
    WAIT_TIMEOUT = 0x00000102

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
            ("lpIDList", wintypes.LPVOID),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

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
    sei.fMask = SEE_MASK_NOCLOSEPROCESS
    sei.hwnd = None
    sei.lpVerb = "runas"
    sei.lpFile = str(installer_path)
    sei.lpParameters = "/qn /norestart" if silent else ""
    sei.lpDirectory = str(installer_path.parent)
    sei.nShow = SW_HIDE if silent else SW_SHOWNORMAL

    if not shell32.ShellExecuteExW(ctypes.byref(sei)):
        err = ctypes.get_last_error()
        if err == _WIN_ERR_CANCELLED:
            return (False, _WIN_ERR_CANCELLED, "您已取消系統管理員授權（UAC）。")
        return (False, err, f"無法啟動驅動安裝程式（Windows 錯誤碼 {err}）。")

    hproc = sei.hProcess
    if not hproc:
        return (True, 0, "安裝程式已啟動。")

    try:
        wait_ms = max(5000, int(timeout_sec * 1000))
        wr = kernel32.WaitForSingleObject(hproc, wait_ms)
        if wr == WAIT_TIMEOUT:
            return (False, -2, "等待驅動安裝逾時，請確認是否有安裝精靈視窗等待操作。")
        if wr != WAIT_OBJECT_0:
            return (False, -3, f"等待安裝程序異常（代碼 {wr}）。")

        code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(hproc, ctypes.byref(code)):
            return (False, -4, "無法讀取安裝程式回傳狀態。")
        ec = int(code.value)
        if ec in (_MSI_EXIT_OK, _MSI_EXIT_REBOOT_REQUIRED, _MSI_EXIT_REBOOT_INITIATED):
            return (True, ec, "安裝程序已完成。")
        return (False, ec, f"安裝程式回傳非零代碼 {ec}。")
    finally:
        kernel32.CloseHandle(hproc)


def install_vigembus(
    *,
    silent: bool = True,
    on_status: Optional[Callable[[str], None]] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> InstallResult:
    """
    一站式自動安裝 ViGEmBus 驅動：
      1. 優先尋找已隨附／快取且通過 SHA-256 校驗的官方安裝檔（免下載）。
      2. 若本機不存在，自動從官方 GitHub Release 下載並驗算 SHA-256。
      3. 以系統管理員提權執行靜默安裝（/qn /norestart），完成後自動驗證 ViGEmBus 服務狀態。
    """
    def _emit(msg: str) -> None:
        if on_status is not None:
            on_status(msg)

    installer = find_local_installer(require_sha256=True)
    if installer is not None:
        _emit("已找到隨附官方驅動安裝檔，準備啟動安裝（請於 UAC 視窗點「是」）…")
    else:
        _emit(f"正在下載官方 ViGEmBus v{VIGEM_VERSION} 驅動安裝檔…")
        try:
            installer = download_vigem_installer(on_progress=on_progress)
        except Exception as exc:
            st, _, _ = check_vigembus_service()
            return InstallResult(
                ok=False,
                needs_reboot=False,
                cancelled=False,
                message=str(exc),
                service_status=st,
            )
        _emit("下載並通過 SHA-256 校驗，準備啟動安裝（請於 UAC 視窗點「是」）…")

    ok, exit_code, detail = launch_elevated_installer(installer, silent=silent)
    if not ok:
        st, _, _ = check_vigembus_service()
        return InstallResult(
            ok=False,
            needs_reboot=False,
            cancelled=(exit_code == _WIN_ERR_CANCELLED),
            message=detail,
            service_status=st,
        )

    _emit("正在驗證 ViGEmBus 系統服務狀態…")
    svc_status = "warn"
    for _ in range(10):
        svc_status, _, _ = check_vigembus_service()
        if svc_status == "ok":
            break
        time.sleep(0.35)

    needs_reboot = exit_code in (_MSI_EXIT_REBOOT_REQUIRED, _MSI_EXIT_REBOOT_INITIATED)
    if svc_status == "ok" and not needs_reboot:
        msg = f"ViGEmBus v{VIGEM_VERSION} 安裝完成且驅動已就緒，現在可直接點擊「▶ 啟動模擬」！"
    elif svc_status == "ok" and needs_reboot:
        msg = f"ViGEmBus v{VIGEM_VERSION} 已安裝就緒（系統建議重開機以完成最終登錄）。"
    elif needs_reboot:
        msg = f"ViGEmBus v{VIGEM_VERSION} 安裝完成，請重新啟動電腦後再開啟模擬。"
    else:
        msg = "安裝程式已完成，但尚未偵測到 ViGEmBus 執行中，建議重新啟動電腦後再試。"

    return InstallResult(
        ok=True,
        needs_reboot=needs_reboot,
        cancelled=False,
        message=msg,
        service_status=svc_status,
    )
