"""トレースログのテスト用ヘルパー(ログファイルを JSON Lines として読む).

`conftest.py` の fixture と各テストの両方から使う。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

# Shared-Logging ディレクトリを import パスに追加して `import trace_log` を可能にする
SHARED_LOGGING_DIR = Path(__file__).resolve().parent.parent
if str(SHARED_LOGGING_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_LOGGING_DIR))

#: テストで使うモジュール名(ログの `component` に載る)
COMPONENT = "test-component"

#: `log_event` が必ず書くキー
BASE_KEYS = {"ts", "component", "event", "trace", "span", "parent", "pid"}


def read_lines(path: str | Path) -> list[str]:
    """ログファイルを行のリストとして読む(空行は含めない)."""
    file = Path(path)
    if not file.exists():
        return []
    return [line for line in file.read_text(encoding="utf-8").splitlines() if line.strip()]


def read_events(path: str | Path) -> list[dict[str, Any]]:
    """ログファイルを 1 行 1 JSON として読む."""
    events: list[dict[str, Any]] = []
    for number, line in enumerate(read_lines(path), start=1):
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError as error:
            raise AssertionError(f"{path}:{number} 行が JSON として読めません: {line!r}") from error
    return events


class TraceLog:
    """1 つのログファイルに書かれたイベントを読むテスト用ヘルパー."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def lines(self) -> list[str]:
        """生の行(1 イベント = 1 行であることの検証用)."""
        return read_lines(self.path)

    def events(self, event: str | None = None) -> list[dict[str, Any]]:
        """記録された全イベント(event を渡すとその種類だけ)."""
        events = read_events(self.path)
        if event is None:
            return events
        return [item for item in events if item["event"] == event]

    def one(self, event: str) -> dict[str, Any]:
        """指定した種類のイベントがちょうど 1 件あることを確かめて返す."""
        matched = self.events(event)
        assert len(matched) == 1, f"{event} が 1 件ではありません: {self.event_names()}"
        return matched[0]

    def last(self) -> dict[str, Any]:
        """最後に記録されたイベント."""
        events = self.events()
        assert events, "イベントが 1 件も記録されていません"
        return events[-1]

    def event_names(self) -> list[str]:
        """記録順のイベント名."""
        return [item["event"] for item in self.events()]
