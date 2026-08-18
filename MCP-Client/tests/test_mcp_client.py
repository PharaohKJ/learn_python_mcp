"""汎用 MCP クライアント(mcp_client / sync_client)のテスト.

Web サービスは起動せず、「2 台の MCP サーバーへ同時に接続してツール一覧を取得できるか」
「呼び出しが正しいサーバーへ振り分けられるか」「失敗時に分かりやすい例外になるか」を確認する。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from conftest import INVENTORY_SERVER, PRODUCT_SERVER

import mcp_client
from mcp_client import PROJECT_ROOT, ServerSpec, ToolInfo, connect_all
from sync_client import SyncMCPSession

# --- ServerSpec の単体テスト(サーバー起動なし) ---


def test_display_name_falls_back_to_name() -> None:
    assert ServerSpec(name="product", script=PRODUCT_SERVER).display_name == "product"
    assert ServerSpec(name="product", script=PRODUCT_SERVER, title="商品カタログ").display_name == "商品カタログ"


def test_relative_script_is_resolved_from_project_root() -> None:
    spec = ServerSpec(name="product", script=Path("Product-MCP-Server/server.py"))

    assert spec.resolved_script() == PROJECT_ROOT / "Product-MCP-Server" / "server.py"
    assert spec.resolved_script().is_file()


def test_server_parameters_include_extra_env_and_current_environment() -> None:
    spec = ServerSpec(name="inventory", script=INVENTORY_SERVER, env={"INVENTORY_API_BASE_URL": "http://x"})

    params = spec.server_parameters()

    assert params.args == [str(INVENTORY_SERVER)]
    assert params.env is not None
    assert params.env["INVENTORY_API_BASE_URL"] == "http://x"
    assert "PATH" in params.env  # 現在の環境変数を引き継いでいる


def test_missing_script_raises_file_not_found() -> None:
    spec = ServerSpec(name="ghost", script=Path("No-Such-Server/server.py"))

    with pytest.raises(FileNotFoundError) as excinfo:
        spec.server_parameters()

    assert "No-Such-Server" in str(excinfo.value)


def test_connect_all_rejects_duplicate_server_names() -> None:
    duplicated = [
        ServerSpec(name="product", script=PRODUCT_SERVER),
        ServerSpec(name="product", script=INVENTORY_SERVER),
    ]

    async def run() -> None:
        async with connect_all(duplicated):
            pass

    with pytest.raises(ValueError) as excinfo:
        asyncio.run(run())

    assert "重複" in str(excinfo.value)


def test_tool_info_defaults() -> None:
    tool = ToolInfo(name="search_products", description="検索する")

    assert tool.input_schema == {}
    assert tool.title == ""


# --- 2 台の MCP サーバーへ接続した状態のテスト ---


def test_connects_to_two_servers(session: SyncMCPSession) -> None:
    assert [client.name for client in session.clients] == ["product", "inventory"]
    assert [client.display_name for client in session.clients] == ["商品カタログ", "在庫管理"]


def test_each_client_lists_its_own_tools(session: SyncMCPSession) -> None:
    product = session.client("product")
    inventory = session.client("inventory")

    assert "search_products" in product.tool_names
    assert "search_inventory" not in product.tool_names
    assert "search_inventory" in inventory.tool_names
    assert "adjust_stock" in inventory.tool_names
    assert "search_products" not in inventory.tool_names
    assert len(product.tools) == 12
    assert len(inventory.tools) == 10


def test_tool_metadata_is_available(session: SyncMCPSession) -> None:
    tool = session.client("inventory").find_tool("search_inventory")

    assert tool is not None
    assert "min_quantity" in tool.input_schema["properties"]
    assert "以上" in tool.description
    assert tool.title


def test_server_instructions_are_kept(session: SyncMCPSession) -> None:
    assert "在庫" in session.client("inventory").instructions
    assert "商品" in session.client("product").instructions


def test_find_tool_returns_none_for_unknown_tool(session: SyncMCPSession) -> None:
    assert session.client("product").find_tool("adjust_stock") is None


def test_client_lookup_by_unknown_name_raises(session: SyncMCPSession) -> None:
    with pytest.raises(KeyError):
        session.client("unknown")


def test_call_is_routed_to_the_specified_server(session: SyncMCPSession, unreachable_urls: dict[str, str]) -> None:
    """接続先の Web サービスが居ないので失敗するが、エラーに各サーバー固有の URL が出る."""
    with pytest.raises(RuntimeError) as product_error:
        session.call("health_check", {}, server="product")
    with pytest.raises(RuntimeError) as inventory_error:
        session.call("health_check", {}, server="inventory")

    assert unreachable_urls["product"] in str(product_error.value)
    assert unreachable_urls["inventory"] in str(inventory_error.value)


def test_call_resolves_server_from_unique_tool_name(session: SyncMCPSession, unreachable_urls: dict[str, str]) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        session.call("search_inventory", {"min_quantity": 1})

    assert unreachable_urls["inventory"] in str(excinfo.value)


def test_call_with_ambiguous_tool_name_raises(session: SyncMCPSession) -> None:
    """health_check は両サーバーにあるので、server の指定が必要."""
    with pytest.raises(KeyError) as excinfo:
        session.call("health_check", {})

    assert "複数" in str(excinfo.value)


def test_call_with_unknown_tool_name_raises(session: SyncMCPSession) -> None:
    with pytest.raises(KeyError):
        session.call("no_such_tool", {})


def test_call_unknown_tool_on_server_raises_runtime_error(session: SyncMCPSession) -> None:
    with pytest.raises(RuntimeError):
        session.call("no_such_tool", {}, server="product")


def test_invalid_arguments_raise_runtime_error(session: SyncMCPSession) -> None:
    with pytest.raises(RuntimeError):
        session.call("search_inventory", {"min_quantity": -1}, server="inventory")


def test_run_executes_coroutine_on_session_loop(session: SyncMCPSession) -> None:
    client = session.client("product")

    async def tool_names() -> list[str]:
        return client.tool_names

    assert "get_product" in session.run(tool_names())


def test_repr_shows_name_and_tool_count(session: SyncMCPSession) -> None:
    assert "product" in repr(session.client("product"))


def test_module_exposes_only_connection_layer() -> None:
    """MCP-Client は LLM や自然言語処理を持たない(Application の責務)."""
    exported = set(dir(mcp_client))

    assert {"MCPClient", "ServerSpec", "ToolInfo", "connect", "connect_all"} <= exported
    assert not [name for name in exported if "llm" in name.lower() or "prompt" in name.lower()]
