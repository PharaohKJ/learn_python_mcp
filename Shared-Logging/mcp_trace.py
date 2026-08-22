"""MCP サーバー側の受信リクエスト・応答をトレースログに記録するミドルウェア.

MCP Python SDK の `MCPServer(middleware=[...])` に渡すと、`tools/call` などの
受信リクエストを 1 か所で記録できる(ツール関数を 1 つも書き換えなくてよい)。

クライアント(MCP-Client)が `_meta` に載せた trace ID を引き継ぐので、
Application が発番した 1 依頼の ID がそのまま MCP サーバー側のログにも並ぶ。

使い方(MCP サーバーの server.py):
    import trace_log
    from mcp_trace import server_middleware

    trace_log.setup("product-mcp-server", api_base_url=API_BASE_URL)
    server = MCPServer(..., middleware=[server_middleware()])
"""

from __future__ import annotations

from typing import Any

import trace_log

# ログに記録しない受信メソッド(定期的な ping などでログが埋まるのを避ける)
IGNORED_METHODS = frozenset({"ping"})


def _summarize_result(result: Any) -> Any:
    """MCP の応答オブジェクトをログに載せられる形にする."""
    dump = getattr(result, "model_dump", None)
    if callable(dump):
        try:
            return dump(mode="json", exclude_none=True)
        except TypeError:  # pydantic 以外の model_dump
            return dump()
    return result


def server_middleware() -> Any:
    """`MCPServer(middleware=[...])` に渡すログ用ミドルウェアを作る."""

    async def trace_middleware(ctx: Any, call_next: Any) -> Any:
        if ctx.method in IGNORED_METHODS:
            return await call_next(ctx)

        trace_log.adopt_meta(ctx.meta)
        params: dict[str, Any] = dict(ctx.params or {})
        tool = params.get("name") if ctx.method == "tools/call" else None
        target = f"{ctx.method} {tool}".strip() if tool else ctx.method
        data: dict[str, Any] = {"request_id": ctx.request_id}
        if tool:
            data["arguments"] = params.get("arguments")
        elif params:
            data["params"] = params

        with trace_log.span("mcp.server", target=target, data=data) as span:
            result = await call_next(ctx)
            span.finish(data={"result": _summarize_result(result)})
            return result

    return trace_middleware
