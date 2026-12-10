#!/usr/bin/env python3
"""
從跟隨回報 session 產生 Markdown 摘要，供人工或 Cursor Agent 快速閱讀。

用法：
  python scripts/summarize_follow_report.py reports/follow_1_20260101_120000
  python scripts/summarize_follow_report.py reports/follow_1_20260101_120000 -o report.md
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def _load_manifest(session: Path) -> list[dict]:
    manifest = session / "manifest.jsonl"
    if not manifest.is_file():
        return []
    rows: list[dict] = []
    for line in manifest.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def summarize_session(session: Path) -> str:
    rows = _load_manifest(session)
    summary_path = session / "summary.json"
    summary: dict = {}
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))

    status_counts = Counter(r.get("status", "?") for r in rows)
    flag_counts: Counter[str] = Counter()
    trigger_counts = Counter(r.get("trigger", "?") for r in rows)
    for r in rows:
        for f in r.get("flags") or []:
            flag_counts[f] += 1

    avg_analyze = avg_fp = avg_dist = 0.0
    if rows:
        avg_analyze = sum(r.get("analyze_ms", 0) for r in rows) / len(rows)
        avg_fp = sum(r.get("find_path_ms", 0) for r in rows) / len(rows)
        avg_dist = sum(r.get("distance", 0) for r in rows) / len(rows)

    lines = [
        f"# 跟隨回報摘要：{session.name}",
        "",
        f"- 路徑：`{session.resolve()}`",
        f"- 快照數：{len(rows)}",
    ]
    if summary:
        lines.extend([
            f"- 持續時間：{summary.get('duration_sec', '?')} 秒",
            f"- 結束原因：{summary.get('reason', '?')}",
        ])
    lines.extend([
        "",
        "## 狀態分布",
        "",
    ])
    for k, v in status_counts.most_common():
        lines.append(f"- `{k}`：{v}")

    lines.extend(["", "## 問題 flags", ""])
    if flag_counts:
        for k, v in flag_counts.most_common():
            lines.append(f"- `{k}`：{v}")
    else:
        lines.append("- （無）")

    lines.extend([
        "",
        "## 觸發來源",
        "",
    ])
    for k, v in trigger_counts.most_common():
        lines.append(f"- `{k}`：{v}")

    lines.extend([
        "",
        "## 平均指標",
        "",
        f"- analyze_ms：{avg_analyze:.1f}",
        f"- find_path_ms：{avg_fp:.1f}",
        f"- distance px：{avg_dist:.1f}",
        "",
        "## 建議後續",
        "",
        "1. 開啟含 `no_path` / `margin_skip` 的 overlay PNG 對照 manifest。",
        "2. 在 Cursor 請 Agent 讀本檔 + manifest.jsonl + 異常幀圖片。",
        "3. 調參後再跑一輪 session 做前後對比。",
        "",
    ])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Summarize follow report session")
    parser.add_argument("session_dir", type=Path, help="reports/follow_* session folder")
    parser.add_argument(
        "-o", "--output", type=Path, default=None,
        help="Write markdown to file (default: stdout)",
    )
    args = parser.parse_args()
    session = args.session_dir.resolve()
    if not session.is_dir():
        raise SystemExit(f"Not a directory: {session}")

    text = summarize_session(session)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"Wrote {args.output}")
    else:
        print(text)


if __name__ == "__main__":
    main()
