"""共通トレースログ(Shared-Logging/trace_log.py)の内容を検証するエンドツーエンドテスト.

流れ:
  1. ツールを呼ぶ直前にログファイルのサイズを記録する
  2. ツールを呼ぶ
  3. 増えた分の行だけを JSON Lines として読み、その呼び出しの trace に属するイベントを検証する

ログは MCP サーバー(子プロセス)と Web サービス(uvicorn) からも同じ 1 ファイルへ追記されるので、
期待するイベントが揃うまで少しポーリングし、検証対象は trace ID で絞り込む
(全体テスト実行で他モジュールの行が混ざっても壊れないようにするため)。
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest

from conftest import InventoryMCP, fetch_items

#: このディレクトリのテストに登場するモジュール名 (ログの component)
MCP_COMPONENT = "inventory-mcp-server"
WEB_COMPONENT = "inventory-web-service"

#: ツール呼び出し 1 回で揃うはずのイベント ("a|b" はどちらか一方でよい)
SUCCESS_EVENTS = (
    "mcp.server.request",
    "mcp.server.response",
    "rest.request",
    "rest.response",
    "web.request",
    "web.response",
)

#: 別プロセスの書き込みを待つポーリング (0.05 秒 x 50 = 最大 2.5 秒)
POLL_INTERVAL = 0.05
POLL_ATTEMPTS = 50


# --- ログの読み取り -----------------------------------------------------


def log_file() -> Path:
    """テスト中のトレースログ (ルートの conftest.py が一時ファイルへ向けている)."""
    return Path(os.environ["MCP_LOG_FILE"])


def log_offset(path: Path) -> int:
    """いまのファイル末尾の位置 (これ以降に追記された行だけを後で読む)."""
    return path.stat().st_size if path.exists() else 0


def read_new_lines(path: Path, offset: int) -> list[str]:
    """offset バイト目以降に追記された「行として完結している」行を返す."""
    with path.open("rb") as stream:
        stream.seek(offset)
        text = stream.read().decode("utf-8", errors="replace")
    if not text.endswith("\n"):  # 書き込み途中の行は次のポーリングまで見送る
        text = text[: text.rfind("\n") + 1]
    return [line for line in text.split("\n") if line.strip()]


class Chain(NamedTuple):
    """ツール呼び出し 1 回分のログ (その呼び出しの trace と、増えた分の行/イベント)."""

    trace: str
    lines: list[str]
    events: list[dict[str, Any]]

    def pick(self, event: str, *, component: str | None = None) -> list[dict[str, Any]]:
        """同じ trace の指定イベントを取り出す (他テスト・他モジュールの行は除かれる)."""
        return [
            item
            for item in self.events
            if item["event"] == event
            and item["trace"] == self.trace
            and (component is None or item["component"] == component)
        ]

    def one(self, event: str, *, component: str | None = None) -> dict[str, Any]:
        matched = self.pick(event, component=component)
        assert len(matched) == 1, f"{event} は同じ trace に 1 件だけ記録されるはず: {matched}"
        return matched[0]


def wait_for(
    path: Path,
    offset: int,
    ready: Callable[[list[dict[str, Any]]], bool],
    *,
    what: str,
) -> tuple[list[str], list[dict[str, Any]]]:
    """ready が満たされるまで追記分を読み直す (揃わなければ失敗させる)."""
    events: list[dict[str, Any]] = []
    for _ in range(POLL_ATTEMPTS):
        lines = read_new_lines(path, offset)
        events = [json.loads(line) for line in lines]
        if ready(events):
            return lines, events
        time.sleep(POLL_INTERVAL)
    waited = POLL_ATTEMPTS * POLL_INTERVAL
    pytest.fail(f"{what} が {waited:.1f} 秒以内に記録されませんでした: {[item.get('event') for item in events]}")


def wait_for_tool_chain(path: Path, offset: int, tool: str, *, expected: Sequence[str] = SUCCESS_EVENTS) -> Chain:
    """ツール 1 回分のイベントが揃うまで待ち、その trace に絞った Chain を返す."""
    target = f"tools/call {tool}"

    def traces(events: list[dict[str, Any]]) -> list[str]:
        return [item["trace"] for item in events if item["event"] == "mcp.server.request" and item.get("target") == target]

    def ready(events: list[dict[str, Any]]) -> bool:
        found = traces(events)
        if not found:
            return False
        names = {item["event"] for item in events if item["trace"] == found[-1]}
        return all(any(alternative in names for alternative in item.split("|")) for item in expected)

    lines, events = wait_for(path, offset, ready, what=f"{target} のトレースログ")
    return Chain(traces(events)[-1], lines, events)


# --- イベントの中身を取り出す(data は 2000 文字超で切り詰められる) --------


def data_of(event: dict[str, Any]) -> dict[str, Any]:
    data = event.get("data")
    return data if isinstance(data, dict) else {}


def truncated_text(event: dict[str, Any]) -> str:
    """切り詰められた data の生テキスト (切り詰めなしなら空文字)."""
    data = data_of(event)
    return str(data.get("text", "")) if "_truncated" in data else ""


def status_of(event: dict[str, Any]) -> int | None:
    """data.status (切り詰められている場合は生テキストから読み取る)."""
    data = data_of(event)
    if "status" in data:
        return int(data["status"])
    matched = re.search(r'"status":\s*(\d+)', truncated_text(event))
    return int(matched.group(1)) if matched else None


def body_of(event: dict[str, Any]) -> Any:
    """data.body (切り詰められている場合は None)."""
    return data_of(event).get("body")


def is_error_result(event: dict[str, Any]) -> bool:
    """MCP の応答がエラー扱いだったか (切り詰められている場合は生テキストで判定)."""
    result = data_of(event).get("result")
    if isinstance(result, dict):
        return bool(result.get("isError"))
    return '"isError": true' in truncated_text(event)


# --- 成功するツール呼び出し ---------------------------------------------


def test_successful_tool_call_logs_mcp_rest_and_web_in_one_trace(
    mcp_client: InventoryMCP, rest_client: httpx.Client
) -> None:
    """1 回のツール呼び出しが MCP サーバー → REST → Web サービスまで同じ trace で記録される."""
    path = log_file()
    offset = log_offset(path)
    arguments = {"min_quantity": 10}

    result = mcp_client.call("search_inventory", arguments)

    chain = wait_for_tool_chain(path, offset, "search_inventory")

    # 1 行 1 JSON で、行の中に生の改行が混ざっていない
    assert chain.lines
    for line in chain.lines:
        assert "\n" not in line and "\r" not in line
        assert isinstance(json.loads(line), dict)

    # MCP サーバーが受けたリクエストと応答が対で記録されている
    request = chain.one("mcp.server.request", component=MCP_COMPONENT)
    response = chain.one("mcp.server.response", component=MCP_COMPONENT)
    assert request["target"] == "tools/call search_inventory"
    assert data_of(request)["arguments"] == arguments
    assert response["target"] == request["target"]
    assert response["span"] == request["span"]
    assert response["parent"] == request["parent"]
    assert response["elapsed_ms"] >= 0
    assert not is_error_result(response)

    # ラップ先 Web サービスへの HTTP 呼び出し
    rest_request = chain.one("rest.request", component=MCP_COMPONENT)
    rest_response = chain.one("rest.response", component=MCP_COMPONENT)
    assert rest_request["target"] == "GET /items"
    assert data_of(rest_request)["url"].endswith("/items")
    params = dict(data_of(rest_request)["params"])
    assert params["min_quantity"] == arguments["min_quantity"]
    assert rest_response["span"] == rest_request["span"]
    assert status_of(rest_response) == 200
    assert rest_response["elapsed_ms"] >= 0

    # Web サービス側も同じ trace で記録されている (trace が HTTP ヘッダで伝播している)
    web_request = chain.one("web.request", component=WEB_COMPONENT)
    web_response = chain.one("web.response", component=WEB_COMPONENT)
    assert web_request["target"] == rest_request["target"]
    assert status_of(web_response) == status_of(rest_response)
    assert web_response["elapsed_ms"] >= 0

    # parent の連鎖: mcp.server → rest → web
    assert rest_request["parent"] == request["span"]
    assert web_request["parent"] == rest_request["span"]
    assert web_response["span"] == web_request["span"]

    # 記録された応答は REST の実際の応答と一致する (期待値は算出する)
    oracle = rest_client.get("/items", params=params)
    assert oracle.status_code == status_of(rest_response)
    assert oracle.json()["total"] == result["total"]
    for event in (rest_response, web_response):
        body = body_of(event)
        if isinstance(body, dict):  # 2000 文字を超えていなければ本文も一致する
            assert body["total"] == result["total"]
            assert [item["id"] for item in body["items"]] == [item["id"] for item in result["items"]]


def test_write_tools_log_request_body_on_both_sides(
    mcp_client: InventoryMCP, rest_client: httpx.Client, all_items: list[dict[str, Any]]
) -> None:
    """在庫の増減で送ったボディが rest.request と web.request の両方に載る (増減は元に戻す)."""
    path = log_file()
    target_item = min(all_items, key=lambda item: item["product_id"])
    arguments = {
        "product_id": target_item["product_id"],
        "product_name": target_item["product_name"],
        "delta": 1,
        "reason": "トレースログ検証",
        "note": "テストで +1 して、テスト内で -1 して戻す",
    }

    offset = log_offset(path)
    adjusted = mcp_client.call("adjust_stock", arguments)
    try:
        assert adjusted["quantity_after"] == target_item["quantity"] + 1

        chain = wait_for_tool_chain(path, offset, "adjust_stock")

        rest_request = chain.one("rest.request", component=MCP_COMPONENT)
        web_request = chain.one("web.request", component=WEB_COMPONENT)
        sent = data_of(rest_request)["json"]
        assert rest_request["target"] == "POST /movements"
        assert sent["product_id"] == arguments["product_id"]
        assert sent["product_name"] == arguments["product_name"]
        assert sent["delta"] == arguments["delta"]
        assert sent["reason"] == arguments["reason"]
        assert sent["note"] == arguments["note"]
        # Web サービス側にも同じボディが記録されている
        assert web_request["parent"] == rest_request["span"]
        assert body_of(web_request) == sent

        rest_response = chain.one("rest.response", component=MCP_COMPONENT)
        web_response = chain.one("web.response", component=WEB_COMPONENT)
        assert status_of(rest_response) == status_of(web_response) == 201
        body = body_of(rest_response)
        if isinstance(body, dict):
            assert body["id"] == adjusted["id"]
            assert body["quantity_after"] == adjusted["quantity_after"]
    finally:
        restore_offset = log_offset(path)
        mcp_client.call("adjust_stock", {**arguments, "delta": -1, "note": "テストの後片付け"})

    # 後片付けの増減もログに残り、在庫数は元に戻っている
    restored = wait_for_tool_chain(path, restore_offset, "adjust_stock")
    restore_request = restored.one("rest.request", component=MCP_COMPONENT)
    assert data_of(restore_request)["json"]["delta"] == -1
    assert restored.one("web.request", component=WEB_COMPONENT)["parent"] == restore_request["span"]
    assert body_of(restored.one("web.request", component=WEB_COMPONENT)) == data_of(restore_request)["json"]
    current = fetch_items(rest_client, product_id=target_item["product_id"])
    assert [item["quantity"] for item in current] == [target_item["quantity"]]


# --- 失敗するツール呼び出し ---------------------------------------------


def test_failed_tool_call_logs_rest_error_with_web_404_in_same_trace(
    mcp_client: InventoryMCP, rest_client: httpx.Client, all_items: list[dict[str, Any]]
) -> None:
    """存在しない ID の取得は rest.error になり、同じ trace に Web サービスの 404 も並ぶ."""
    path = log_file()
    missing_id = max(item["id"] for item in all_items) + 10_000
    assert rest_client.get(f"/items/{missing_id}").status_code == 404

    offset = log_offset(path)
    with pytest.raises(RuntimeError):
        mcp_client.call("get_inventory_item", {"item_id": missing_id})

    chain = wait_for_tool_chain(
        path,
        offset,
        "get_inventory_item",
        expected=(
            "mcp.server.request",
            "mcp.server.response|mcp.server.error",
            "rest.request",
            "rest.error",
            "web.request",
            "web.response",
        ),
    )

    rest_request = chain.one("rest.request", component=MCP_COMPONENT)
    rest_error = chain.one("rest.error", component=MCP_COMPONENT)
    assert rest_request["target"] == f"GET /items/{missing_id}"
    assert rest_error["span"] == rest_request["span"]
    assert "API エラー (404)" in rest_error["summary"]
    assert rest_error["elapsed_ms"] >= 0
    assert not chain.pick("rest.response", component=MCP_COMPONENT)

    # MCP サーバー側も応答 (もしくはエラー) を記録している
    finished = chain.pick("mcp.server.response", component=MCP_COMPONENT) + chain.pick(
        "mcp.server.error", component=MCP_COMPONENT
    )
    assert len(finished) == 1
    assert finished[0]["span"] == chain.one("mcp.server.request", component=MCP_COMPONENT)["span"]
    if finished[0]["event"] == "mcp.server.response":
        assert is_error_result(finished[0])

    # 同じ trace で Web サービス側の 404 が並ぶ
    web_request = chain.one("web.request", component=WEB_COMPONENT)
    web_response = chain.one("web.response", component=WEB_COMPONENT)
    assert web_request["parent"] == rest_request["span"]
    assert status_of(web_response) == 404
    detail = body_of(web_response)
    if isinstance(detail, dict):  # Web サービスが返した detail がそのまま例外メッセージになる
        assert detail["detail"] in rest_error["summary"]


def test_validation_error_logs_mcp_server_events_without_rest(mcp_client: InventoryMCP) -> None:
    """サーバー内で弾かれる呼び出しは mcp.server.* だけが記録され、REST には出ない."""
    path = log_file()
    offset = log_offset(path)

    with pytest.raises(RuntimeError):
        mcp_client.call("search_inventory", {"min_quantity": -1})

    chain = wait_for_tool_chain(
        path,
        offset,
        "search_inventory",
        expected=("mcp.server.request", "mcp.server.response|mcp.server.error"),
    )

    request = chain.one("mcp.server.request", component=MCP_COMPONENT)
    assert request["target"] == "tools/call search_inventory"
    assert data_of(request)["arguments"] == {"min_quantity": -1}

    finished = chain.pick("mcp.server.response") + chain.pick("mcp.server.error")
    assert len(finished) == 1
    assert finished[0]["span"] == request["span"]
    if finished[0]["event"] == "mcp.server.response":
        assert is_error_result(finished[0])

    # REST までは到達していない (この trace に rest / web のイベントが無い)
    for event in ("rest.request", "rest.response", "rest.error", "web.request", "web.response"):
        assert not chain.pick(event), f"{event} が記録されている: {chain.pick(event)}"

    # 改行を含むエラーメッセージでも 1 行に収まっている
    for line in chain.lines:
        assert "\n" not in line and "\r" not in line
        json.loads(line)


# --- 1 ファイルに全モジュールが集まること -------------------------------


def test_component_start_is_logged_for_mcp_server_and_web_service(
    mcp_client: InventoryMCP, inventory_api: str
) -> None:
    """MCP サーバーと Web サービスの両方が同じ 1 ファイルに起動イベントを書いている."""
    path = log_file()

    def ready(events: list[dict[str, Any]]) -> bool:
        started = {item["component"] for item in events if item["event"] == "component.start"}
        return {MCP_COMPONENT, WEB_COMPONENT} <= started

    _, events = wait_for(path, 0, ready, what="component.start")

    starts = [item for item in events if item["event"] == "component.start"]
    components = {item["component"] for item in starts}
    assert {MCP_COMPONENT, WEB_COMPONENT} <= components
    assert len(components) >= 2, "1 つのログファイルに複数モジュールが集まっていること"
    for start in starts:
        assert data_of(start)["log_file"] == str(path)

    # MCP サーバーはラップ先の URL も起動時に記録している
    servers = [item for item in starts if item["component"] == MCP_COMPONENT]
    assert [item for item in servers if data_of(item).get("api_base_url") == inventory_api]


def test_every_log_line_is_a_single_json_object(mcp_client: InventoryMCP) -> None:
    """ログファイル全体が JSON Lines になっている (行の中に生の改行が無い)."""
    path = log_file()
    lines = read_new_lines(path, 0)

    assert lines
    for line in lines:
        event = json.loads(line)
        assert isinstance(event, dict)
        assert {"ts", "component", "event", "trace", "span", "pid"} <= set(event)
