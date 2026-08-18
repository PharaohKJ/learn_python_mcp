"""MCP-Client のテスト共通設定.

MCP-Client ディレクトリを import パスに追加して `import nl_agent` などを可能にする。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

CLIENT_DIR = Path(__file__).resolve().parent.parent
if str(CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(CLIENT_DIR))

#: タグ抽出のテストで使う既知タグ
KNOWN_TAGS: list[str] = ["パソコン", "家具", "オーディオ", "入力機器"]


@pytest.fixture
def known_tags() -> list[str]:
    """`plan_from_query` などに渡す既知タグの一覧."""
    return list(KNOWN_TAGS)
