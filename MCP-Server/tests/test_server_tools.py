"""MCP サーバーのエンドツーエンドテスト.

実際に MCP サーバーを子プロセスとして起動し、stdio 経由でツールを呼び出して
ラップ対象の WebService(REST API) まで通ることを確認する。
"""

from __future__ import annotations

from typing import Any

import pytest

from conftest import MCPClientRunner

EXPECTED_TOOLS = {
    "search_products",
    "get_product",
    "create_product",
    "update_product",
    "delete_product",
    "list_tags",
    "get_tag",
    "create_tag",
    "update_tag",
    "delete_tag",
    "catalog_stats",
    "health_check",
}


def _tag_names(product: dict[str, Any]) -> set[str]:
    return {tag["name"] for tag in product.get("tags", [])}


# --- メタ情報 -----------------------------------------------------------


def test_health_check(mcp_client: MCPClientRunner, catalog_api: str) -> None:
    result = mcp_client.call("health_check")

    assert result["status"] == "ok"
    assert result["api_base_url"] == catalog_api


def test_list_tools_exposes_twelve_tools(mcp_client: MCPClientRunner) -> None:
    tools = mcp_client.tools

    assert len(tools) == 12
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    # description と input_schema も公開されている
    for tool in tools:
        assert tool.description
        assert tool.input_schema.get("type") == "object"


def test_search_products_input_schema(mcp_client: MCPClientRunner) -> None:
    schema = next(tool.input_schema for tool in mcp_client.tools if tool.name == "search_products")

    assert set(schema["properties"]) >= {
        "keyword",
        "min_price",
        "max_price",
        "tags",
        "match_all_tags",
        "sort",
        "limit",
        "offset",
    }


def test_catalog_stats(mcp_client: MCPClientRunner, all_products: list[dict[str, Any]]) -> None:
    result = mcp_client.call("catalog_stats")

    assert result["product_count"] == len(all_products)
    assert result["tag_count"] >= 1
    prices = [product["price"] for product in all_products]
    assert result["min_price"] == min(prices)
    assert result["max_price"] == max(prices)


# --- 検索 ---------------------------------------------------------------


def test_search_products_min_price(mcp_client: MCPClientRunner, all_products: list[dict[str, Any]]) -> None:
    result = mcp_client.call("search_products", {"min_price": 10000, "limit": 200})

    expected = [p for p in all_products if p["price"] >= 10000]
    assert result["total"] == len(expected)
    assert len(result["items"]) == len(expected)
    assert expected, "1万円以上の商品が投入されていること"
    assert all(item["price"] >= 10000 for item in result["items"])
    assert {item["id"] for item in result["items"]} == {p["id"] for p in expected}


def test_search_products_min_and_max_price(mcp_client: MCPClientRunner, all_products: list[dict[str, Any]]) -> None:
    result = mcp_client.call("search_products", {"min_price": 10000, "max_price": 50000, "limit": 200})

    expected = [p for p in all_products if 10000 <= p["price"] <= 50000]
    assert expected
    assert result["total"] == len(expected)
    assert all(10000 <= item["price"] <= 50000 for item in result["items"])
    assert {item["id"] for item in result["items"]} == {p["id"] for p in expected}


def test_search_products_max_price_only(mcp_client: MCPClientRunner, all_products: list[dict[str, Any]]) -> None:
    result = mcp_client.call("search_products", {"max_price": 10000, "limit": 200})

    expected = [p for p in all_products if p["price"] <= 10000]
    assert result["total"] == len(expected)
    assert all(item["price"] <= 10000 for item in result["items"])


def test_search_products_sort_and_limit(mcp_client: MCPClientRunner, all_products: list[dict[str, Any]]) -> None:
    result = mcp_client.call("search_products", {"sort": "price_asc", "limit": 3})

    prices = [item["price"] for item in result["items"]]
    assert len(prices) == 3
    assert prices == sorted(prices)
    assert prices[0] == min(p["price"] for p in all_products)
    assert result["total"] == len(all_products)

    descending = mcp_client.call("search_products", {"sort": "price_desc", "limit": 1})
    assert descending["items"][0]["price"] == max(p["price"] for p in all_products)


def test_search_products_by_tag(mcp_client: MCPClientRunner, all_products: list[dict[str, Any]]) -> None:
    result = mcp_client.call("search_products", {"tags": ["家具"], "limit": 200})

    expected = [p for p in all_products if "家具" in _tag_names(p)]
    assert expected, "家具タグの商品が投入されていること"
    assert result["total"] == len(expected)
    assert all("家具" in _tag_names(item) for item in result["items"])


def test_search_products_match_all_tags(mcp_client: MCPClientRunner, all_products: list[dict[str, Any]]) -> None:
    tags = ["周辺機器", "オーディオ"]

    any_match = mcp_client.call("search_products", {"tags": tags, "limit": 200})
    all_match = mcp_client.call("search_products", {"tags": tags, "match_all_tags": True, "limit": 200})

    expected_any = [p for p in all_products if _tag_names(p) & set(tags)]
    expected_all = [p for p in all_products if set(tags) <= _tag_names(p)]
    assert expected_all
    assert any_match["total"] == len(expected_any)
    assert all_match["total"] == len(expected_all)
    assert all(set(tags) <= _tag_names(item) for item in all_match["items"])
    assert all_match["total"] < any_match["total"]


def test_search_products_tag_and_price(mcp_client: MCPClientRunner, all_products: list[dict[str, Any]]) -> None:
    result = mcp_client.call("search_products", {"tags": ["周辺機器"], "min_price": 10000, "limit": 200})

    expected = [p for p in all_products if "周辺機器" in _tag_names(p) and p["price"] >= 10000]
    assert expected
    assert result["total"] == len(expected)
    assert all(item["price"] >= 10000 and "周辺機器" in _tag_names(item) for item in result["items"])


def test_search_products_keyword(mcp_client: MCPClientRunner) -> None:
    result = mcp_client.call("search_products", {"keyword": "キーボード", "limit": 200})

    assert result["total"] >= 1
    assert all(
        "キーボード" in item["name"] or "キーボード" in (item.get("description") or "")
        for item in result["items"]
    )


def test_search_products_no_match(mcp_client: MCPClientRunner) -> None:
    result = mcp_client.call("search_products", {"min_price": 100_000_000})

    assert result["total"] == 0
    assert result["items"] == []


def test_list_tags(mcp_client: MCPClientRunner) -> None:
    result = mcp_client.call("list_tags")

    names = {tag["name"] for tag in result["items"]}
    assert result["total"] == len(result["items"])
    assert {"パソコン", "家具", "周辺機器"} <= names


def test_get_tag_and_keyword_filter(mcp_client: MCPClientRunner) -> None:
    listed = mcp_client.call("list_tags", {"keyword": "家具"})
    assert [tag["name"] for tag in listed["items"]] == ["家具"]

    tag_id = listed["items"][0]["id"]
    fetched = mcp_client.call("get_tag", {"tag_id": tag_id})
    assert fetched["id"] == tag_id
    assert fetched["name"] == "家具"


# --- CRUD ---------------------------------------------------------------


def test_product_crud_round_trip(mcp_client: MCPClientRunner) -> None:
    created = mcp_client.call(
        "create_product",
        {
            "name": "テスト用スピーカー",
            "price": 19800,
            "description": "MCP 経由で登録したテスト商品",
            "tags": ["オーディオ", "テスト"],
        },
    )
    product_id = created["id"]
    assert created["name"] == "テスト用スピーカー"
    assert created["price"] == 19800
    assert {"オーディオ", "テスト"} <= _tag_names(created)

    fetched = mcp_client.call("get_product", {"product_id": product_id})
    assert fetched["id"] == product_id
    assert fetched["name"] == "テスト用スピーカー"
    assert fetched["description"] == "MCP 経由で登録したテスト商品"

    updated = mcp_client.call(
        "update_product",
        {"product_id": product_id, "price": 15800, "name": "テスト用スピーカー mk2", "tags": ["オーディオ"]},
    )
    assert updated["id"] == product_id
    assert updated["price"] == 15800
    assert updated["name"] == "テスト用スピーカー mk2"
    assert _tag_names(updated) == {"オーディオ"}
    assert mcp_client.call("get_product", {"product_id": product_id})["price"] == 15800

    deleted = mcp_client.call("delete_product", {"product_id": product_id})
    assert str(product_id) in str(deleted.get("detail", ""))

    with pytest.raises(RuntimeError):
        mcp_client.call("get_product", {"product_id": product_id})


def test_tag_crud_round_trip(mcp_client: MCPClientRunner) -> None:
    created = mcp_client.call("create_tag", {"name": "季節限定", "description": "期間限定の商品"})
    tag_id = created["id"]
    assert created["name"] == "季節限定"

    updated = mcp_client.call("update_tag", {"tag_id": tag_id, "description": "冬の限定商品"})
    assert updated["description"] == "冬の限定商品"

    deleted = mcp_client.call("delete_tag", {"tag_id": tag_id})
    assert str(tag_id) in str(deleted.get("detail", ""))

    with pytest.raises(RuntimeError):
        mcp_client.call("get_tag", {"tag_id": tag_id})


# --- エラー -------------------------------------------------------------


def test_get_product_not_found_raises(mcp_client: MCPClientRunner) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        mcp_client.call("get_product", {"product_id": 999_999})

    assert "404" in str(excinfo.value)


def test_update_and_delete_missing_product_raise(mcp_client: MCPClientRunner) -> None:
    with pytest.raises(RuntimeError):
        mcp_client.call("update_product", {"product_id": 999_999, "price": 100})
    with pytest.raises(RuntimeError):
        mcp_client.call("delete_product", {"product_id": 999_999})


def test_invalid_arguments_raise(mcp_client: MCPClientRunner) -> None:
    """スキーマ違反(負の価格)は MCP 側でエラーになる."""
    with pytest.raises(RuntimeError):
        mcp_client.call("search_products", {"min_price": -1})


def test_state_is_unchanged_after_crud(mcp_client: MCPClientRunner, all_products: list[dict[str, Any]]) -> None:
    """CRUD テストの後もサンプルデータの件数が保たれている."""
    stats = mcp_client.call("catalog_stats")

    assert stats["product_count"] == len(all_products)
