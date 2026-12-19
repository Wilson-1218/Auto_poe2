"""Bug 回報、輪替日誌、崩潰紀錄與去敏診斷打包單元測試。"""

from __future__ import annotations

import json
import zipfile

from core.bug_report import (
    build_github_issue_url,
    create_bug_report_bundle,
    sanitize_json_payload,
    sanitize_text,
)
from core.env_diagnostics import DiagnosticItem
from core.logging_config import write_crash_report


def test_sanitize_text_hides_windows_and_posix_usernames() -> None:
    raw = (
        r"File C:\Users\WilsonSecret\Desktop\Auto_poe2\main.py failed; "
        "also C:/Users/WilsonSecret/AppData and /home/bob_dev/test.log"
    )
    cleaned = sanitize_text(raw, extra_usernames=["WilsonSecret"])
    assert "WilsonSecret" not in cleaned
    assert "bob_dev" not in cleaned
    assert r"C:\Users\<USER>\Desktop" in cleaned
    assert "C:/Users/<USER>/AppData" in cleaned
    assert "/home/<USER>/test.log" in cleaned


def test_sanitize_json_payload_redacts_secrets_and_paths() -> None:
    payload = {
        "api_token": "ghp_super_secret_123",
        "discord_webhook": "https://discord.com/api/webhooks/123/abc",
        "macro_path": r"C:\Users\MyRealName\macros\1.json",
        "nested": [{"cookie": "POESESSID=xyz", "safe": 42}],
    }
    cleaned = sanitize_json_payload(payload)
    assert cleaned["api_token"] == "<REDACTED>"
    assert cleaned["discord_webhook"] == "<REDACTED>"
    assert "MyRealName" not in cleaned["macro_path"]
    assert cleaned["nested"][0]["cookie"] == "<REDACTED>"
    assert cleaned["nested"][0]["safe"] == 42


def test_write_crash_report_creates_log_file(tmp_path) -> None:
    try:
        raise RuntimeError("模擬背景執行緒崩潰")
    except RuntimeError as exc:
        crash_path, full_text = write_crash_report(
            type(exc),
            exc,
            exc.__traceback__,
            thread_name="FollowController",
            log_dir=tmp_path,
        )
    assert crash_path is not None and crash_path.is_file()
    assert crash_path.name.startswith("crash_")
    assert "FollowController" in full_text
    assert "模擬背景執行緒崩潰" in full_text
    assert crash_path.read_text(encoding="utf-8") == full_text


def test_create_bug_report_bundle_packages_sanitized_zip(tmp_path) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "app.log").write_text(
        r"2026-12-11 18:00:00 [ERROR] path C:\Users\PrivateUser\game.exe",
        encoding="utf-8",
    )
    (log_dir / "crash_20261211_180001.log").write_text(
        "Traceback:\nValueError: boom at C:\\Users\\PrivateUser\\run.py\n",
        encoding="utf-8",
    )

    prof_path = tmp_path / "profiles.json"
    prof_path.write_text(
        json.dumps(
            {
                "last_dir": r"C:\Users\PrivateUser\Documents",
                "secret_token": "should-not-leak",
                "follow": {"stop_dist": 130},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    reports_dir = tmp_path / "reports"
    sess = reports_dir / "session_20261211"
    sess.mkdir(parents=True)
    (sess / "summary.txt").write_text(
        r"saved under C:\Users\PrivateUser\reports", encoding="utf-8"
    )

    out_dir = tmp_path / "bug_reports"
    fake_diags = [
        DiagnosticItem(key="admin", title="管理員權限", status="ok", detail="已取得管理員權限"),
        DiagnosticItem(key="vigem", title="ViGEmBus 驅動", status="ok", detail="服務運行中"),
    ]
    res = create_bug_report_bundle(
        category="crash",
        title="跟隨測試崩潰",
        description="按 F6 後出現例外",
        active_page="follow",
        sim_running=True,
        include_logs=True,
        include_profile=True,
        include_screenshot=True,
        include_follow_report=True,
        profile_path=prof_path,
        screenshot_png=b"\x89PNG\r\n\x1a\nFAKEPNG",
        log_dir=log_dir,
        output_dir=out_dir,
        reports_dir=reports_dir,
        diagnostics=fake_diags,
    )

    assert res.zip_path.is_file()
    assert "SUMMARY.md" in res.included_files
    assert "system_info.json" in res.included_files
    assert "logs/app.log" in res.included_files
    assert "logs/crash_20261211_180001.log" in res.included_files
    assert "profiles_sanitized.json" in res.included_files
    assert "window_screenshot.png" in res.included_files
    assert "latest_follow_report/summary.txt" in res.included_files

    with zipfile.ZipFile(res.zip_path, "r") as zf:
        for name in zf.namelist():
            if name.endswith(".png"):
                continue
            content = zf.read(name).decode("utf-8")
            assert "PrivateUser" not in content, f"Leaked username in {name}"
            assert "should-not-leak" not in content, f"Leaked secret in {name}"

    assert "github.com/Wilson-1218/Auto_poe2/issues/new" in res.github_url
    assert "Crash" in res.github_url


def test_build_github_issue_url_truncates_huge_body() -> None:
    huge = "A" * 10000
    url = build_github_issue_url(title="超長日誌測試", body=huge, category="bug", max_body_chars=800)
    assert "issues/new?" in url
    assert len(url) < 4000


def test_bug_report_dialog_renders_cleanly_offscreen(tmp_path) -> None:
    from PySide6.QtWidgets import QApplication

    from ui.bug_report_dialog import BugReportDialog

    app = QApplication.instance() or QApplication([])
    crash_p = tmp_path / "crash_test.log"
    crash_p.write_text("ZeroDivisionError: division by zero\n", encoding="utf-8")
    dlg = BugReportDialog(
        active_page="macros",
        sim_running=False,
        crash_file=crash_p,
        crash_excerpt="ZeroDivisionError: division by zero",
    )
    dlg.show()
    app.processEvents()
    preview_txt = dlg._preview.toPlainText()
    assert "ZeroDivisionError" in preview_txt
    assert "macros" in preview_txt
    dlg.close()
    app.processEvents()
