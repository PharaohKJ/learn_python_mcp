"""MCP-Application の通しテスト(LLM だけモック、それ以外は本物).

  [偽 LLM] --function calling--> LLMAgent -> ToolRouter -> MCP-Client x2
      -> Product-MCP-Server / Inventory-MCP-Server (子プロセス)
      -> Product-Web-Service / Inventory-Web-Service (uvicorn, 一時 SQLite)

「LLM が選んだツールが、正しい MCP サーバー経由で本物の Web サービスに届くか」を確認する。
LLM API だけは httpx.MockTransport で差し替えるので、API キーもネットワークも不要。
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import FakeLLM, openai_text, openai_tool_call

import servers
from llm_agent import LLMAgent, LLMConfig
from mcp_client import ServerSpec
from sync_client import SyncMCPSession
from tool_router import ToolRouter

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
STARTUP_TIMEOUT = 40.0
OPENAI = LLMConfig(provider="openai", model="gpt-test", api_key="sk-test", base_url="https://llm.test/v1")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_health(base_url: str, process: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Web サービスが終了しました (exit={process.returncode})")
        try:
            if httpx.get(f"{base_url}/health", timeout=2.0).status_code == 200:
                return
        except httpx.HTTPError as exc:
            last_error = exc
        time.sleep(0.2)
    raise RuntimeError(f"Web サービス ({base_url}) が起動しませんでした: {last_error}")


def _start_service(app_dir: str, module: str, db_variable: str, db_name: str, tmp_dir: Path) -> tuple[str, subprocess.Popen[bytes]]:
    """一時 SQLite を使う Web サービスを起動し、サンプルデータを投入する."""
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = {**os.environ, db_variable: f"sqlite:///{tmp_dir / db_name}"}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            module,
            "--app-dir",
            str(PROJECT_ROOT / app_dir),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    _wait_for_health(base_url, process)
    seeded = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / app_dir / "seed_data.py"), "--reset"],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert seeded.returncode == 0, f"{app_dir} のサンプルデータ投入に失敗しました: {seeded.stderr}"
    return base_url, process


@pytest.fixture(scope="module")
def web_services() -> Iterator[dict[str, str]]:
    """商品カタログと在庫管理の Web サービスを一時 DB で起動する."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="mcp-application-tests-"))
    processes: list[subprocess.Popen[bytes]] = []
    try:
        product_url, product_process = _start_service(
            "Product-Web-Service", "product_app.main:app", "CATALOG_DATABASE_URL", "catalog.db", tmp_dir
        )
        processes.append(product_process)
        inventory_url, inventory_process = _start_service(
            "Inventory-Web-Service", "inventory_app.main:app", "INVENTORY_DATABASE_URL", "inventory.db", tmp_dir
        )
        processes.append(inventory_process)
        yield {"product": product_url, "inventory": inventory_url}
    finally:
        for process in processes:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        shutil.rmtree(tmp_dir, ignore_errors=True)


@pytest.fixture(scope="module")
def mcp_session(web_services: dict[str, str]) -> Iterator[SyncMCPSession]:
    """Application と同じ設定で 2 台の MCP サーバーへ接続する."""
    specs = servers.build_specs(api_base_urls=web_services)
    with SyncMCPSession(specs, start_timeout=STARTUP_TIMEOUT) as session:
        yield session


@pytest.fixture(scope="module")
def live_router(mcp_session: SyncMCPSession) -> ToolRouter:
    return ToolRouter(mcp_session.clients)


@pytest.fixture(scope="module")
def rest_clients(web_services: dict[str, str]) -> Iterator[dict[str, httpx.Client]]:
    """期待値を作るために REST API を直接叩くクライアント."""
    with httpx.Client(base_url=web_services["product"], timeout=10.0) as product:
        with httpx.Client(base_url=web_services["inventory"], timeout=10.0) as inventory:
            yield {"product": product, "inventory": inventory}


def ask(session: SyncMCPSession, router: ToolRouter, llm: FakeLLM, question: str) -> str:
    """MCP 接続を維持しているイベントループ上で LLMAgent を動かす."""
    agent = LLMAgent(router, OPENAI, verbose=False, transport=llm.transport)
    return session.run(agent.ask(question), timeout=60.0)


def tool_results(llm: FakeLLM, round_index: int = 1) -> list[Any]:
    """round_index 回目のリクエストに含まれるツール結果(JSON)を古い順に返す.

    会話履歴を積むので、後のリクエストには過去のツール結果も含まれる点に注意。
    """
    return [
        json.loads(message["content"])
        for message in llm.requests[round_index]["messages"]
        if message.get("role") == "tool"
    ]


# --- 接続の確認 ---


def test_router_exposes_tools_of_both_servers(live_router: ToolRouter) -> None:
    assert live_router.server_names == ["product", "inventory"]
    assert len(live_router) == 22  # 商品カタログ 12 + 在庫管理 10
    names = [routed.qualified_name for routed in live_router.tools]
    assert "product__search_products" in names
    assert "inventory__adjust_stock" in names


def test_health_check_of_both_servers(
    mcp_session: SyncMCPSession, live_router: ToolRouter, web_services: dict[str, str]
) -> None:
    product = mcp_session.run(live_router.call("product__health_check"))
    inventory = mcp_session.run(live_router.call("inventory__health_check"))

    assert product == {"api_base_url": web_services["product"], "status": "ok"}
    assert inventory == {"api_base_url": web_services["inventory"], "status": "ok"}


def test_unknown_qualified_name_is_rejected(mcp_session: SyncMCPSession, live_router: ToolRouter) -> None:
    with pytest.raises(KeyError):
        mcp_session.run(live_router.call("product__adjust_stock", {}))


# --- LLM がツールを選ぶ通しの確認 ---


def test_llm_searches_products_over_mcp(
    mcp_session: SyncMCPSession, live_router: ToolRouter, rest_clients: dict[str, httpx.Client]
) -> None:
    llm = FakeLLM(
        [
            openai_tool_call("product__search_products", {"min_price": 10000, "limit": 50}),
            openai_text("商品カタログから該当商品をご案内します。"),
        ]
    )

    answer = ask(mcp_session, live_router, llm, "1万円以上の商品が欲しい")

    assert answer == "商品カタログから該当商品をご案内します。"
    result = tool_results(llm)[0]
    expected = rest_clients["product"].get("/products", params={"min_price": 10000, "limit": 50}).json()
    assert result["total"] == expected["total"] >= 1
    assert all(item["price"] >= 10000 for item in result["items"])


def test_llm_searches_inventory_over_mcp(
    mcp_session: SyncMCPSession, live_router: ToolRouter, rest_clients: dict[str, httpx.Client]
) -> None:
    llm = FakeLLM(
        [
            openai_tool_call("inventory__search_inventory", {"min_quantity": 10, "limit": 50}),
            openai_text("在庫管理サービスの結果です。"),
        ]
    )

    ask(mcp_session, live_router, llm, "在庫が10個以上ある製品を教えて")

    result = tool_results(llm)[0]
    expected = rest_clients["inventory"].get("/items", params={"min_quantity": 10, "limit": 50}).json()
    assert result["total"] == expected["total"] >= 1
    assert all(item["quantity"] >= 10 for item in result["items"])


def test_llm_uses_both_servers_in_one_conversation(
    mcp_session: SyncMCPSession, live_router: ToolRouter
) -> None:
    """1 回の依頼で商品カタログ → 在庫管理と続けてツールを呼べる."""
    llm = FakeLLM(
        [
            openai_tool_call("product__search_products", {"keyword": "マウス"}, call_id="c1"),
            openai_tool_call("inventory__search_inventory", {"product_name": "マウス"}, call_id="c2"),
            openai_text("商品カタログと在庫管理の両方を確認しました。"),
        ]
    )

    answer = ask(mcp_session, live_router, llm, "マウスの値段と在庫を教えて")

    assert "両方" in answer
    catalog = tool_results(llm, 1)[0]
    inventory = tool_results(llm, 2)[-1]
    assert all("price" in item for item in catalog["items"])
    assert all("quantity" in item for item in inventory["items"])
    assert catalog["total"] >= 1
    assert inventory["total"] >= 1


def test_llm_adjusts_stock_and_change_is_persisted(
    mcp_session: SyncMCPSession, live_router: ToolRouter, rest_clients: dict[str, httpx.Client]
) -> None:
    item = rest_clients["inventory"].get("/items", params={"limit": 1}).json()["items"][0]
    before = item["quantity"]
    llm = FakeLLM(
        [
            openai_tool_call(
                "inventory__adjust_stock",
                {
                    "product_id": item["product_id"],
                    "product_name": item["product_name"],
                    "delta": 7,
                    "reason": "入荷",
                },
            ),
            openai_text("7 個入庫しました。"),
        ]
    )

    ask(mcp_session, live_router, llm, f"{item['product_name']}を7個入庫して")

    movement = tool_results(llm)[0]
    assert movement["delta"] == 7
    assert movement["quantity_after"] == before + 7
    after = rest_clients["inventory"].get(f"/items/{item['id']}").json()
    assert after["quantity"] == before + 7


def test_tool_error_from_real_service_is_returned_to_llm(
    mcp_session: SyncMCPSession, live_router: ToolRouter, rest_clients: dict[str, httpx.Client]
) -> None:
    """在庫不足のような業務エラーは LLM に伝えられ、データは変化しない."""
    item = rest_clients["inventory"].get("/items", params={"limit": 1}).json()["items"][0]
    llm = FakeLLM(
        [
            openai_tool_call(
                "inventory__adjust_stock",
                {
                    "product_id": item["product_id"],
                    "product_name": item["product_name"],
                    "delta": -(item["quantity"] + 1000),
                },
            ),
            openai_text("在庫が足りないため出庫できませんでした。"),
        ]
    )

    answer = ask(mcp_session, live_router, llm, "大量に出庫して")

    assert "error" in tool_results(llm)[0]
    assert "在庫" in tool_results(llm)[0]["error"]
    assert "できませんでした" in answer
    unchanged = rest_clients["inventory"].get(f"/items/{item['id']}").json()
    assert unchanged["quantity"] == item["quantity"]


def test_llm_can_search_movements_by_date(
    mcp_session: SyncMCPSession, live_router: ToolRouter, rest_clients: dict[str, httpx.Client]
) -> None:
    today = rest_clients["inventory"].get("/movements", params={"limit": 1}).json()["items"][0]["occurred_at"][:10]
    llm = FakeLLM(
        [
            openai_tool_call("inventory__search_stock_movements", {"date_from": today, "date_to": today}),
            openai_text("その日の変動履歴です。"),
        ]
    )

    ask(mcp_session, live_router, llm, f"{today} の在庫変動を教えて")

    result = tool_results(llm)[0]
    assert result["total"] >= 1
    assert all(movement["occurred_at"][:10] == today for movement in result["items"])


def test_conversation_across_servers_keeps_history(
    mcp_session: SyncMCPSession, live_router: ToolRouter
) -> None:
    llm = FakeLLM(
        [
            openai_tool_call("product__catalog_stats", {}, call_id="c1"),
            openai_text("商品は登録済みです。"),
            openai_tool_call("inventory__inventory_stats", {}, call_id="c2"),
            openai_text("在庫も登録済みです。"),
        ]
    )
    agent = LLMAgent(live_router, OPENAI, verbose=False, transport=llm.transport)

    first = mcp_session.run(agent.ask("商品は何件ある？"), timeout=60.0)
    second = mcp_session.run(agent.ask("在庫はどう？"), timeout=60.0)

    assert first == "商品は登録済みです。"
    assert second == "在庫も登録済みです。"
    assert tool_results(llm, 1)[0]["product_count"] >= 1  # 1 ターン目は商品カタログ
    assert tool_results(llm, 3)[-1]["item_count"] >= 1  # 2 ターン目は在庫管理
    # 4 回目のリクエストには最初の質問から続く履歴が入っている
    assert [m["role"] for m in llm.requests[3]["messages"][:4]] == ["system", "user", "assistant", "tool"]


def test_specs_used_by_application_point_to_running_services(web_services: dict[str, str]) -> None:
    specs: list[ServerSpec] = servers.build_specs(api_base_urls=web_services)

    assert specs[0].env["CATALOG_API_BASE_URL"] == web_services["product"]
    assert specs[1].env["INVENTORY_API_BASE_URL"] == web_services["inventory"]
