"""FastAPI(Web サービス)側のリクエスト・レスポンスをトレースログに記録するミドルウェア.

Web サービス側では「誰に何を聞かれて、何を返したか」を記録する。
上流(MCP サーバー)が付けた `X-Trace-Id` / `X-Parent-Span-Id` ヘッダを引き継ぐので、
同じ trace で「LLM → MCP ツール → REST → この Web サービス」まで一直線に追える。

使い方(Web サービスの main.py):
    import trace_log
    from fastapi_trace import install

    app = FastAPI(...)
    install(app, "product-web-service")
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

import trace_log

# レスポンス本文をログに載せる content-type(HTML の OpenAPI 画面などは載せない)
LOGGED_CONTENT_TYPES = ("application/json",)
BODY_LOG_LIMIT = 4000


def _decode(raw: bytes) -> Any:
    """リクエスト/レスポンス本文をログに載せられる形にする."""
    if not raw:
        return None
    text = raw[:BODY_LOG_LIMIT].decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except ValueError:
        return text


def install(
    app: FastAPI,
    component: str,
    *,
    log_file: str | None = None,
    **start_fields: Any,
) -> None:
    """トレースログを設定し、HTTP ミドルウェアを登録する."""
    trace_log.setup(component, path=log_file, **start_fields)

    @app.middleware("http")
    async def trace_requests(  # pyright: ignore[reportUnusedFunction]
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        trace_log.adopt_headers(request.headers)

        body = None
        if request.method in {"POST", "PUT", "PATCH"}:
            body = _decode(await request.body())

        target = f"{request.method} {request.url.path}"
        data: dict[str, Any] = {}
        if request.url.query:
            data["query"] = request.url.query
        if body is not None:
            data["body"] = body
        if request.client is not None:
            data["client"] = f"{request.client.host}:{request.client.port}"

        with trace_log.span("web", target=target, data=data or None) as span:
            response = await call_next(request)
            content_type = response.headers.get("content-type", "")
            if any(kind in content_type for kind in LOGGED_CONTENT_TYPES):
                raw = b"".join([chunk async for chunk in response.body_iterator])  # type: ignore[attr-defined]
                response = Response(
                    content=raw,
                    status_code=response.status_code,
                    headers=dict(response.headers),
                    media_type=response.media_type,
                )
                span.finish(summary=f"{response.status_code}", status=response.status_code, body=_decode(raw))
            else:
                span.finish(summary=f"{response.status_code}", status=response.status_code)
            response.headers[trace_log.TRACE_HEADER] = trace_log.current_trace()
            return response
