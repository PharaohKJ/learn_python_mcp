"""プロジェクト全体のテスト共通設定.

各モジュールは共通のトレースログ(Shared-Logging)へ追記するので、テスト実行中は
本番のログ(`logs/mcp-trace.log`)を汚さないよう、一時ファイルへ出力先を切り替える。
`MCP_LOG_FILE` は各テストが起動する子プロセス(uvicorn / MCP サーバー)にも
そのまま引き継がれる。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
SHARED_LOGGING_DIR = PROJECT_ROOT / "Shared-Logging"
if str(SHARED_LOGGING_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_LOGGING_DIR))

# モジュールの import より先に設定する(import 時にログ出力先が決まるモジュールがある)
_LOG_DIR = tempfile.mkdtemp(prefix="mcp-trace-tests-")
os.environ.setdefault("MCP_LOG_FILE", str(Path(_LOG_DIR) / "test-trace.log"))


def pytest_sessionfinish(session, exitstatus) -> None:  # noqa: ANN001, ARG001
    """テスト用のログを片付ける."""
    shutil.rmtree(_LOG_DIR, ignore_errors=True)
