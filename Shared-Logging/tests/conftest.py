"""Shared-Logging のテスト共通設定.

`trace_log` はモジュールグローバル(logger のハンドラ / contextvar / 秘密の集合)と
環境変数で動くので、テストごとにその状態を退避・復元する。同じ pytest プロセスでは
他モジュール(Web サービスや MCP サーバー)のテストも走り、そちらは import 時に
`trace_log.setup()` を済ませているため、**元のハンドラを閉じずに温存**するのが要点。

ログの出力先は必ず `tmp_path` 配下にし、プロジェクトの `logs/` は作らない。
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

# 同ディレクトリの `trace_helpers` と Shared-Logging の `trace_log` を import できるようにする
TESTS_DIR = Path(__file__).resolve().parent
SHARED_LOGGING_DIR = TESTS_DIR.parent
for directory in (TESTS_DIR, SHARED_LOGGING_DIR):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

import trace_log  # noqa: E402

from trace_helpers import COMPONENT, TraceLog  # noqa: E402

#: 挙動が変わる環境変数(テストごとに退避して復元する)
TRACE_ENV_VARS = ("MCP_LOG_FILE", "MCP_LOG_MAX_CHARS", "MCP_LOG_STDERR", "MCP_LOG_LEVEL")

#: 既定値で動かしたい環境変数(テスト開始時に外す。MCP_LOG_FILE は各テストが明示指定する)
CLEARED_ENV_VARS = ("MCP_LOG_MAX_CHARS", "MCP_LOG_STDERR", "MCP_LOG_LEVEL")


# --- 状態の隔離 ---------------------------------------------------------


@pytest.fixture(autouse=True)
def isolate_trace_log() -> Iterator[None]:
    """`trace_log` のグローバル状態をテストごとに退避・復元する."""
    logger = logging.getLogger(trace_log.LOGGER_NAME)
    # 他モジュールが張ったハンドラは一旦外す(テスト中の setup() に閉じられないようにする)
    saved_handlers = list(logger.handlers)
    for handler in saved_handlers:
        logger.removeHandler(handler)
    saved_level = logger.level
    saved_propagate = logger.propagate
    saved_component = trace_log.component()
    saved_path = trace_log.log_path()
    saved_enabled = trace_log.is_enabled()
    saved_secrets = set(trace_log._secrets)
    saved_env = {name: os.environ.get(name) for name in TRACE_ENV_VARS}
    trace_token = trace_log._trace_id.set("")
    span_token = trace_log._span_id.set("")
    for name in CLEARED_ENV_VARS:
        os.environ.pop(name, None)

    try:
        yield
    finally:
        trace_log._span_id.reset(span_token)
        trace_log._trace_id.reset(trace_token)
        for name, value in saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        trace_log._secrets.clear()
        trace_log._secrets.update(saved_secrets)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        for handler in saved_handlers:
            logger.addHandler(handler)
        logger.setLevel(saved_level)
        logger.propagate = saved_propagate
        trace_log._component = saved_component
        trace_log._log_path = saved_path
        trace_log._enabled = saved_enabled


@pytest.fixture(scope="session", autouse=True)
def keep_project_logs_untouched() -> Iterator[None]:
    """テストがプロジェクトの `logs/` を作っていないことを最後に確かめる."""
    log_dir = trace_log.DEFAULT_LOG_PATH.parent
    existed = log_dir.exists()
    yield
    if not existed:
        assert not log_dir.exists(), f"テストがプロジェクトのログディレクトリを作りました: {log_dir}"


# --- setup 済みのログ ---------------------------------------------------


@pytest.fixture
def log_file(tmp_path: Path) -> Path:
    """まだ存在しないログファイルのパス(親ディレクトリも未作成)."""
    return tmp_path / "logs" / "trace.log"


@pytest.fixture
def tracer(log_file: Path) -> TraceLog:
    """`tmp_path` 配下のログへ setup 済みのヘルパーを返す."""
    assert trace_log.setup(COMPONENT, path=log_file) == log_file
    return TraceLog(log_file)
