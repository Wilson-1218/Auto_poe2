"""
core/bug_report.py
一鍵 Bug 回報與診斷打包核心（免後端伺服器、自動去敏保護隱私）：
  - 自動隱藏本機使用者名稱與敏感路徑（C:\\Users\\<name> → C:\\Users\\<USER>）
  - 彙整版本號、系統環境體檢、輪替日誌（logs/app.log）、崩潰紀錄（logs/crash_*.log）
  - 可選附帶去敏 profiles.json、目前程式主視窗截圖（PNG）、最新自動跟隨回報紀錄
  - 輸出標準化 .zip 診斷包至 bug_reports/，並產出可直接貼至 Discord 或預填 GitHub Issue 的摘要
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from core.env_diagnostics import DiagnosticItem, run_environment_diagnostics
from core.logging_config import logs_dir
from core.paths import app_base_dir, is_frozen

APP_VERSION = "2.2.0"
GITHUB_REPO_URL = "https://github.com/Wilson-1218/Auto_poe2"
GITHUB_ISSUES_NEW_URL = f"{GITHUB_REPO_URL}/issues/new"

BUG_CATEGORIES: list[tuple[str, str]] = [
    ("bug", "功能異常 / Bug"),
    ("crash", "閃退 / 當機 / 執行緒崩潰"),
    ("ui", "介面跑版 / 顯示問題"),
    ("follow", "自動跟隨 / 小地圖偵測"),
    ("macro", "巨集中心 / 虛擬手把映射"),
    ("mk_bot", "祭祀選貨 / 半自動做裝 / 換界石"),
    ("perf", "效能卡頓 / CPU 偏高"),
    ("feature", "功能建議 / 改善提案"),
]

_SENSITIVE_KEY_TOKENS = ("token", "secret", "password", "cookie", "webhook", "api_key")
_WIN_USER_PATH_RE = re.compile(r"([A-Za-z]:\\Users\\)([^\\/\r\n\"']+)", re.IGNORECASE)
_WIN_USER_SLASH_RE = re.compile(r"([A-Za-z]:/Users/)([^\\/\r\n\"']+)", re.IGNORECASE)
_POSIX_USER_PATH_RE = re.compile(r"(/(?:Users|home)/)([^\\/\r\n\"']+)")


@dataclass(frozen=True)
class BugReportResult:
    """一次回報打包結果。"""

    zip_path: Path
    markdown_summary: str
    github_url: str
    included_files: list[str] = field(default_factory=list)


def bug_reports_dir() -> Path:
    """回傳診斷壓縮包輸出目錄（<app_base_dir>/bug_reports）。"""
    return app_base_dir() / "bug_reports"


def get_app_version_string() -> str:
    """取得版本字串（開發模式會嘗試附帶 git 短雜湊，失敗時靜默回傳基礎版本號）。"""
    mode = "portable-exe" if is_frozen() else "source"
    commit = ""
    if not is_frozen():
        try:
            head_file = app_base_dir() / ".git" / "HEAD"
            if head_file.is_file():
                head = head_file.read_text(encoding="utf-8", errors="ignore").strip()
                if head.startswith("ref:"):
                    ref_path = app_base_dir() / ".git" / head.split(":", 1)[1].strip()
                    if ref_path.is_file():
                        commit = ref_path.read_text(encoding="utf-8", errors="ignore").strip()[:7]
                elif len(head) >= 7:
                    commit = head[:7]
        except Exception:
            commit = ""
    suffix = f"+{commit}" if commit else ""
    return f"v{APP_VERSION}{suffix} ({mode})"


def sanitize_text(text: str, *, extra_usernames: list[str] | None = None) -> str:
    """將文字中的本機使用者目錄與使用者名稱替換為 <USER>，避免隱私外洩。"""
    if not text:
        return ""
    out = _WIN_USER_PATH_RE.sub(r"\1<USER>", text)
    out = _WIN_USER_SLASH_RE.sub(r"\1<USER>", out)
    out = _POSIX_USER_PATH_RE.sub(r"\1<USER>", out)

    candidates: list[str] = []
    for env_key in ("USERNAME", "USER"):
        val = os.environ.get(env_key, "").strip()
        if val and len(val) >= 3:
            candidates.append(val)
    if extra_usernames:
        for u in extra_usernames:
            if u and len(u) >= 3:
                candidates.append(u)

    for uname in dict.fromkeys(candidates):
        # 僅替換出現在路徑片段或獨立識別位置的帳號名，避免誤傷一般英文字
        out = re.sub(
            rf"(?<=[\\/\"'=:]){re.escape(uname)}(?=[\\/\"'\s,;:)\]]|$)",
            "<USER>",
            out,
            flags=re.IGNORECASE,
        )
    return out


def sanitize_json_payload(data: Any) -> Any:
    """遞迴去敏 JSON 結構（隱藏使用者路徑與任何疑似憑證欄位）。"""
    if isinstance(data, dict):
        cleaned: dict[str, Any] = {}
        for k, v in data.items():
            kl = str(k).lower()
            if any(tok in kl for tok in _SENSITIVE_KEY_TOKENS):
                cleaned[k] = "<REDACTED>"
            else:
                cleaned[k] = sanitize_json_payload(v)
        return cleaned
    if isinstance(data, list):
        return [sanitize_json_payload(item) for item in data]
    if isinstance(data, str):
        return sanitize_text(data)
    return data


def find_crash_logs(*, log_dir: Path | None = None, limit: int = 3) -> list[Path]:
    """依修改時間由新到舊回傳最新崩潰紀錄檔（logs/crash_*.log）。"""
    d = log_dir if log_dir is not None else logs_dir()
    if not d.is_dir():
        return []
    files = sorted(
        d.glob("crash_*.log"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return files[: max(0, int(limit))]


def read_tail_lines(path: Path, *, max_lines: int = 120, max_bytes: int = 256 * 1024) -> str:
    """安全讀取文字檔尾端最多 max_lines 行並執行去敏。"""
    if not path.is_file():
        return ""
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
            raw = f.read().decode("utf-8", errors="replace")
        lines = raw.splitlines()
        return sanitize_text("\n".join(lines[-max_lines:]))
    except Exception:
        return ""


def read_recent_app_log(*, log_dir: Path | None = None, max_lines: int = 150) -> str:
    d = log_dir if log_dir is not None else logs_dir()
    return read_tail_lines(d / "app.log", max_lines=max_lines)


def read_latest_crash_excerpt(
    *, log_dir: Path | None = None, max_lines: int = 60
) -> tuple[str | None, str]:
    """回傳 (最新崩潰檔名, 去敏後的堆疊摘錄)；若無崩潰紀錄回傳 (None, '')。"""
    crashes = find_crash_logs(log_dir=log_dir, limit=1)
    if not crashes:
        return None, ""
    latest = crashes[0]
    return latest.name, read_tail_lines(latest, max_lines=max_lines)


def collect_system_summary(
    *,
    game_window_keyword: str = "Path of Exile",
    active_page: str = "",
    sim_running: bool = False,
    diagnostics: list[DiagnosticItem] | None = None,
) -> dict[str, Any]:
    """蒐集結構化系統環境與體檢摘要（已自動去敏）。"""
    diag_items = (
        list(diagnostics)
        if diagnostics is not None
        else run_environment_diagnostics(game_window_keyword=game_window_keyword)
    )
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "app_version": get_app_version_string(),
        "os": platform.platform(),
        "python": sys.version.splitlines()[0],
        "cpu_count": os.cpu_count() or 0,
        "frozen": is_frozen(),
        "active_page": active_page or "unknown",
        "simulation_running": bool(sim_running),
        "diagnostics": [
            {
                "key": item.key,
                "title": item.title,
                "status": item.status,
                "detail": sanitize_text(item.detail),
                "hint": sanitize_text(item.hint),
            }
            for item in diag_items
        ],
    }


def format_markdown_summary(
    *,
    category: str,
    title: str,
    description: str,
    system_info: dict[str, Any],
    crash_filename: str | None = None,
    crash_excerpt: str = "",
    recent_log_excerpt: str = "",
    zip_filename: str | None = None,
) -> str:
    """產出同時適用於 GitHub Issue 與 Discord／聊天室貼上的精簡去敏 Markdown 摘要。"""
    cat_map = dict(BUG_CATEGORIES)
    cat_label = cat_map.get(category, category or "功能異常 / Bug")
    lines: list[str] = [
        f"## [{cat_label}] {title.strip() or '問題回報'}",
        "",
        "### 問題描述與重現步驟",
        description.strip() or "（尚未填寫描述）",
        "",
        "### 執行環境摘要",
        f"- **版本**：`{system_info.get('app_version', get_app_version_string())}`",
        f"- **系統**：`{system_info.get('os', platform.platform())}`",
        f"- **Python**：`{system_info.get('python', '')}`",
        f"- **所在分頁 / 模擬狀態**：`{system_info.get('active_page', 'unknown')}` / "
        f"`{'運行中' if system_info.get('simulation_running') else '已停止'}`",
    ]
    diag_list = system_info.get("diagnostics") or []
    if diag_list:
        lines.append("- **系統體檢**：")
        icon_map = {"ok": "✅", "warn": "⚠️", "error": "❌"}
        for d in diag_list:
            ico = icon_map.get(str(d.get("status", "")), "•")
            lines.append(f"  - {ico} {d.get('title', '')}：{d.get('detail', '')}")

    if crash_excerpt.strip():
        lines.extend(
            [
                "",
                f"### 最新崩潰紀錄（`{crash_filename or 'crash.log'}`）",
                "```text",
                crash_excerpt.strip()[-1800:],
                "```",
            ]
        )
    elif recent_log_excerpt.strip():
        # 挑出最近錯誤或最後 25 行日誌附在摘要裡
        tail_lines = recent_log_excerpt.strip().splitlines()[-25:]
        lines.extend(
            [
                "",
                "### 最近日誌摘錄（`logs/app.log` 尾端）",
                "```text",
                "\n".join(tail_lines)[-1500:],
                "```",
            ]
        )

    if zip_filename:
        lines.extend(
            [
                "",
                f"> 📎 完整診斷包：`{zip_filename}`（請將此 `.zip` 檔案直接拖曳至此處附加）",
            ]
        )
    return sanitize_text("\n".join(lines))


def build_github_issue_url(
    *,
    title: str,
    body: str,
    category: str = "bug",
    max_body_chars: int = 3400,
) -> str:
    """組裝 GitHub New Issue 預填網址，自動裁切過長內文避免超出瀏覽器 URL 上限。"""
    cat_prefix = {
        "crash": "[Crash] ",
        "ui": "[UI] ",
        "follow": "[Follow] ",
        "macro": "[Macro] ",
        "mk_bot": "[Bot] ",
        "perf": "[Perf] ",
        "feature": "[Feature] ",
    }.get(category, "[Bug] ")
    clean_title = title.strip() or "問題回報"
    full_title = (
        clean_title if clean_title.startswith("[") else f"{cat_prefix}{clean_title}"
    )

    safe_body = sanitize_text(body)
    if len(safe_body) > max_body_chars:
        safe_body = (
            safe_body[:max_body_chars].rstrip()
            + "\n\n...（內容過長已截斷，完整日誌請直接拖曳附上的 `.zip` 診斷包）"
        )

    params: dict[str, str] = {
        "title": full_title,
        "body": safe_body,
    }
    if category == "feature":
        params["labels"] = "enhancement"
    else:
        params["labels"] = "bug"
    return f"{GITHUB_ISSUES_NEW_URL}?{urllib.parse.urlencode(params)}"


def _find_latest_follow_report_files(reports_root: Path, *, max_files: int = 10) -> list[Path]:
    if not reports_root.is_dir():
        return []
    sessions = sorted(
        [p for p in reports_root.iterdir() if p.is_dir()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not sessions:
        return []
    latest_dir = sessions[0]
    files = sorted(
        [p for p in latest_dir.rglob("*") if p.is_file()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return files[:max_files]


def create_bug_report_bundle(
    *,
    category: str = "bug",
    title: str = "",
    description: str = "",
    active_page: str = "",
    sim_running: bool = False,
    game_window_keyword: str = "Path of Exile",
    include_logs: bool = True,
    include_profile: bool = True,
    include_screenshot: bool = False,
    include_follow_report: bool = False,
    profile_path: Path | None = None,
    screenshot_png: bytes | None = None,
    log_dir: Path | None = None,
    output_dir: Path | None = None,
    reports_dir: Path | None = None,
    diagnostics: list[DiagnosticItem] | None = None,
) -> BugReportResult:
    """建立去敏診斷壓縮包（.zip）與對應摘要、GitHub 預填網址。"""
    sys_info = collect_system_summary(
        game_window_keyword=game_window_keyword,
        active_page=active_page,
        sim_running=sim_running,
        diagnostics=diagnostics,
    )

    src_log_dir = log_dir if log_dir is not None else logs_dir()
    crash_name, crash_excerpt = (
        read_latest_crash_excerpt(log_dir=src_log_dir) if include_logs else (None, "")
    )
    recent_log = read_recent_app_log(log_dir=src_log_dir) if include_logs else ""

    out_dir = output_dir if output_dir is not None else bug_reports_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path = out_dir / f"bug_report_{stamp}.zip"

    summary_md = format_markdown_summary(
        category=category,
        title=title,
        description=description,
        system_info=sys_info,
        crash_filename=crash_name,
        crash_excerpt=crash_excerpt,
        recent_log_excerpt=recent_log,
        zip_filename=zip_path.name,
    )

    included: list[str] = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("SUMMARY.md", summary_md.encode("utf-8"))
        included.append("SUMMARY.md")

        zf.writestr(
            "system_info.json",
            json.dumps(sys_info, indent=2, ensure_ascii=False).encode("utf-8"),
        )
        included.append("system_info.json")

        if include_logs and src_log_dir.is_dir():
            for log_name in ("app.log", "app.log.1", "native_fault.log"):
                lp = src_log_dir / log_name
                if lp.is_file() and lp.stat().st_size > 0:
                    text = read_tail_lines(lp, max_lines=2000, max_bytes=1024 * 1024)
                    arc = f"logs/{log_name}"
                    zf.writestr(arc, text.encode("utf-8"))
                    included.append(arc)
            for cp in find_crash_logs(log_dir=src_log_dir, limit=3):
                text = read_tail_lines(cp, max_lines=500, max_bytes=512 * 1024)
                arc = f"logs/{cp.name}"
                zf.writestr(arc, text.encode("utf-8"))
                included.append(arc)

        if include_profile:
            prof_p = profile_path if profile_path is not None else (app_base_dir() / "config" / "profiles.json")
            if prof_p.is_file():
                try:
                    raw_prof = json.loads(prof_p.read_text(encoding="utf-8"))
                    safe_prof = sanitize_json_payload(raw_prof)
                    zf.writestr(
                        "profiles_sanitized.json",
                        json.dumps(safe_prof, indent=2, ensure_ascii=False).encode("utf-8"),
                    )
                    included.append("profiles_sanitized.json")
                except Exception:
                    pass

        if include_screenshot and screenshot_png:
            zf.writestr("window_screenshot.png", screenshot_png)
            included.append("window_screenshot.png")

        if include_follow_report:
            rep_root = reports_dir if reports_dir is not None else (app_base_dir() / "reports")
            for rf in _find_latest_follow_report_files(rep_root, max_files=10):
                arc = f"latest_follow_report/{rf.name}"
                try:
                    if rf.suffix.lower() in (".json", ".txt", ".log", ".csv", ".md"):
                        zf.writestr(
                            arc,
                            sanitize_text(rf.read_text(encoding="utf-8", errors="replace")).encode("utf-8"),
                        )
                    else:
                        zf.write(rf, arcname=arc)
                    included.append(arc)
                except Exception:
                    continue

    gh_url = build_github_issue_url(
        title=title,
        body=summary_md,
        category=category,
    )
    return BugReportResult(
        zip_path=zip_path,
        markdown_summary=summary_md,
        github_url=gh_url,
        included_files=included,
    )


def reveal_in_file_manager(path: Path) -> None:
    """在系統檔案總管中顯示並選取指定檔案或資料夾（Windows 優先使用 explorer /select）。"""
    try:
        resolved = path.resolve()
        if sys.platform == "win32":
            if resolved.is_file():
                subprocess.Popen(["explorer", f"/select,{resolved}"])
            else:
                os.startfile(str(resolved))
        else:
            os.startfile(str(resolved.parent if resolved.is_file() else resolved))  # type: ignore[attr-defined]
    except Exception:
        pass
