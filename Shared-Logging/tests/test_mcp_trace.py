"""MCP サーバー用ミドルウェア(`mcp_trace.server_middleware`)の単体テスト.

MCP SDK を起動せず、`method / params / meta / request_id` を持つ偽の ctx と偽の
`call_next` を直接渡して呼ぶ。非同期関数は `asyncio.run` で同期テストとして回す。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import mcp_trace
import trace_log
from trace_helpers import TraceLog

COMPONENT = "test-mcp-server"


class FakeContext:
    """MCP ミドルウェアが参照する属性だけを持つ受信リクエスト."""

    def __init__(
        self,
        method: str,
        *,
        params: dict[str, Any] | None = None,
        meta: dict[str, Any] | None = None,
        request_id: Any = "req-1",
    ) -> None:
        self.method = method
        self.params = params
        self.meta = meta
        self.request_id = request_id


class FakeResult:
    """`model_dump(mode="json", exclude_none=True)` に応える pydantic 風の応答."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.dump_calls: list[dict[str, Any]] = []

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        self.dump_calls.append(kwargs)
        return dict(self.payload)


class LegacyResult:
    """キーワード引数を受けない `model_dump` を持つ応答."""

    def model_dump(self) -> dict[str, Any]:
        return {"legacy": True}


def _call(ctx: FakeContext, result: Any = None, *, error: BaseException | None = None) -> Any:
    """ミドルウェアを 1 回通す(`call_next` は渡した結果を返すだけ)."""
    calls: list[FakeContext] = []

    async def call_next(received: FakeContext) -> Any:
        calls.append(received)
        if error is not None:
            raise error
        return result

    middleware = mcp_trace.server_middleware()
    try:
        return asyncio.run(middleware(ctx, call_next))
    finally:
        assert calls == [ctx], "call_next は受け取った ctx をそのまま 1 回呼ぶ"


@pytest.fixture
def mcp_log(tmp_path) -> TraceLog:  # noqa: ANN001
    """MCP サーバーとして setup 済みのログ."""
    log_file = tmp_path / "logs" / "mcp.log"
    assert trace_log.setup(COMPONENT, path=log_file) == log_file
    return TraceLog(log_file)


# --- tools/call ---------------------------------------------------------


def test_tools_call_is_logged_with_tool_name_and_arguments(mcp_log: TraceLog) -> None:
    ctx = FakeContext(
        "tools/call",
        params={"name": "search_products", "arguments": {"keyword": "ペン", "limit": 5}},
        request_id=42,
    )
    result = FakeResult({"total": 1})

    returned = _call(ctx, result)

    assert returned is result
    assert mcp_log.event_names() == ["component.start", "mcp.server.request", "mcp.server.response"]
    request_event = mcp_log.one("mcp.server.request")
    response_event = mcp_log.one("mcp.server.response")
    assert request_event["target"] == response_event["target"] == "tools/call search_products"
    assert request_event["component"] == COMPONENT
    assert request_event["data"] == {"request_id": 42, "arguments": {"keyword": "ペン", "limit": 5}}
    assert "params" not in request_event["data"], "tools/call では arguments だけを載せる"
    assert response_event["data"] == {"result": {"total": 1}}
    assert response_event["elapsed_ms"] >= 0
    assert request_event["span"] == response_event["span"] != ""
    assert request_event["trace"] == response_event["trace"] != ""


def test_tools_call_without_arguments(mcp_log: TraceLog) -> None:
    ctx = FakeContext("tools/call", params={"name": "health_check"})

    _call(ctx, {"status": "ok"})

    request_event = mcp_log.one("mcp.server.request")
    assert request_event["target"] == "tools/call health_check"
    assert request_event["data"] == {"request_id": "req-1", "arguments": None}


def test_secret_arguments_are_masked(mcp_log: TraceLog) -> None:
    ctx = FakeContext(
        "tools/call",
        params={"name": "login", "arguments": {"user": "taro", "password": "very-secret", "api_key": "sk-123"}},
    )

    _call(ctx, {"ok": True})

    arguments = mcp_log.one("mcp.server.request")["data"]["arguments"]
    assert arguments == {"user": "taro", "password": "***", "api_key": "***"}


# --- tools/call 以外 ----------------------------------------------------


def test_other_methods_log_params_as_is(mcp_log: TraceLog) -> None:
    ctx = FakeContext("tools/list", params={"cursor": "page-2"}, request_id=7)

    _call(ctx, {"tools": []})

    request_event = mcp_log.one("mcp.server.request")
    assert request_event["target"] == "tools/list"
    assert request_event["data"] == {"request_id": 7, "params": {"cursor": "page-2"}}


def test_method_without_params(mcp_log: TraceLog) -> None:
    ctx = FakeContext("resources/list", params=None)

    _call(ctx, {"resources": []})

    assert mcp_log.one("mcp.server.request")["data"] == {"request_id": "req-1"}


def test_ping_is_not_logged(mcp_log: TraceLog) -> None:
    assert mcp_trace.IGNORED_METHODS == frozenset({"ping"})

    returned = _call(FakeContext("ping"), {"pong": True})

    assert returned == {"pong": True}
    assert mcp_log.event_names() == ["component.start"], "ping は素通しでログしない"


# --- trace の引き継ぎ ---------------------------------------------------


def test_trace_is_adopted_from_meta(mcp_log: TraceLog) -> None:
    ctx = FakeContext(
        "tools/call",
        params={"name": "get_product", "arguments": {"product_id": 1}},
        meta={trace_log.TRACE_META_KEY: "trace-from-client", trace_log.PARENT_SPAN_META_KEY: "deadbeef"},
    )

    _call(ctx, {"id": 1})

    for event in (mcp_log.one("mcp.server.request"), mcp_log.one("mcp.server.response")):
        assert event["trace"] == "trace-from-client"
        assert event["parent"] == "deadbeef", "クライアントの span が親になる"


def test_trace_is_generated_without_meta(mcp_log: TraceLog) -> None:
    _call(FakeContext("tools/list"), {"tools": []})

    request_event = mcp_log.one("mcp.server.request")
    assert len(request_event["trace"]) == 16
    assert request_event["parent"] == ""


def test_meta_without_parent_span(mcp_log: TraceLog) -> None:
    ctx = FakeContext("tools/list", meta={trace_log.TRACE_META_KEY: "only-trace"})

    _call(ctx, {"tools": []})

    request_event = mcp_log.one("mcp.server.request")
    assert request_event["trace"] == "only-trace"
    assert request_event["parent"] == ""


def test_each_request_gets_its_own_span(mcp_log: TraceLog) -> None:
    _call(FakeContext("tools/list"), {"tools": []})
    _call(FakeContext("tools/list"), {"tools": []})

    spans = [event["span"] for event in mcp_log.events("mcp.server.request")]
    assert len(spans) == 2
    assert len(set(spans)) == 2


# --- 応答と例外 ---------------------------------------------------------


def test_pydantic_result_is_dumped_as_json(mcp_log: TraceLog) -> None:
    result = FakeResult({"content": [{"type": "text", "text": "こんにちは"}], "isError": False})

    _call(FakeContext("tools/call", params={"name": "greet"}), result)

    assert result.dump_calls == [{"mode": "json", "exclude_none": True}]
    assert mcp_log.one("mcp.server.response")["data"] == {
        "result": {"content": [{"type": "text", "text": "こんにちは"}], "isError": False}
    }


def test_legacy_model_dump_is_called_without_arguments(mcp_log: TraceLog) -> None:
    _call(FakeContext("tools/call", params={"name": "greet"}), LegacyResult())

    assert mcp_log.one("mcp.server.response")["data"] == {"result": {"legacy": True}}


def test_plain_result_is_logged_as_is(mcp_log: TraceLog) -> None:
    _call(FakeContext("tools/list"), {"tools": ["a", "b"]})

    assert mcp_log.one("mcp.server.response")["data"] == {"result": {"tools": ["a", "b"]}}


def test_error_from_call_next_is_logged_and_reraised(mcp_log: TraceLog) -> None:
    ctx = FakeContext("tools/call", params={"name": "delete_product", "arguments": {"product_id": 9}})

    with pytest.raises(RuntimeError, match="API 404"):
        _call(ctx, error=RuntimeError("API 404"))

    assert mcp_log.event_names() == ["component.start", "mcp.server.request", "mcp.server.error"]
    error = mcp_log.one("mcp.server.error")
    assert error["summary"] == "RuntimeError: API 404"
    assert error["target"] == "tools/call delete_product"
    assert error["elapsed_ms"] >= 0
    assert mcp_log.events("mcp.server.response") == []


def test_middleware_can_be_reused_for_many_requests(mcp_log: TraceLog) -> None:
    """`server_middleware()` は 1 回作れば何度でも使える(状態を持たない)."""
    middleware = mcp_trace.server_middleware()

    async def call_next(ctx: FakeContext) -> dict[str, Any]:
        return {"method": ctx.method}

    async def scenario() -> None:
        for method in ("tools/list", "ping", "resources/list"):
            await middleware(FakeContext(method), call_next)

    asyncio.run(scenario())

    assert mcp_log.event_names() == [
        "component.start",
        "mcp.server.request",
        "mcp.server.response",
        "mcp.server.request",
        "mcp.server.response",
    ]
    targets = [event["target"] for event in mcp_log.events("mcp.server.request")]
    assert targets == ["tools/list", "resources/list"]
