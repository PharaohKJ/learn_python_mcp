"""FastAPI 用ミドルウェア(`fastapi_trace.install`)の単体テスト.

`TestClient` は uvicorn を起動せずアプリを直接呼ぶので、外部プロセスは使わない。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel
from starlette.responses import PlainTextResponse

import fastapi_trace
import trace_log
from trace_helpers import TraceLog

COMPONENT = "test-web-service"

ITEMS = [
    {"id": 1, "name": "ペン", "price": 120},
    {"id": 2, "name": "ノート", "price": 300},
]


class ItemIn(BaseModel):
    """POST /items のリクエストボディ."""

    name: str
    price: int


def _build_app() -> FastAPI:
    app = FastAPI(title="trace-test")

    @app.get("/items")
    async def list_items(keyword: str = "") -> dict:
        found = [item for item in ITEMS if keyword in item["name"]]
        return {"total": len(found), "items": found, "keyword": keyword}

    @app.post("/items", status_code=201)
    async def create_item(item: ItemIn, request: Request) -> dict:
        # ミドルウェアがボディを消費していないことをエンドポイント側からも確かめる
        raw = await request.json()
        return {"created": item.model_dump(), "raw": raw}

    @app.get("/items/{item_id}")
    async def get_item(item_id: int) -> dict:
        found = next((item for item in ITEMS if item["id"] == item_id), None)
        if found is None:
            raise HTTPException(status_code=404, detail=f"item {item_id} が見つかりません")
        return found

    @app.get("/plain")
    async def plain() -> PlainTextResponse:
        return PlainTextResponse("ただのテキスト")

    return app


@pytest.fixture
def web(tmp_path: Path) -> Iterator[tuple[TestClient, TraceLog]]:
    """トレースログを仕込んだテスト用アプリと、その出力を読むヘルパー."""
    log_file = tmp_path / "logs" / "web.log"
    app = _build_app()
    fastapi_trace.install(app, COMPONENT, log_file=str(log_file), port=8000)

    assert trace_log.log_path() == log_file
    with TestClient(app) as client:
        yield client, TraceLog(log_file)


# --- 記録される内容 -----------------------------------------------------


def test_install_writes_component_start(web: tuple[TestClient, TraceLog]) -> None:
    _, log = web

    start = log.one("component.start")

    assert start["component"] == COMPONENT
    assert start["data"] == {"log_file": str(log.path), "port": 8000}


def test_get_with_query_is_logged(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web

    response = client.get("/items", params={"keyword": "ペン"})

    assert response.status_code == 200
    assert log.event_names() == ["component.start", "web.request", "web.response"]
    request_event = log.one("web.request")
    response_event = log.one("web.response")
    assert request_event["target"] == response_event["target"] == "GET /items"
    assert request_event["component"] == COMPONENT
    assert request_event["data"]["query"] == "keyword=%E3%83%9A%E3%83%B3"
    assert request_event["data"]["client"].startswith("testclient:")
    assert "body" not in request_event["data"], "GET はボディを読まない"
    assert response_event["data"]["status"] == 200
    assert response_event["summary"] == "200"
    assert response_event["data"]["body"] == {"total": 1, "items": [ITEMS[0]], "keyword": "ペン"}
    assert response_event["elapsed_ms"] >= 0
    assert request_event["span"] == response_event["span"] != ""


def test_get_without_query_has_no_query_field(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web

    client.get("/items")

    assert "query" not in log.one("web.request")["data"]


def test_post_body_is_logged_and_still_readable_by_endpoint(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web
    payload = {"name": "消しゴム", "price": 80}

    response = client.post("/items", json=payload)

    assert response.status_code == 201
    # ミドルウェアが await request.body() してもエンドポイントが同じボディを読める
    assert response.json() == {"created": payload, "raw": payload}
    request_event = log.one("web.request")
    assert request_event["target"] == "POST /items"
    assert request_event["data"]["body"] == payload
    response_event = log.one("web.response")
    assert response_event["data"]["status"] == 201
    assert response_event["data"]["body"] == {"created": payload, "raw": payload}


def test_post_with_empty_body_is_logged_as_422(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web

    response = client.post("/items", content=b"", headers={"content-type": "application/json"})

    assert response.status_code == 422
    assert "body" not in log.one("web.request")["data"], "空ボディは載せない"
    assert log.one("web.response")["data"]["status"] == 422


def test_validation_error_is_logged_with_status(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web

    response = client.post("/items", json={"name": "値段なし"})

    assert response.status_code == 422
    assert log.one("web.request")["data"]["body"] == {"name": "値段なし"}
    response_event = log.one("web.response")
    assert response_event["summary"] == "422"
    assert response_event["data"]["status"] == 422
    assert "detail" in response_event["data"]["body"]


def test_not_found_is_logged_with_status(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web

    response = client.get("/items/999")

    assert response.status_code == 404
    assert log.event_names() == ["component.start", "web.request", "web.response"]
    response_event = log.one("web.response")
    assert response_event["target"] == "GET /items/999"
    assert response_event["summary"] == "404"
    assert response_event["data"]["status"] == 404
    assert response_event["data"]["body"] == {"detail": "item 999 が見つかりません"}


def test_plain_text_response_body_is_not_logged(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web

    response = client.get("/plain")

    assert response.status_code == 200
    assert response.text == "ただのテキスト", "本文はそのまま返る"
    response_event = log.one("web.response")
    assert response_event["data"] == {"status": 200}, "text/plain は本文を載せず status だけ"


# --- trace の引き継ぎ ---------------------------------------------------


def test_incoming_trace_headers_are_adopted(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web

    response = client.get(
        "/items",
        headers={trace_log.TRACE_HEADER: "trace-from-upstream", trace_log.PARENT_SPAN_HEADER: "aabbccdd"},
    )

    assert response.headers[trace_log.TRACE_HEADER] == "trace-from-upstream"
    for event in (log.one("web.request"), log.one("web.response")):
        assert event["trace"] == "trace-from-upstream"
        assert event["parent"] == "aabbccdd", "受け取った span が親になる"


def test_incoming_trace_headers_are_case_insensitive(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web

    client.get("/items", headers={"x-trace-id": "lower-case-trace", "x-parent-span-id": "11223344"})

    request_event = log.one("web.request")
    assert request_event["trace"] == "lower-case-trace"
    assert request_event["parent"] == "11223344"


def test_trace_is_generated_when_no_header(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web

    response = client.get("/items")

    trace = log.one("web.request")["trace"]
    assert len(trace) == 16
    assert response.headers[trace_log.TRACE_HEADER] == trace
    assert log.one("web.request")["parent"] == ""


def test_each_request_gets_its_own_trace(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web

    first = client.get("/items").headers[trace_log.TRACE_HEADER]
    second = client.post("/items", json={"name": "ペン", "price": 120}).headers[trace_log.TRACE_HEADER]

    assert first != second
    traces = [event["trace"] for event in log.events("web.request")]
    assert traces == [first, second]
    spans = [event["span"] for event in log.events("web.request")]
    assert len(set(spans)) == 2


def test_response_header_is_added_to_plain_text_too(web: tuple[TestClient, TraceLog]) -> None:
    client, log = web

    response = client.get("/plain")

    assert response.headers[trace_log.TRACE_HEADER] == log.one("web.response")["trace"]
