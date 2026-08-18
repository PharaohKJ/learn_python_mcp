"""複数 MCP サーバーのツールを束ねる ToolRouter のテスト."""

from __future__ import annotations

import asyncio

import pytest
from conftest import FakeMCPClient

from tool_router import SEPARATOR, RoutedTool, ToolRouter


def test_tools_are_prefixed_with_server_name(router: ToolRouter) -> None:
    names = [routed.qualified_name for routed in router.tools]

    assert names == [
        "product__search_products",
        "product__get_product",
        "product__health_check",
        "inventory__search_inventory",
        "inventory__adjust_stock",
        "inventory__health_check",
    ]
    assert len(router) == 6


def test_separator_is_double_underscore() -> None:
    assert SEPARATOR == "__"


def test_description_includes_server_title(router: ToolRouter) -> None:
    routed = router.resolve("inventory__adjust_stock")

    assert routed.description.startswith("[在庫管理]")
    assert "在庫を増減する" in routed.description


def test_input_schema_falls_back_to_empty_object() -> None:
    from mcp_client import ToolInfo

    routed = RoutedTool(server="x", server_title="X", tool=ToolInfo(name="t", description="d"))

    assert routed.input_schema == {"type": "object", "properties": {}}


def test_tools_of_returns_only_that_server(router: ToolRouter) -> None:
    assert [routed.tool.name for routed in router.tools_of("inventory")] == [
        "search_inventory",
        "adjust_stock",
        "health_check",
    ]
    assert router.tools_of("unknown") == []


def test_server_names(router: ToolRouter) -> None:
    assert router.server_names == ["product", "inventory"]


def test_resolve_accepts_bare_name_when_unique(router: ToolRouter) -> None:
    assert router.resolve("adjust_stock").server == "inventory"
    assert router.resolve("search_products").server == "product"


def test_resolve_rejects_ambiguous_bare_name(router: ToolRouter) -> None:
    """health_check は両サーバーにあるので、修飾名でないと解決できない."""
    with pytest.raises(KeyError) as excinfo:
        router.resolve("health_check")

    assert "product__health_check" in str(excinfo.value)
    assert "inventory__health_check" in str(excinfo.value)
    assert router.resolve("product__health_check").server == "product"


def test_resolve_unknown_tool(router: ToolRouter) -> None:
    with pytest.raises(KeyError) as excinfo:
        router.resolve("no_such_tool")

    assert "未知のツール" in str(excinfo.value)


def test_call_is_routed_to_the_right_client(
    router: ToolRouter, product_client: FakeMCPClient, inventory_client: FakeMCPClient
) -> None:
    result = asyncio.run(router.call("inventory__search_inventory", {"min_quantity": 5}))

    assert inventory_client.calls == [("search_inventory", {"min_quantity": 5})]
    assert product_client.calls == []
    assert result["tool"] == "search_inventory"


def test_call_uses_bare_tool_name_on_the_server(
    router: ToolRouter, inventory_client: FakeMCPClient
) -> None:
    """MCP サーバーには接頭辞を外した本来のツール名で渡す."""
    asyncio.run(router.call("inventory__adjust_stock", {"delta": -1}))

    assert inventory_client.calls[0][0] == "adjust_stock"


def test_call_without_arguments(router: ToolRouter, product_client: FakeMCPClient) -> None:
    asyncio.run(router.call("product__health_check"))

    assert product_client.calls == [("health_check", {})]


def test_call_propagates_tool_error(router: ToolRouter, inventory_client: FakeMCPClient) -> None:
    inventory_client.errors["adjust_stock"] = "在庫が不足しています"

    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(router.call("inventory__adjust_stock", {"delta": -100}))

    assert "在庫が不足しています" in str(excinfo.value)


def test_describe_servers_lists_instructions(router: ToolRouter) -> None:
    described = router.describe_servers()

    assert "商品カタログ" in described
    assert "`product__`" in described
    assert "在庫管理" in described
    assert "`inventory__`" in described
    assert "変動履歴" in described


def test_summary_shows_tool_counts(router: ToolRouter) -> None:
    assert router.summary() == "商品カタログ: 3 個 / 在庫管理: 3 個"


def test_router_with_single_client(product_client: FakeMCPClient) -> None:
    router = ToolRouter([product_client])

    assert len(router) == 3
    assert router.resolve("health_check").server == "product"


def test_router_with_no_clients() -> None:
    router = ToolRouter([])

    assert len(router) == 0
    assert router.describe_servers() == ""
    assert router.summary() == ""
