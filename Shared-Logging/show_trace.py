#!/usr/bin/env python3
"""トレースログ(JSON Lines)を人が読める時系列として表示するビューア.

1 本のログファイルに全モジュール(Web サービス x2 / MCP サーバー x2 / MCP-Application)が
追記するので、そのままでは読みづらい。このスクリプトは trace(ユーザーの 1 依頼)ごとに
まとめ、span の親子関係でインデントして表示する。

使い方:
    python Shared-Logging/show_trace.py                       # 既定のログの最後の 3 依頼
    python Shared-Logging/show_trace.py logs/mcp-trace.log    # ファイルを指定
    python Shared-Logging/show_trace.py --last 10             # 直近 10 依頼
    python Shared-Logging/show_trace.py --trace 1a2b3c4d      # trace ID で絞る
    python Shared-Logging/show_trace.py --component mcp-application
    python Shared-Logging/show_trace.py --full                # data(リクエスト/レスポンス本文)も表示
    python Shared-Logging/show_trace.py --stats               # モジュール別・イベント別の集計
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

import trace_log

# イベントの見た目(先頭の記号)
MARKS = {
    "request": "→",
    "response": "←",
    "error": "!",
}


def load_events(path: Path) -> list[dict[str, Any]]:
    """JSON Lines を読み込む(壊れた行は飛ばす)."""
    events: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events


def depth_of(event: dict[str, Any], parents: dict[str, str]) -> int:
    """span の親を辿って入れ子の深さを求める."""
    depth = 0
    span = event.get("parent") or ""
    seen: set[str] = set()
    while span and span not in seen:
        seen.add(span)
        depth += 1
        span = parents.get(span, "")
    return depth


def format_event(event: dict[str, Any], parents: dict[str, str], *, full: bool) -> str:
    """1 イベントを 1 行(--full なら複数行)に整形する."""
    phase = event.get("event", "").rsplit(".", 1)[-1]
    mark = MARKS.get(phase, "-")
    indent = "  " * depth_of(event, parents)
    elapsed = f" {event['elapsed_ms']}ms" if event.get("elapsed_ms") is not None else ""
    parts = [
        event.get("ts", "")[11:23],
        f"[{event.get('component', ''):<20}]",
        f"{indent}{mark} {event.get('event', '')}",
    ]
    if event.get("target"):
        parts.append(str(event["target"]))
    if event.get("summary"):
        parts.append(f'"{str(event["summary"])[:120]}"')
    line = " ".join(parts) + elapsed
    if full and event.get("data") is not None:
        body = json.dumps(event["data"], ensure_ascii=False, indent=2)
        line += "\n" + "\n".join(f"{indent}      {row}" for row in body.splitlines())
    return line


def trace_title(events: list[dict[str, Any]]) -> str:
    """trace の見出し(最初の依頼文があればそれを使う)."""
    for event in events:
        if event.get("event") == "turn.request" and event.get("summary"):
            return str(event["summary"])
    for event in events:
        if event.get("target"):
            return str(event["target"])
    return ""


def print_traces(events: list[dict[str, Any]], *, last: int, trace: str | None, full: bool) -> None:
    """trace ごとにまとめて時系列で表示する."""
    parents = {event["span"]: event.get("parent", "") for event in events if event.get("span")}

    grouped: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        grouped.setdefault(event.get("trace", ""), []).append(event)

    keys = [key for key in grouped if not trace or key.startswith(trace)]
    if not trace and last > 0:
        keys = keys[-last:]

    for key in keys:
        group = grouped[key]
        components = sorted({event.get("component", "") for event in group})
        header = f"=== trace {key or '(なし)'} | {group[0].get('ts', '')} | {', '.join(components)}"
        title = trace_title(group)
        print(f"\n{header}\n=== 依頼: {title}" if title else f"\n{header}")
        for event in group:
            print(format_event(event, parents, full=full))


def print_stats(events: list[dict[str, Any]]) -> None:
    """モジュール別・イベント別の件数と、遅かった操作を表示する."""
    print(f"イベント数: {len(events)}")
    print(f"trace 数  : {len({event.get('trace', '') for event in events})}")

    print("\nモジュール別:")
    for name, count in Counter(event.get("component", "") for event in events).most_common():
        print(f"  {name:<24} {count:>6}")

    print("\nイベント別:")
    for name, count in Counter(event.get("event", "") for event in events).most_common():
        print(f"  {name:<24} {count:>6}")

    timed = [event for event in events if event.get("elapsed_ms") is not None]
    if timed:
        print("\n遅かった操作 (上位 10):")
        for event in sorted(timed, key=lambda item: item["elapsed_ms"], reverse=True)[:10]:
            print(
                f"  {event['elapsed_ms']:>9.1f}ms  {event.get('component', ''):<22}"
                f" {event.get('event', ''):<16} {event.get('target', '')}"
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="トレースログを時系列で表示する")
    parser.add_argument("path", nargs="?", default=None, help="ログファイル (既定: MCP_LOG_FILE か logs/mcp-trace.log)")
    parser.add_argument("--trace", default=None, help="この trace ID(先頭一致)だけ表示する")
    parser.add_argument("--last", type=int, default=3, help="直近いくつの trace を表示するか (既定: 3, 0 で全部)")
    parser.add_argument("--component", action="append", help="このモジュールのイベントだけ表示する(複数指定可)")
    parser.add_argument("--event", action="append", help="このイベント名で始まる行だけ表示する(複数指定可)")
    parser.add_argument("--full", action="store_true", help="data(リクエスト/レスポンス本文)も表示する")
    parser.add_argument("--stats", action="store_true", help="件数などの集計だけ表示する")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    path = Path(args.path) if args.path else trace_log.resolve_log_path()
    if path is None or not path.is_file():
        print(f"ログファイルが見つかりません: {path}")
        return 1

    events = load_events(path)
    if args.component:
        events = [event for event in events if event.get("component") in set(args.component)]
    if args.event:
        prefixes = tuple(args.event)
        events = [event for event in events if str(event.get("event", "")).startswith(prefixes)]

    if not events:
        print("該当するイベントがありません")
        return 1

    print(f"ログ: {path} ({len(events)} イベント)")
    if args.stats:
        print_stats(events)
    else:
        print_traces(events, last=max(0, args.last), trace=args.trace, full=args.full)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
