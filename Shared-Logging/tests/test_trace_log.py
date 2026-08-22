"""共通トレースログ基盤(`trace_log`)の単体テスト.

外部プロセスを起動するのは「複数プロセスから同じファイルへ追記しても行が壊れない」
ことを確かめる最後のテストだけ(この設計の根拠になるので確認する)。
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

import trace_log
from trace_helpers import BASE_KEYS, COMPONENT, SHARED_LOGGING_DIR, TraceLog, read_events, read_lines

TS_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
HEX_ID_PATTERN = re.compile(r"^[0-9a-f]+$")


# --- resolve_log_path ---------------------------------------------------


def test_resolve_log_path_argument_wins_over_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_LOG_FILE", str(tmp_path / "from-env.log"))

    assert trace_log.resolve_log_path(tmp_path / "explicit.log") == tmp_path / "explicit.log"
    assert trace_log.resolve_log_path(str(tmp_path / "explicit.log")) == tmp_path / "explicit.log"


def test_resolve_log_path_uses_env_when_no_argument(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_LOG_FILE", str(tmp_path / "from-env.log"))

    assert trace_log.resolve_log_path() == tmp_path / "from-env.log"
    assert trace_log.resolve_log_path(None) == tmp_path / "from-env.log"


def test_resolve_log_path_falls_back_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_LOG_FILE", raising=False)

    assert trace_log.DEFAULT_LOG_PATH == trace_log.PROJECT_ROOT / "logs" / "mcp-trace.log"
    assert trace_log.resolve_log_path() == trace_log.DEFAULT_LOG_PATH
    # 空文字や空白だけの指定も既定値扱い
    assert trace_log.resolve_log_path("") == trace_log.DEFAULT_LOG_PATH
    assert trace_log.resolve_log_path("   ") == trace_log.DEFAULT_LOG_PATH


def test_resolve_log_path_env_is_ignored_when_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_LOG_FILE", "  ")

    assert trace_log.resolve_log_path() == trace_log.DEFAULT_LOG_PATH


@pytest.mark.parametrize("value", sorted(trace_log.DISABLED_VALUES))
def test_resolve_log_path_disabled_values(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_LOG_FILE", raising=False)

    assert trace_log.resolve_log_path(value) is None
    assert trace_log.resolve_log_path(f" {value.upper()} ") is None
    # 環境変数経由でも無効化できる
    monkeypatch.setenv("MCP_LOG_FILE", value)
    assert trace_log.resolve_log_path() is None


def test_resolve_log_path_relative_is_based_on_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    resolved = trace_log.resolve_log_path("logs/relative.log")

    assert resolved is not None
    assert resolved.is_absolute()
    assert resolved == Path.cwd() / "logs" / "relative.log"
    assert not resolved.exists(), "パスを決めるだけでファイルは作らない"


def test_resolve_log_path_expands_user() -> None:
    assert trace_log.resolve_log_path("~/mcp-trace.log") == Path.home() / "mcp-trace.log"


# --- setup --------------------------------------------------------------


def test_setup_creates_parent_directory_and_writes_start(log_file: Path) -> None:
    assert not log_file.parent.exists()

    returned = trace_log.setup(COMPONENT, path=log_file, api_base_url="http://127.0.0.1:8000")

    assert returned == log_file
    assert log_file.parent.is_dir()
    assert trace_log.is_enabled() is True
    assert trace_log.log_path() == log_file
    assert trace_log.component() == COMPONENT

    events = read_events(log_file)
    assert len(events) == 1, "component.start が 1 行だけ書かれる"
    start = events[0]
    assert start["event"] == "component.start"
    assert start["component"] == COMPONENT
    assert start["pid"] == os.getpid()
    assert start["data"] == {"log_file": str(log_file), "api_base_url": "http://127.0.0.1:8000"}


def test_setup_appends_to_existing_file(log_file: Path) -> None:
    trace_log.setup(COMPONENT, path=log_file)
    trace_log.setup("second-component", path=log_file)

    events = read_events(log_file)
    assert [event["component"] for event in events] == [COMPONENT, "second-component"]
    assert trace_log.component() == "second-component"


def test_setup_uses_env_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "env" / "trace.log"
    monkeypatch.setenv("MCP_LOG_FILE", str(target))

    assert trace_log.setup(COMPONENT) == target
    assert read_events(target)[0]["event"] == "component.start"


def test_setup_export_env_rewrites_mcp_log_file(log_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_LOG_FILE", "off")

    trace_log.setup(COMPONENT, path=log_file, export_env=True)

    assert os.environ["MCP_LOG_FILE"] == str(log_file)


def test_setup_without_export_env_keeps_environment(log_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_LOG_FILE", "keep-me.log")

    trace_log.setup(COMPONENT, path=log_file)

    assert os.environ["MCP_LOG_FILE"] == "keep-me.log"


def test_setup_disabled_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    assert trace_log.setup(COMPONENT, path="off") is None
    assert trace_log.is_enabled() is False
    assert trace_log.log_path() is None

    trace_log.log_event("should.not.appear", data={"a": 1})
    with trace_log.span("web", target="GET /x"):
        pass

    assert list(tmp_path.iterdir()) == [], "無効化中はファイルを 1 つも作らない"


def test_setup_disabled_via_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MCP_LOG_FILE", "none")

    assert trace_log.setup(COMPONENT) is None
    assert trace_log.is_enabled() is False
    assert list(tmp_path.iterdir()) == []


def test_setup_level_controls_debug_enabled(log_file: Path) -> None:
    trace_log.setup(COMPONENT, path=log_file)
    assert trace_log.debug_enabled() is False
    trace_log.log_event("verbose.event", level=logging.DEBUG)
    assert read_events(log_file)[-1]["event"] == "component.start", "INFO 設定では DEBUG は書かれない"

    trace_log.setup(COMPONENT, path=log_file, level="DEBUG")
    assert trace_log.debug_enabled() is True
    trace_log.log_event("verbose.event", level=logging.DEBUG)
    assert read_events(log_file)[-1]["event"] == "verbose.event"


def test_setup_level_from_env(log_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_LOG_LEVEL", "debug")

    trace_log.setup(COMPONENT, path=log_file)

    assert trace_log.debug_enabled() is True


# --- log_event ----------------------------------------------------------


def test_log_event_record_keys(tracer: TraceLog) -> None:
    trace_log.log_event(
        "rest.request",
        target="GET /products",
        summary="商品一覧",
        data={"params": {"limit": 10}},
        elapsed_ms=12.345,
    )

    event = tracer.one("rest.request")
    assert set(event) == BASE_KEYS | {"target", "summary", "elapsed_ms", "data"}
    assert TS_PATTERN.match(event["ts"]), event["ts"]
    assert datetime.fromisoformat(event["ts"]).utcoffset().total_seconds() == 0
    assert event["component"] == COMPONENT
    assert event["pid"] == os.getpid()
    assert event["target"] == "GET /products"
    assert event["summary"] == "商品一覧"
    assert event["elapsed_ms"] == 12.3, "小数第 1 位に丸める"
    assert event["data"] == {"params": {"limit": 10}}
    assert event["trace"] == "" and event["span"] == "" and event["parent"] == ""


def test_log_event_omits_empty_optional_fields(tracer: TraceLog) -> None:
    trace_log.log_event("plain.event")

    event = tracer.one("plain.event")
    assert set(event) == BASE_KEYS


def test_log_event_keeps_explicit_span_and_parent(tracer: TraceLog) -> None:
    trace_log.new_trace("trace-1")

    trace_log.log_event("manual.event", span="span-1", parent="parent-1")

    event = tracer.one("manual.event")
    assert (event["trace"], event["span"], event["parent"]) == ("trace-1", "span-1", "parent-1")


def test_log_event_data_may_be_any_json_value(tracer: TraceLog) -> None:
    trace_log.log_event("list.event", data=[1, "二", {"three": True}])
    trace_log.log_event("text.event", data="ただの文字列")
    trace_log.log_event("object.event", data={"path": Path("/tmp/x")})

    assert tracer.one("list.event")["data"] == [1, "二", {"three": True}]
    assert tracer.one("text.event")["data"] == "ただの文字列"
    assert tracer.one("object.event")["data"] == {"path": "/tmp/x"}, "JSON 化できない値は str() で載る"


def test_log_event_is_noop_when_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    trace_log.setup(COMPONENT, path="-")

    trace_log.log_event("ignored.event", data={"a": 1})

    assert list(tmp_path.iterdir()) == []


# --- 秘密の伏せ字 -------------------------------------------------------


def test_data_keys_that_look_secret_are_masked(tracer: TraceLog) -> None:
    trace_log.log_event(
        "llm.request",
        data={
            "api_key": "sk-1234567890",
            "apikey": "sk-1234567890",
            "api-key": "sk-1234567890",
            "Authorization": "Bearer abc",
            "X-Secret": "s",
            "access_token": "t",
            "password": "p",
            "model": "gpt-4o-mini",
            "nested": {"OPENAI_API_KEY": "sk-nested", "keep": 1},
            "items": [{"token": "tok", "name": "ok"}, {"plain": "value"}],
        },
    )

    data = tracer.one("llm.request")["data"]
    assert data["api_key"] == "***"
    assert data["apikey"] == "***"
    assert data["api-key"] == "***"
    assert data["Authorization"] == "***"
    assert data["X-Secret"] == "***"
    assert data["access_token"] == "***"
    assert data["password"] == "***"
    assert data["model"] == "gpt-4o-mini", "秘密でないキーはそのまま"
    assert data["nested"] == {"OPENAI_API_KEY": "***", "keep": 1}
    assert data["items"] == [{"token": "***", "name": "ok"}, {"plain": "value"}]


def test_registered_secret_is_masked_in_summary_and_data(tracer: TraceLog) -> None:
    secret = "sk-super-secret-value"
    trace_log.register_secret(secret)

    trace_log.log_event(
        "llm.request",
        summary=f"key={secret} を使った",
        data={"header": f"Bearer {secret}", "nested": {"values": [secret]}},
    )

    event = tracer.one("llm.request")
    assert event["summary"] == "key=*** を使った"
    assert event["data"] == {"header": "Bearer ***", "nested": {"values": ["***"]}}
    assert secret not in tracer.lines()[-1]


def test_register_secret_ignores_short_and_empty_values(tracer: TraceLog) -> None:
    trace_log.register_secret(None)
    trace_log.register_secret("")
    trace_log.register_secret("short")

    trace_log.log_event("plain.event", summary="short は伏せない")

    assert tracer.one("plain.event")["summary"] == "short は伏せない"


# --- 切り詰め -----------------------------------------------------------


def test_max_chars_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    assert trace_log.max_chars() == trace_log.DEFAULT_MAX_CHARS

    monkeypatch.setenv("MCP_LOG_MAX_CHARS", "500")
    assert trace_log.max_chars() == 500

    monkeypatch.setenv("MCP_LOG_MAX_CHARS", "10")
    assert trace_log.max_chars() == 200, "下限は 200 文字"

    monkeypatch.setenv("MCP_LOG_MAX_CHARS", "not-a-number")
    assert trace_log.max_chars() == trace_log.DEFAULT_MAX_CHARS


def test_large_data_is_truncated(tracer: TraceLog, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_LOG_MAX_CHARS", "200")
    payload = "あ" * 5000

    trace_log.log_event("big.event", data={"payload": payload})

    data = tracer.one("big.event")["data"]
    assert set(data) == {"_truncated", "text"}
    assert data["_truncated"] > 200
    assert len(data["text"]) == 200
    assert data["text"].startswith('{"payload": "あ')


def test_small_data_is_not_truncated(tracer: TraceLog, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_LOG_MAX_CHARS", "2000")

    trace_log.log_event("small.event", data={"payload": "x" * 100})

    assert tracer.one("small.event")["data"] == {"payload": "x" * 100}


def test_one_event_is_always_one_line(tracer: TraceLog) -> None:
    noisy = {"text": "1 行目\n2 行目\r\n3 行目\n" * 500, "tab": "a\tb"}

    trace_log.log_event("noisy.event", summary="改行\nを含む要約", data=noisy)
    trace_log.log_event("second.event", data={"ok": True})

    lines = tracer.lines()
    assert len(lines) == 3, "component.start + 2 イベント = 3 行"
    assert [json.loads(line)["event"] for line in lines] == [
        "component.start",
        "noisy.event",
        "second.event",
    ]
    assert "\n" not in lines[1] and "\r" not in lines[1]


# --- span ---------------------------------------------------------------


def test_span_writes_request_and_response_pair(tracer: TraceLog) -> None:
    with trace_log.span("rest", target="GET /products", summary="一覧", data={"limit": 5}) as span:
        assert trace_log.current_span() == span.id

    request = tracer.one("rest.request")
    response = tracer.one("rest.response")
    assert tracer.event_names() == ["component.start", "rest.request", "rest.response"]
    assert request["span"] == response["span"] == span.id
    assert request["parent"] == response["parent"] == ""
    assert request["target"] == response["target"] == "GET /products"
    assert request["summary"] == "一覧"
    assert request["data"] == {"limit": 5}
    assert "elapsed_ms" not in request, "elapsed_ms は response 行にだけ載る"
    assert response["elapsed_ms"] >= 0
    assert request["trace"] == response["trace"] != ""
    assert trace_log.current_span() == "", "span を抜けたら元に戻る"


def test_span_elapsed_ms_measures_duration(tracer: TraceLog) -> None:
    with trace_log.span("slow") as span:
        time.sleep(0.02)
        assert span.elapsed_ms > 0

    assert tracer.one("slow.response")["elapsed_ms"] >= 15


def test_span_error_is_logged_and_exception_reraised(tracer: TraceLog) -> None:
    with pytest.raises(ValueError, match="こわれた"):
        with trace_log.span("rest", target="GET /boom"):
            raise ValueError("こわれた")

    assert tracer.event_names() == ["component.start", "rest.request", "rest.error"]
    error = tracer.one("rest.error")
    assert error["summary"] == "ValueError: こわれた"
    assert error["target"] == "GET /boom"
    assert error["elapsed_ms"] >= 0
    assert tracer.events("rest.response") == []
    assert trace_log.current_span() == "", "例外でも span は元に戻る"


def test_nested_spans_chain_parents(tracer: TraceLog) -> None:
    with trace_log.span("turn", target="user") as outer:
        with trace_log.span("tool", target="search_products") as middle:
            with trace_log.span("rest", target="GET /products") as inner:
                pass

    ids = {"outer": outer.id, "middle": middle.id, "inner": inner.id}
    assert len(set(ids.values())) == 3
    assert outer.parent == ""
    assert middle.parent == outer.id
    assert inner.parent == middle.id
    for kind, span_id, parent in (
        ("turn", outer.id, ""),
        ("tool", middle.id, outer.id),
        ("rest", inner.id, middle.id),
    ):
        for suffix in ("request", "response"):
            event = tracer.one(f"{kind}.{suffix}")
            assert (event["span"], event["parent"]) == (span_id, parent)
    traces = {event["trace"] for event in tracer.events() if event["event"] != "component.start"}
    assert len(traces) == 1, "入れ子でも trace は 1 つ"


def test_span_finish_content_lands_on_response(tracer: TraceLog) -> None:
    with trace_log.span("web", target="GET /items") as span:
        span.finish(summary="200", data={"status": 200}, count=3)

    response = tracer.one("web.response")
    assert response["summary"] == "200"
    assert response["data"] == {"status": 200, "count": 3}
    assert "summary" not in tracer.one("web.request")


def test_span_finish_can_be_called_with_only_extras(tracer: TraceLog) -> None:
    with trace_log.span("turn") as span:
        span.finish(answer="はい")

    assert tracer.one("turn.response")["data"] == {"answer": "はい"}


def test_span_note_shares_span_and_parent(tracer: TraceLog) -> None:
    with trace_log.span("turn", target="user") as outer:
        with trace_log.span("llm", target="gpt-4o-mini") as inner:
            inner.note("llm.tool_use", summary="search_products", data={"arguments": {"keyword": "ペン"}})

    note = tracer.one("llm.tool_use")
    assert note["span"] == inner.id
    assert note["parent"] == outer.id == inner.parent
    assert note["target"] == "gpt-4o-mini"
    assert note["summary"] == "search_products"
    assert note["data"] == {"arguments": {"keyword": "ペン"}}
    assert tracer.event_names() == [
        "component.start",
        "turn.request",
        "llm.request",
        "llm.tool_use",
        "llm.response",
        "turn.response",
    ]


def test_span_starts_new_trace_when_missing(tracer: TraceLog) -> None:
    assert trace_log.current_trace() == ""

    with trace_log.span("turn"):
        trace = trace_log.current_trace()

    assert len(trace) == 16 and HEX_ID_PATTERN.match(trace)
    assert tracer.one("turn.request")["trace"] == trace


def test_span_accepts_explicit_trace_id(tracer: TraceLog) -> None:
    trace_log.new_trace("old-trace")

    with trace_log.span("turn", trace_id="given-trace"):
        pass

    assert trace_log.current_trace() == "given-trace"
    assert tracer.one("turn.request")["trace"] == "given-trace"


def test_span_keeps_current_trace(tracer: TraceLog) -> None:
    trace_log.new_trace("keep-me")

    with trace_log.span("turn"):
        pass

    assert tracer.one("turn.request")["trace"] == "keep-me"


# --- trace の伝播 -------------------------------------------------------


def test_new_id_lengths() -> None:
    assert len(trace_log.new_id()) == 8
    assert len(trace_log.new_id(8)) == 16
    assert HEX_ID_PATTERN.match(trace_log.new_id(2))
    assert trace_log.new_id() != trace_log.new_id()


def test_new_trace_generates_and_resets_span() -> None:
    trace_log.adopt("t", "s")

    trace = trace_log.new_trace()

    assert trace == trace_log.current_trace()
    assert len(trace) == 16
    assert trace_log.current_span() == "", "新しい trace では親 span を引き継がない"
    assert trace_log.new_trace("explicit") == "explicit"
    assert trace_log.current_trace() == "explicit"


def test_adopt_takes_over_or_generates() -> None:
    assert trace_log.adopt("t-1", "s-1") == "t-1"
    assert (trace_log.current_trace(), trace_log.current_span()) == ("t-1", "s-1")

    assert trace_log.adopt("t-2") == "t-2"
    assert trace_log.current_span() == ""

    generated = trace_log.adopt(None)
    assert len(generated) == 16
    assert trace_log.adopt("   ") != "   "
    assert len(trace_log.current_trace()) == 16


def test_trace_headers_and_meta_round_trip() -> None:
    trace_log.new_trace("trace-abc")

    headers = trace_log.trace_headers()
    meta = trace_log.trace_meta()

    assert headers == {trace_log.TRACE_HEADER: "trace-abc"}
    assert meta == {trace_log.TRACE_META_KEY: "trace-abc"}

    with trace_log.span("turn") as span:
        headers = trace_log.trace_headers()
        meta = trace_log.trace_meta()
        assert headers == {trace_log.TRACE_HEADER: "trace-abc", trace_log.PARENT_SPAN_HEADER: span.id}
        assert meta == {trace_log.TRACE_META_KEY: "trace-abc", trace_log.PARENT_SPAN_META_KEY: span.id}


def test_trace_headers_generate_trace_when_missing() -> None:
    assert trace_log.current_trace() == ""

    headers = trace_log.trace_headers()

    assert headers[trace_log.TRACE_HEADER] == trace_log.current_trace() != ""
    assert trace_log.PARENT_SPAN_HEADER not in headers


def test_trace_meta_generates_trace_when_missing() -> None:
    meta = trace_log.trace_meta()

    assert meta[trace_log.TRACE_META_KEY] == trace_log.current_trace() != ""
    assert trace_log.PARENT_SPAN_META_KEY not in meta


def test_adopt_headers_is_case_insensitive() -> None:
    adopted = trace_log.adopt_headers({"x-trace-id": "trace-xyz", "X-PARENT-SPAN-ID": "span-parent"})

    assert adopted == "trace-xyz"
    assert trace_log.current_trace() == "trace-xyz"
    assert trace_log.current_span() == "span-parent"


def test_adopt_headers_round_trip_from_trace_headers() -> None:
    trace_log.new_trace("trace-round")
    with trace_log.span("turn") as span:
        headers = trace_log.trace_headers()

    trace_log.adopt_headers(headers)

    assert trace_log.current_trace() == "trace-round"
    assert trace_log.current_span() == span.id


def test_adopt_headers_without_values_generates_trace() -> None:
    assert len(trace_log.adopt_headers(None)) == 16
    assert trace_log.current_span() == ""
    assert len(trace_log.adopt_headers({})) == 16
    assert len(trace_log.adopt_headers({"content-type": "application/json"})) == 16


def test_adopt_meta_round_trip() -> None:
    trace_log.new_trace("trace-meta")
    with trace_log.span("tool") as span:
        meta = trace_log.trace_meta()

    trace_log.adopt_meta(meta)

    assert trace_log.current_trace() == "trace-meta"
    assert trace_log.current_span() == span.id


def test_adopt_meta_handles_missing_and_non_string_values() -> None:
    assert len(trace_log.adopt_meta(None)) == 16
    assert trace_log.current_span() == ""

    assert trace_log.adopt_meta({trace_log.TRACE_META_KEY: 12345}) == "12345"
    assert trace_log.adopt_meta({trace_log.PARENT_SPAN_META_KEY: "only-parent"}) != ""
    assert trace_log.current_span() == "only-parent"


def test_propagation_works_while_logging_is_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ログを止めても trace の伝播だけは生きている(下流のログと突き合わせられる)."""
    monkeypatch.chdir(tmp_path)
    trace_log.setup(COMPONENT, path="off")

    trace = trace_log.new_trace()
    with trace_log.span("turn", target="user") as span:
        headers = trace_log.trace_headers()
        meta = trace_log.trace_meta()

    assert trace_log.is_enabled() is False
    assert headers == {trace_log.TRACE_HEADER: trace, trace_log.PARENT_SPAN_HEADER: span.id}
    assert meta == {trace_log.TRACE_META_KEY: trace, trace_log.PARENT_SPAN_META_KEY: span.id}
    assert trace_log.adopt_headers(headers) == trace
    assert list(tmp_path.iterdir()) == []


# --- 複数プロセスからの追記 ---------------------------------------------


WRITER_SCRIPT = '''\
"""同じログファイルへ追記する子プロセス(shared, component, log_file, count)."""

import sys

sys.path.insert(0, sys.argv[1])

import trace_log

component, log_file, count = sys.argv[2], sys.argv[3], int(sys.argv[4])
trace_log.setup(component, path=log_file)
trace_log.new_trace(f"trace-{component}")
payload = "追記テスト" * 40
for index in range(count):
    trace_log.log_event(
        "worker.tick",
        target=f"{component}#{index}",
        summary="複数プロセスからの追記",
        data={"index": index, "payload": payload},
    )
'''

PROCESS_COUNT = 3
EVENTS_PER_PROCESS = 50


def test_multiple_processes_append_without_corrupting_lines(tmp_path: Path) -> None:
    """複数プロセスが 1 つのファイルへ同時に追記しても行が混ざらない(この設計の根拠)."""
    script = tmp_path / "writer.py"
    script.write_text(WRITER_SCRIPT, encoding="utf-8")
    log_file = tmp_path / "shared" / "mcp-trace.log"
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("MCP_LOG_FILE", None)
    components = [f"writer-{number}" for number in range(PROCESS_COUNT)]

    processes = [
        subprocess.Popen(
            [
                sys.executable,
                str(script),
                str(SHARED_LOGGING_DIR),
                component,
                str(log_file),
                str(EVENTS_PER_PROCESS),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        for component in components
    ]
    for process in processes:
        _, stderr = process.communicate(timeout=60)
        assert process.returncode == 0, stderr

    events = read_events(log_file)  # 1 行でも壊れていればここで失敗する
    expected = PROCESS_COUNT * (EVENTS_PER_PROCESS + 1)  # component.start を含む
    assert len(events) == expected
    assert len(read_lines(log_file)) == expected, "1 イベント = 1 行のまま"

    ticks = [event for event in events if event["event"] == "worker.tick"]
    assert len(ticks) == PROCESS_COUNT * EVENTS_PER_PROCESS
    pids = {event["pid"] for event in events}
    assert len(pids) == PROCESS_COUNT, "別プロセスから書かれている"
    assert os.getpid() not in pids
    for component in components:
        own = [event for event in ticks if event["component"] == component]
        assert len(own) == EVENTS_PER_PROCESS
        assert {event["data"]["index"] for event in own} == set(range(EVENTS_PER_PROCESS))
        assert {event["trace"] for event in own} == {f"trace-{component}"}
        assert [event for event in events if event["event"] == "component.start" and event["component"] == component]
