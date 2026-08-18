"""在庫管理 MCP サーバーのエンドツーエンドテスト.

実際に MCP サーバーを子プロセスとして起動し、stdio 経由でツールを呼び出して
ラップ対象の Inventory-Web-Service(REST API) まで通ることを確認する。
期待値は REST API から算出したオラクルと突き合わせる(ハードコードしない)。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from conftest import InventoryMCP, fetch_items, fetch_movements, fetch_stats

EXPECTED_TOOLS = {
    "search_inventory",
    "get_inventory_item",
    "register_inventory_item",
    "rename_inventory_item",
    "delete_inventory_item",
    "adjust_stock",
    "search_stock_movements",
    "get_item_movements",
    "inventory_stats",
    "health_check",
}


def _ids(items: list[dict[str, Any]]) -> set[int]:
    return {item["id"] for item in items}


def _day(value: str) -> str:
    """応答の occurred_at (オフセット無しの UTC ISO 文字列) から日付部分を取り出す."""
    return value[:10]


def _today() -> str:
    return datetime.now(tz=timezone.utc).date().isoformat()


def _days_ago(days: int) -> str:
    return (datetime.now(tz=timezone.utc).date() - timedelta(days=days)).isoformat()


# --- メタ情報 -----------------------------------------------------------


def test_health_check(mcp_client: InventoryMCP, inventory_api: str) -> None:
    result = mcp_client.call("health_check")

    assert result["status"] == "ok"
    assert result["api_base_url"] == inventory_api


def test_list_tools_exposes_ten_tools(mcp_client: InventoryMCP) -> None:
    tools = mcp_client.tools

    assert len(tools) == 10
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    # description と input_schema も公開されている
    for tool in tools:
        assert tool.description
        assert tool.input_schema.get("type") == "object"
        assert isinstance(tool.input_schema.get("properties", {}), dict)


def test_search_inventory_input_schema(mcp_client: InventoryMCP) -> None:
    schema = mcp_client.find_tool("search_inventory").input_schema

    assert set(schema["properties"]) >= {
        "product_id",
        "product_name",
        "min_quantity",
        "max_quantity",
        "sort",
        "limit",
        "offset",
    }


def test_search_stock_movements_input_schema(mcp_client: InventoryMCP) -> None:
    schema = mcp_client.find_tool("search_stock_movements").input_schema

    assert set(schema["properties"]) >= {
        "product_id",
        "product_name",
        "min_delta",
        "max_delta",
        "reason",
        "date_from",
        "date_to",
        "sort",
        "limit",
        "offset",
    }


def test_inventory_stats_matches_rest(
    mcp_client: InventoryMCP, rest_client: httpx.Client, all_items: list[dict[str, Any]]
) -> None:
    result = mcp_client.call("inventory_stats")
    expected = fetch_stats(rest_client)

    assert result["item_count"] == expected["item_count"] == len(all_items)
    assert result["total_quantity"] == expected["total_quantity"] == sum(i["quantity"] for i in all_items)
    assert result["out_of_stock_count"] == len([i for i in all_items if i["quantity"] == 0])
    assert result["out_of_stock_count"] >= 1, "在庫切れのサンプルが投入されていること"
    assert result["movement_count"] == len(fetch_movements(rest_client))
    assert result["min_quantity"] == min(i["quantity"] for i in all_items)
    assert result["max_quantity"] == max(i["quantity"] for i in all_items)


# --- 在庫検索 -----------------------------------------------------------


def test_search_inventory_returns_all_seeded_items(
    mcp_client: InventoryMCP, all_items: list[dict[str, Any]]
) -> None:
    result = mcp_client.call("search_inventory", {"limit": 200})

    assert result["total"] == len(all_items) >= 1
    assert _ids(result["items"]) == _ids(all_items)


def test_search_inventory_min_quantity_includes_boundary(
    mcp_client: InventoryMCP, all_items: list[dict[str, Any]]
) -> None:
    """min_quantity=N のとき在庫がちょうど N 個の製品も含まれる(境界値)."""
    threshold = sorted(i["quantity"] for i in all_items)[len(all_items) // 2]
    on_boundary = [i for i in all_items if i["quantity"] == threshold]
    assert on_boundary, "境界値と同じ在庫数の製品が存在すること"

    result = mcp_client.call("search_inventory", {"min_quantity": threshold, "limit": 200})

    expected = [i for i in all_items if i["quantity"] >= threshold]
    assert result["total"] == len(expected)
    assert _ids(result["items"]) == _ids(expected)
    assert _ids(on_boundary) <= _ids(result["items"])
    assert all(item["quantity"] >= threshold for item in result["items"])


def test_search_inventory_max_quantity_includes_boundary(
    mcp_client: InventoryMCP, all_items: list[dict[str, Any]]
) -> None:
    threshold = sorted(i["quantity"] for i in all_items)[len(all_items) // 2]
    on_boundary = [i for i in all_items if i["quantity"] == threshold]

    result = mcp_client.call("search_inventory", {"max_quantity": threshold, "limit": 200})

    expected = [i for i in all_items if i["quantity"] <= threshold]
    assert result["total"] == len(expected)
    assert _ids(result["items"]) == _ids(expected)
    assert _ids(on_boundary) <= _ids(result["items"])
    assert all(item["quantity"] <= threshold for item in result["items"])


def test_search_inventory_zero_quantity_finds_out_of_stock(
    mcp_client: InventoryMCP, all_items: list[dict[str, Any]]
) -> None:
    result = mcp_client.call("search_inventory", {"max_quantity": 0, "limit": 200})

    expected = [i for i in all_items if i["quantity"] == 0]
    assert expected, "在庫切れのサンプルが投入されていること"
    assert result["total"] == len(expected)
    assert all(item["quantity"] == 0 for item in result["items"])


def test_search_inventory_min_and_max_quantity(
    mcp_client: InventoryMCP, all_items: list[dict[str, Any]]
) -> None:
    quantities = sorted(i["quantity"] for i in all_items)
    low, high = quantities[1], quantities[-2]

    result = mcp_client.call("search_inventory", {"min_quantity": low, "max_quantity": high, "limit": 200})

    expected = [i for i in all_items if low <= i["quantity"] <= high]
    assert expected
    assert result["total"] == len(expected)
    assert _ids(result["items"]) == _ids(expected)
    assert all(low <= item["quantity"] <= high for item in result["items"])


def test_search_inventory_by_product_id(mcp_client: InventoryMCP, all_items: list[dict[str, Any]]) -> None:
    target = all_items[0]

    result = mcp_client.call("search_inventory", {"product_id": target["product_id"]})

    assert result["total"] == 1
    assert result["items"][0]["id"] == target["id"]
    assert result["items"][0]["product_name"] == target["product_name"]


def test_search_inventory_by_product_name_partial_match(
    mcp_client: InventoryMCP, all_items: list[dict[str, Any]]
) -> None:
    target = all_items[0]
    keyword = target["product_name"][:2]

    result = mcp_client.call("search_inventory", {"product_name": keyword, "limit": 200})

    expected = [i for i in all_items if keyword in i["product_name"]]
    assert result["total"] == len(expected) >= 1
    assert target["id"] in _ids(result["items"])
    assert all(keyword in item["product_name"] for item in result["items"])


def test_search_inventory_no_match(mcp_client: InventoryMCP) -> None:
    result = mcp_client.call("search_inventory", {"min_quantity": 1_000_000})

    assert result["total"] == 0
    assert result["items"] == []

    by_name = mcp_client.call("search_inventory", {"product_name": "存在しない製品名ZZZ"})
    assert by_name["total"] == 0
    assert by_name["items"] == []


def test_search_inventory_sort_orders(mcp_client: InventoryMCP, all_items: list[dict[str, Any]]) -> None:
    ascending = mcp_client.call("search_inventory", {"sort": "quantity_asc", "limit": 200})
    quantities = [item["quantity"] for item in ascending["items"]]
    assert quantities == sorted(quantities)
    assert quantities[0] == min(i["quantity"] for i in all_items)

    descending = mcp_client.call("search_inventory", {"sort": "quantity_desc", "limit": 200})
    assert [item["quantity"] for item in descending["items"]] == sorted(quantities, reverse=True)

    by_id = mcp_client.call("search_inventory", {"sort": "id", "limit": 200})
    assert [item["id"] for item in by_id["items"]] == sorted(i["id"] for i in all_items)

    by_product_id = mcp_client.call("search_inventory", {"sort": "product_id", "limit": 200})
    product_ids = [item["product_id"] for item in by_product_id["items"]]
    assert product_ids == sorted(product_ids)

    by_name = mcp_client.call("search_inventory", {"sort": "name", "limit": 200})
    names = [item["product_name"] for item in by_name["items"]]
    assert names == sorted(names)

    newest = mcp_client.call("search_inventory", {"sort": "newest", "limit": 200})
    created = [item["created_at"] for item in newest["items"]]
    assert created == sorted(created, reverse=True)

    updated = mcp_client.call("search_inventory", {"sort": "updated", "limit": 200})
    updated_at = [item["updated_at"] for item in updated["items"]]
    assert updated_at == sorted(updated_at, reverse=True)


def test_search_inventory_limit_and_offset(mcp_client: InventoryMCP, all_items: list[dict[str, Any]]) -> None:
    ordered_ids = sorted(i["id"] for i in all_items)

    first_page = mcp_client.call("search_inventory", {"sort": "id", "limit": 3})
    second_page = mcp_client.call("search_inventory", {"sort": "id", "limit": 3, "offset": 3})

    assert [item["id"] for item in first_page["items"]] == ordered_ids[:3]
    assert [item["id"] for item in second_page["items"]] == ordered_ids[3:6]
    # total は limit / offset に影響されない
    assert first_page["total"] == second_page["total"] == len(all_items)


def test_search_inventory_offset_beyond_total(mcp_client: InventoryMCP, all_items: list[dict[str, Any]]) -> None:
    result = mcp_client.call("search_inventory", {"offset": len(all_items) + 10, "limit": 200})

    assert result["total"] == len(all_items)
    assert result["items"] == []


# --- 在庫の増減 ---------------------------------------------------------


def test_adjust_stock_inbound_and_outbound(
    mcp_client: InventoryMCP, rest_client: httpx.Client, all_items: list[dict[str, Any]]
) -> None:
    target = next(i for i in all_items if i["quantity"] > 0)
    before = target["quantity"]
    movements_before = mcp_client.call("get_item_movements", {"item_id": target["id"]})["total"]

    inbound = mcp_client.call(
        "adjust_stock",
        {
            "product_id": target["product_id"],
            "product_name": target["product_name"],
            "delta": 5,
            "reason": "purchase",
            "note": "MCP テストの入庫",
        },
    )
    assert inbound["delta"] == 5
    assert inbound["quantity_after"] == before + 5
    assert inbound["item_id"] == target["id"]
    assert inbound["reason"] == "purchase"
    assert mcp_client.call("get_inventory_item", {"item_id": target["id"]})["quantity"] == before + 5
    assert mcp_client.call("get_item_movements", {"item_id": target["id"]})["total"] == movements_before + 1

    outbound = mcp_client.call(
        "adjust_stock",
        {
            "product_id": target["product_id"],
            "product_name": target["product_name"],
            "delta": -5,
            "reason": "sale",
        },
    )
    assert outbound["delta"] == -5
    assert outbound["quantity_after"] == before
    assert mcp_client.call("get_item_movements", {"item_id": target["id"]})["total"] == movements_before + 2
    # REST から見ても在庫は元に戻っている
    assert rest_client.get(f"/items/{target['id']}").json()["quantity"] == before


def test_adjust_stock_creates_missing_item(
    mcp_client: InventoryMCP, rest_client: httpx.Client, unused_product_id: int
) -> None:
    created = mcp_client.call(
        "adjust_stock",
        {
            "product_id": unused_product_id,
            "product_name": "自動作成テスト製品",
            "delta": 7,
            "reason": "purchase",
        },
    )
    try:
        assert created["product_id"] == unused_product_id
        assert created["product_name"] == "自動作成テスト製品"
        assert created["quantity_after"] == 7

        found = mcp_client.call("search_inventory", {"product_id": unused_product_id})
        assert found["total"] == 1
        assert found["items"][0]["quantity"] == 7

        movements = mcp_client.call("get_item_movements", {"item_id": created["item_id"]})
        assert movements["total"] == 1
        assert movements["items"][0]["id"] == created["id"]
    finally:
        mcp_client.call("delete_inventory_item", {"item_id": created["item_id"]})
    assert rest_client.get(f"/items/{created['item_id']}").status_code == 404


def test_adjust_stock_with_explicit_occurred_at(
    mcp_client: InventoryMCP, unused_product_id: int
) -> None:
    occurred_at = f"{_days_ago(3)}T09:30:00"
    created = mcp_client.call(
        "adjust_stock",
        {
            "product_id": unused_product_id,
            "product_name": "日時指定テスト製品",
            "delta": 3,
            "occurred_at": occurred_at,
        },
    )
    try:
        assert created["occurred_at"].startswith(_days_ago(3))
        assert "+" not in created["occurred_at"], "応答はオフセット無しの UTC ISO 文字列"

        found = mcp_client.call(
            "search_stock_movements", {"product_id": unused_product_id, "limit": 200}
        )
        assert found["total"] == 1
        assert _day(found["items"][0]["occurred_at"]) == _days_ago(3)
    finally:
        mcp_client.call("delete_inventory_item", {"item_id": created["item_id"]})


def test_adjust_stock_zero_delta_raises(mcp_client: InventoryMCP, all_items: list[dict[str, Any]]) -> None:
    target = all_items[0]

    with pytest.raises(RuntimeError):
        mcp_client.call(
            "adjust_stock",
            {"product_id": target["product_id"], "product_name": target["product_name"], "delta": 0},
        )


def test_adjust_stock_insufficient_stock_raises_and_keeps_state(
    mcp_client: InventoryMCP, rest_client: httpx.Client, all_items: list[dict[str, Any]]
) -> None:
    target = next(i for i in all_items if i["quantity"] > 0)
    movements_before = mcp_client.call("get_item_movements", {"item_id": target["id"]})["total"]

    with pytest.raises(RuntimeError) as excinfo:
        mcp_client.call(
            "adjust_stock",
            {
                "product_id": target["product_id"],
                "product_name": target["product_name"],
                "delta": -(target["quantity"] + 1),
            },
        )

    message = str(excinfo.value)
    assert "409" in message
    assert str(target["quantity"]) in message, "現在の在庫数がメッセージに含まれる"
    # 在庫も履歴も変化していない
    assert rest_client.get(f"/items/{target['id']}").json()["quantity"] == target["quantity"]
    assert mcp_client.call("get_item_movements", {"item_id": target["id"]})["total"] == movements_before


def test_adjust_stock_product_name_mismatch_raises(
    mcp_client: InventoryMCP, all_items: list[dict[str, Any]]
) -> None:
    target = all_items[0]

    with pytest.raises(RuntimeError) as excinfo:
        mcp_client.call(
            "adjust_stock",
            {"product_id": target["product_id"], "product_name": "まったく違う製品名", "delta": 1},
        )

    message = str(excinfo.value)
    assert "409" in message
    assert target["product_name"] in message, "登録済みの製品名がメッセージに含まれる"


def test_adjust_stock_unknown_product_with_negative_delta_raises(
    mcp_client: InventoryMCP, unused_product_id: int
) -> None:
    with pytest.raises(RuntimeError):
        mcp_client.call(
            "adjust_stock",
            {"product_id": unused_product_id, "product_name": "未登録製品", "delta": -1},
        )


# --- 変動履歴の検索 -----------------------------------------------------


def test_search_stock_movements_returns_all(
    mcp_client: InventoryMCP, all_movements: list[dict[str, Any]]
) -> None:
    result = mcp_client.call("search_stock_movements", {"limit": 200})

    assert result["total"] == len(all_movements) >= 1
    assert _ids(result["items"]) == _ids(all_movements)


def test_search_stock_movements_date_from(
    mcp_client: InventoryMCP, all_movements: list[dict[str, Any]]
) -> None:
    date_from = _days_ago(15)

    result = mcp_client.call("search_stock_movements", {"date_from": date_from, "limit": 200})

    expected = [m for m in all_movements if _day(m["occurred_at"]) >= date_from]
    assert expected, "直近 15 日の履歴が存在すること"
    assert result["total"] == len(expected)
    assert _ids(result["items"]) == _ids(expected)
    assert result["total"] < len(all_movements), "絞り込みが効いていること"


def test_search_stock_movements_date_to(
    mcp_client: InventoryMCP, all_movements: list[dict[str, Any]]
) -> None:
    date_to = _days_ago(15)

    result = mcp_client.call("search_stock_movements", {"date_to": date_to, "limit": 200})

    expected = [m for m in all_movements if _day(m["occurred_at"]) <= date_to]
    assert expected
    assert result["total"] == len(expected)
    assert _ids(result["items"]) == _ids(expected)


def test_search_stock_movements_date_range(
    mcp_client: InventoryMCP, all_movements: list[dict[str, Any]]
) -> None:
    date_from, date_to = _days_ago(20), _days_ago(10)

    result = mcp_client.call(
        "search_stock_movements", {"date_from": date_from, "date_to": date_to, "limit": 200}
    )

    expected = [m for m in all_movements if date_from <= _day(m["occurred_at"]) <= date_to]
    assert expected
    assert result["total"] == len(expected)
    assert _ids(result["items"]) == _ids(expected)
    assert all(date_from <= _day(item["occurred_at"]) <= date_to for item in result["items"])


def test_search_stock_movements_date_to_includes_whole_day(
    mcp_client: InventoryMCP, unused_product_id: int
) -> None:
    """date_to に当日を指定すると、その日の遅い時刻の変動も含まれる."""
    today = _today()
    created = mcp_client.call(
        "adjust_stock",
        {
            "product_id": unused_product_id,
            "product_name": "当日履歴テスト製品",
            "delta": 2,
            "reason": "purchase",
            "occurred_at": f"{today}T23:59:59",
        },
    )
    try:
        included = mcp_client.call(
            "search_stock_movements",
            {"product_id": unused_product_id, "date_to": today, "limit": 200},
        )
        assert created["id"] in _ids(included["items"])
        assert included["total"] == 1

        also_included = mcp_client.call(
            "search_stock_movements",
            {"product_id": unused_product_id, "date_from": today, "date_to": today, "limit": 200},
        )
        assert created["id"] in _ids(also_included["items"])

        excluded = mcp_client.call(
            "search_stock_movements",
            {"product_id": unused_product_id, "date_to": _days_ago(1), "limit": 200},
        )
        assert excluded["total"] == 0
    finally:
        mcp_client.call("delete_inventory_item", {"item_id": created["item_id"]})


def test_search_stock_movements_delta_range(
    mcp_client: InventoryMCP, all_movements: list[dict[str, Any]]
) -> None:
    inbound = mcp_client.call("search_stock_movements", {"min_delta": 1, "limit": 200})
    expected_inbound = [m for m in all_movements if m["delta"] >= 1]
    assert expected_inbound
    assert inbound["total"] == len(expected_inbound)
    assert all(item["delta"] >= 1 for item in inbound["items"])

    outbound = mcp_client.call("search_stock_movements", {"max_delta": -1, "limit": 200})
    expected_outbound = [m for m in all_movements if m["delta"] <= -1]
    assert expected_outbound, "出庫(負の delta)の履歴が存在すること"
    assert outbound["total"] == len(expected_outbound)
    assert all(item["delta"] <= -1 for item in outbound["items"])

    ranged = mcp_client.call("search_stock_movements", {"min_delta": -10, "max_delta": 10, "limit": 200})
    expected_ranged = [m for m in all_movements if -10 <= m["delta"] <= 10]
    assert ranged["total"] == len(expected_ranged)
    assert all(-10 <= item["delta"] <= 10 for item in ranged["items"])


def test_search_stock_movements_by_product(
    mcp_client: InventoryMCP, all_movements: list[dict[str, Any]], all_items: list[dict[str, Any]]
) -> None:
    target = all_items[0]

    by_id = mcp_client.call("search_stock_movements", {"product_id": target["product_id"], "limit": 200})
    expected = [m for m in all_movements if m["product_id"] == target["product_id"]]
    assert expected
    assert by_id["total"] == len(expected)
    assert all(item["item_id"] == target["id"] for item in by_id["items"])

    keyword = target["product_name"][:2]
    by_name = mcp_client.call("search_stock_movements", {"product_name": keyword, "limit": 200})
    expected_by_name = [m for m in all_movements if keyword in m["product_name"]]
    assert by_name["total"] == len(expected_by_name) >= len(expected)
    assert all(keyword in item["product_name"] for item in by_name["items"])


def test_search_stock_movements_by_reason(
    mcp_client: InventoryMCP, all_movements: list[dict[str, Any]]
) -> None:
    result = mcp_client.call("search_stock_movements", {"reason": "initial", "limit": 200})

    expected = [m for m in all_movements if m["reason"] == "initial"]
    assert expected, "reason='initial' の履歴が存在すること"
    assert result["total"] == len(expected)
    assert all(item["reason"] == "initial" for item in result["items"])

    no_match = mcp_client.call("search_stock_movements", {"reason": "存在しない理由", "limit": 200})
    assert no_match["total"] == 0


def test_search_stock_movements_sort_orders(
    mcp_client: InventoryMCP, all_movements: list[dict[str, Any]]
) -> None:
    newest = mcp_client.call("search_stock_movements", {"sort": "occurred_desc", "limit": 200})
    occurred = [item["occurred_at"] for item in newest["items"]]
    assert occurred == sorted(occurred, reverse=True)

    oldest = mcp_client.call("search_stock_movements", {"sort": "occurred_asc", "limit": 200})
    assert [item["occurred_at"] for item in oldest["items"]] == sorted(occurred)

    by_id = mcp_client.call("search_stock_movements", {"sort": "id", "limit": 200})
    assert [item["id"] for item in by_id["items"]] == sorted(m["id"] for m in all_movements)

    delta_asc = mcp_client.call("search_stock_movements", {"sort": "delta_asc", "limit": 200})
    deltas = [item["delta"] for item in delta_asc["items"]]
    assert deltas == sorted(deltas)
    assert deltas[0] == min(m["delta"] for m in all_movements)

    delta_desc = mcp_client.call("search_stock_movements", {"sort": "delta_desc", "limit": 200})
    assert [item["delta"] for item in delta_desc["items"]] == sorted(deltas, reverse=True)


def test_search_stock_movements_paging(
    mcp_client: InventoryMCP, all_movements: list[dict[str, Any]]
) -> None:
    ordered_ids = sorted(m["id"] for m in all_movements)

    first_page = mcp_client.call("search_stock_movements", {"sort": "id", "limit": 10})
    second_page = mcp_client.call("search_stock_movements", {"sort": "id", "limit": 10, "offset": 10})

    assert [item["id"] for item in first_page["items"]] == ordered_ids[:10]
    assert [item["id"] for item in second_page["items"]] == ordered_ids[10:20]
    assert first_page["total"] == second_page["total"] == len(all_movements)


def test_search_stock_movements_invalid_date_raises(mcp_client: InventoryMCP) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        mcp_client.call("search_stock_movements", {"date_from": "2024/01/01"})
    assert "422" in str(excinfo.value)

    with pytest.raises(RuntimeError):
        mcp_client.call("search_stock_movements", {"date_to": "きのう"})


# --- CRUD ---------------------------------------------------------------


def test_inventory_item_round_trip(
    mcp_client: InventoryMCP, rest_client: httpx.Client, unused_product_id: int
) -> None:
    created = mcp_client.call(
        "register_inventory_item",
        {
            "product_id": unused_product_id,
            "product_name": "テスト用スピーカー",
            "quantity": 4,
            "note": "MCP 経由で登録したテスト在庫",
        },
    )
    item_id = created["id"]
    assert created["product_id"] == unused_product_id
    assert created["product_name"] == "テスト用スピーカー"
    assert created["quantity"] == 4

    fetched = mcp_client.call("get_inventory_item", {"item_id": item_id})
    assert fetched["id"] == item_id
    assert fetched["quantity"] == 4

    renamed = mcp_client.call(
        "rename_inventory_item", {"item_id": item_id, "product_name": "テスト用スピーカー mk2"}
    )
    assert renamed["product_name"] == "テスト用スピーカー mk2"
    assert renamed["quantity"] == 4, "製品名の変更で在庫数は変わらない"
    assert mcp_client.call("get_inventory_item", {"item_id": item_id})["product_name"] == "テスト用スピーカー mk2"

    # 名前を変えたら adjust_stock も新しい名前で行う
    adjusted = mcp_client.call(
        "adjust_stock",
        {
            "product_id": unused_product_id,
            "product_name": "テスト用スピーカー mk2",
            "delta": -1,
            "reason": "sale",
        },
    )
    assert adjusted["quantity_after"] == 3

    movements = mcp_client.call("get_item_movements", {"item_id": item_id})
    assert movements["total"] == 2, "初期在庫(initial)と出庫の 2 件"
    assert {m["reason"] for m in movements["items"]} == {"initial", "sale"}
    assert [m["occurred_at"] for m in movements["items"]] == sorted(
        (m["occurred_at"] for m in movements["items"]), reverse=True
    )

    deleted = mcp_client.call("delete_inventory_item", {"item_id": item_id})
    assert str(item_id) in str(deleted.get("detail", ""))

    with pytest.raises(RuntimeError):
        mcp_client.call("get_inventory_item", {"item_id": item_id})
    # 削除で履歴も消えている
    assert mcp_client.call("search_stock_movements", {"product_id": unused_product_id})["total"] == 0
    assert rest_client.get(f"/items/{item_id}/movements").status_code == 404


def test_register_inventory_item_duplicate_product_id_raises(
    mcp_client: InventoryMCP, all_items: list[dict[str, Any]]
) -> None:
    target = all_items[0]

    with pytest.raises(RuntimeError) as excinfo:
        mcp_client.call(
            "register_inventory_item",
            {"product_id": target["product_id"], "product_name": target["product_name"]},
        )

    message = str(excinfo.value)
    assert "409" in message
    assert str(target["product_id"]) in message


def test_missing_item_id_raises_not_found(mcp_client: InventoryMCP) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        mcp_client.call("get_inventory_item", {"item_id": 999_999})
    assert "404" in str(excinfo.value)

    with pytest.raises(RuntimeError) as excinfo:
        mcp_client.call("rename_inventory_item", {"item_id": 999_999, "product_name": "新しい名前"})
    assert "404" in str(excinfo.value)

    with pytest.raises(RuntimeError) as excinfo:
        mcp_client.call("delete_inventory_item", {"item_id": 999_999})
    assert "404" in str(excinfo.value)

    with pytest.raises(RuntimeError) as excinfo:
        mcp_client.call("get_item_movements", {"item_id": 999_999})
    assert "404" in str(excinfo.value)


# --- スキーマ違反 -------------------------------------------------------


def test_invalid_arguments_raise(mcp_client: InventoryMCP) -> None:
    """スキーマ違反は MCP 側でエラーになる."""
    with pytest.raises(RuntimeError):
        mcp_client.call("search_inventory", {"min_quantity": -1})
    with pytest.raises(RuntimeError):
        mcp_client.call("search_inventory", {"max_quantity": -1})
    with pytest.raises(RuntimeError):
        mcp_client.call("search_inventory", {"limit": 0})
    with pytest.raises(RuntimeError):
        mcp_client.call("search_inventory", {"sort": "price_asc"})
    with pytest.raises(RuntimeError):
        mcp_client.call("search_inventory", {"offset": -1})
    with pytest.raises(RuntimeError):
        mcp_client.call("get_inventory_item", {"item_id": 0})
    with pytest.raises(RuntimeError):
        mcp_client.call("register_inventory_item", {"product_id": 1, "product_name": ""})
    with pytest.raises(RuntimeError):
        mcp_client.call("search_stock_movements", {"limit": 500})


# --- 後片付けの確認 -----------------------------------------------------


def test_state_is_unchanged_after_crud(
    mcp_client: InventoryMCP, baseline_stats: dict[str, Any], all_items: list[dict[str, Any]]
) -> None:
    """CRUD / 増減テストの後もサンプルデータの件数と総在庫数が保たれている."""
    stats = mcp_client.call("inventory_stats")

    assert stats["item_count"] == baseline_stats["item_count"] == len(all_items)
    assert stats["total_quantity"] == baseline_stats["total_quantity"]
    assert stats["out_of_stock_count"] == baseline_stats["out_of_stock_count"]
    assert stats["movement_count"] >= baseline_stats["movement_count"], "履歴は増えるだけで減らない"


def test_no_leftover_test_items(rest_client: httpx.Client) -> None:
    """テストで作った在庫が残っていない."""
    items = fetch_items(rest_client)

    assert [item for item in items if item["product_id"] >= 9001] == []
    assert all("テスト" not in item["product_name"] for item in items)
