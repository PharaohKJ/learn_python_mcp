"""在庫変動のエンドポイント(/movements)とサンプルデータのテスト."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

#: サンプルデータ登録スクリプト(サブプロセス実行の確認に使う)
SEED_SCRIPT = Path(__file__).resolve().parent.parent / "seed_data.py"


def _deltas(payload: dict) -> list[int]:
    return [movement["delta"] for movement in payload["items"]]


def _now_naive_utc() -> datetime:
    """SQLite に保存される形式(naive UTC)の現在時刻."""
    return datetime.now(tz=timezone.utc).replace(tzinfo=None)


# --- 在庫の増減 ---------------------------------------------------------


def test_movement_increases_and_decreases_stock(client: TestClient, create_item) -> None:
    item = create_item(1, "パソコン")

    increased = client.post(
        "/movements",
        json={"product_id": 1, "product_name": "パソコン", "delta": 10, "reason": "purchase"},
    )
    assert increased.status_code == 201, increased.text
    body = increased.json()
    assert body["item_id"] == item["id"]
    assert body["delta"] == 10
    assert body["quantity_after"] == 10
    assert body["reason"] == "purchase"
    assert client.get(f"/items/{item['id']}").json()["quantity"] == 10

    decreased = client.post(
        "/movements",
        json={"product_id": 1, "product_name": "パソコン", "delta": -4, "reason": "sale"},
    )
    assert decreased.status_code == 201, decreased.text
    assert decreased.json()["quantity_after"] == 6
    assert client.get(f"/items/{item['id']}").json()["quantity"] == 6


def test_quantity_after_tracks_running_total(client: TestClient, move_stock) -> None:
    quantities = [
        move_stock(1, "パソコン", delta)["quantity_after"] for delta in (10, 5, -3, -12, 20)
    ]
    assert quantities == [10, 15, 12, 0, 20]
    assert client.get("/items", params={"product_id": 1}).json()["items"][0]["quantity"] == 20


def test_movement_creates_item_automatically(client: TestClient) -> None:
    response = client.post(
        "/movements",
        json={"product_id": 7, "product_name": "USB マイク", "delta": 5, "reason": "purchase"},
    )
    assert response.status_code == 201, response.text
    movement = response.json()
    assert movement["quantity_after"] == 5
    assert movement["product_id"] == 7
    assert movement["product_name"] == "USB マイク"

    items = client.get("/items").json()
    assert items["total"] == 1
    assert items["items"][0]["product_id"] == 7
    assert items["items"][0]["product_name"] == "USB マイク"
    assert items["items"][0]["quantity"] == 5
    assert items["items"][0]["id"] == movement["item_id"]


def test_movement_response_contains_all_fields(client: TestClient, move_stock) -> None:
    movement = move_stock(1, "パソコン", 3, reason="purchase", note="入荷", occurred_at="2026-08-18T10:00:00")
    assert set(movement) == {
        "id",
        "item_id",
        "product_id",
        "product_name",
        "delta",
        "quantity_after",
        "reason",
        "note",
        "occurred_at",
        "created_at",
    }
    assert movement["occurred_at"].startswith("2026-08-18T10:00:00")
    assert movement["note"] == "入荷"


def test_movement_occurred_at_defaults_to_now(client: TestClient, move_stock) -> None:
    movement = move_stock(1, "パソコン", 3)
    occurred_at = datetime.fromisoformat(movement["occurred_at"])
    assert abs((_now_naive_utc() - occurred_at).total_seconds()) < 300


def test_movement_normalizes_timezone_aware_occurred_at(client: TestClient, move_stock) -> None:
    """tz 付きの日時は UTC に正規化して保存される(JST 10:00 は UTC 01:00)."""
    movement = move_stock(1, "パソコン", 3, occurred_at="2026-08-18T10:00:00+09:00")
    assert movement["occurred_at"].startswith("2026-08-18T01:00:00")

    body = client.get("/movements", params={"date_from": "2026-08-18", "date_to": "2026-08-18"}).json()
    assert body["total"] == 1


# --- 増減のエラー -------------------------------------------------------


def test_movement_delta_zero_is_422(client: TestClient, create_item) -> None:
    create_item(1, "パソコン", 5)

    response = client.post("/movements", json={"product_id": 1, "product_name": "パソコン", "delta": 0})
    assert response.status_code == 422, response.text
    assert client.get("/items", params={"product_id": 1}).json()["items"][0]["quantity"] == 5


def test_movement_empty_product_name_is_422(client: TestClient) -> None:
    response = client.post("/movements", json={"product_id": 1, "product_name": "  ", "delta": 1})
    assert response.status_code == 422, response.text


def test_movement_missing_delta_is_422(client: TestClient) -> None:
    response = client.post("/movements", json={"product_id": 1, "product_name": "パソコン"})
    assert response.status_code == 422, response.text


def test_movement_insufficient_stock_is_409(client: TestClient, create_item) -> None:
    item = create_item(1, "パソコン", 5)

    response = client.post(
        "/movements",
        json={"product_id": 1, "product_name": "パソコン", "delta": -6, "reason": "sale"},
    )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert "5" in detail and "-6" in detail  # 現在の在庫数と要求数が分かる

    # 在庫も履歴も変化していない(登録時の initial の 1 件だけ)
    assert client.get(f"/items/{item['id']}").json()["quantity"] == 5
    assert client.get(f"/items/{item['id']}/movements").json()["total"] == 1
    assert client.get("/stats").json()["movement_count"] == 1


def test_movement_can_empty_stock_exactly(client: TestClient, create_item) -> None:
    item = create_item(1, "パソコン", 5)

    response = client.post(
        "/movements",
        json={"product_id": 1, "product_name": "パソコン", "delta": -5, "reason": "sale"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["quantity_after"] == 0
    assert client.get(f"/items/{item['id']}").json()["quantity"] == 0


def test_movement_for_unknown_product_with_negative_delta_is_409(client: TestClient) -> None:
    response = client.post(
        "/movements",
        json={"product_id": 42, "product_name": "未登録の製品", "delta": -1, "reason": "sale"},
    )
    assert response.status_code == 409, response.text

    # 在庫アイテムも履歴も作られない
    assert client.get("/items").json()["total"] == 0
    assert client.get("/movements").json()["total"] == 0


def test_movement_product_name_mismatch_is_409(client: TestClient, create_item) -> None:
    item = create_item(1, "パソコン", 5)

    response = client.post(
        "/movements", json={"product_id": 1, "product_name": "マウス", "delta": 3}
    )
    assert response.status_code == 409, response.text
    assert "パソコン" in response.json()["detail"]  # 登録済みの名前を知らせる

    assert client.get(f"/items/{item['id']}").json()["quantity"] == 5
    assert client.get("/movements").json()["total"] == 1


def test_movement_product_name_is_compared_after_strip(client: TestClient, create_item) -> None:
    create_item(1, "パソコン", 5)

    response = client.post(
        "/movements", json={"product_id": 1, "product_name": "  パソコン  ", "delta": 3}
    )
    assert response.status_code == 201, response.text
    assert response.json()["quantity_after"] == 8


# --- 検索・絞り込み -----------------------------------------------------


def test_list_movements_returns_all(client: TestClient, sample_movements: list) -> None:
    body = client.get("/movements").json()
    assert body["total"] == 5
    assert len(body["items"]) == 5


def test_filter_movements_by_product_id(client: TestClient, sample_movements: list) -> None:
    body = client.get("/movements", params={"product_id": 1}).json()
    assert body["total"] == 2
    assert sorted(_deltas(body)) == [-3, 10]

    assert client.get("/movements", params={"product_id": 999}).json()["total"] == 0


def test_filter_movements_by_product_name_is_partial_match(
    client: TestClient, sample_movements: list
) -> None:
    body = client.get("/movements", params={"product_name": "ウス"}).json()
    assert body["total"] == 2
    assert sorted(_deltas(body)) == [-5, 20]

    assert client.get("/movements", params={"product_name": "存在しない製品"}).json()["total"] == 0


def test_filter_movements_by_reason(client: TestClient, sample_movements: list) -> None:
    body = client.get("/movements", params={"reason": "sale"}).json()
    assert body["total"] == 2
    assert sorted(_deltas(body)) == [-5, -3]

    assert client.get("/movements", params={"reason": "sal"}).json()["total"] == 0  # 完全一致


def test_filter_movements_by_delta_range(client: TestClient, sample_movements: list) -> None:
    positive = client.get("/movements", params={"min_delta": 1}).json()
    assert sorted(_deltas(positive)) == [7, 10, 20]

    negative = client.get("/movements", params={"max_delta": -1}).json()
    assert sorted(_deltas(negative)) == [-5, -3]

    # 負値を境界に指定できる(-3 ちょうどが含まれる)
    from_minus_three = client.get("/movements", params={"min_delta": -3}).json()
    assert sorted(_deltas(from_minus_three)) == [-3, 7, 10, 20]

    ranged = client.get("/movements", params={"min_delta": -4, "max_delta": 8}).json()
    assert sorted(_deltas(ranged)) == [-3, 7]


def test_filter_movements_by_date_from(client: TestClient, sample_movements: list) -> None:
    body = client.get("/movements", params={"date_from": "2026-08-18"}).json()
    assert body["total"] == 3  # 8/18 23:30, 8/20, 8/25
    assert sorted(_deltas(body)) == [-5, 7, 20]


def test_filter_movements_by_date_to_includes_that_day(
    client: TestClient, sample_movements: list
) -> None:
    """date_to に日付だけを指定した場合、その日の変動も含まれる(inclusive)."""
    body = client.get("/movements", params={"date_to": "2026-08-18"}).json()
    assert body["total"] == 3  # 8/10, 8/15, 8/18 23:30
    assert 20 in _deltas(body)  # 8/18 23:30 の変動が取れる


def test_filter_movements_by_date_range(client: TestClient, sample_movements: list) -> None:
    body = client.get(
        "/movements", params={"date_from": "2026-08-15", "date_to": "2026-08-18"}
    ).json()
    assert body["total"] == 2
    assert sorted(_deltas(body)) == [-3, 20]

    single_day = client.get(
        "/movements", params={"date_from": "2026-08-18", "date_to": "2026-08-18"}
    ).json()
    assert _deltas(single_day) == [20]

    empty = client.get(
        "/movements", params={"date_from": "2026-08-21", "date_to": "2026-08-24"}
    ).json()
    assert empty["total"] == 0


def test_filter_movements_by_datetime_bounds(client: TestClient, sample_movements: list) -> None:
    """日時まで指定した場合は時刻もそのまま比較される."""
    body = client.get("/movements", params={"date_from": "2026-08-15T13:00:00"}).json()
    assert body["total"] == 3  # 8/15 12:30 は含まれない
    assert sorted(_deltas(body)) == [-5, 7, 20]

    body = client.get("/movements", params={"date_to": "2026-08-18T12:00:00"}).json()
    assert body["total"] == 2  # 8/18 23:30 は含まれない
    assert sorted(_deltas(body)) == [-3, 10]


def test_filter_movements_by_timezone_aware_bounds(client: TestClient, sample_movements: list) -> None:
    """tz 付きの境界値は UTC に正規化して比較される(JST 21:30 = UTC 12:30)."""
    body = client.get("/movements", params={"date_from": "2026-08-15T21:30:00+09:00"}).json()
    assert body["total"] == 4  # 8/15 12:30 UTC ちょうどが含まれる
    assert sorted(_deltas(body)) == [-5, -3, 7, 20]


def test_filter_movements_by_invalid_date_is_422(client: TestClient) -> None:
    assert client.get("/movements", params={"date_from": "2026-08-32"}).status_code == 422
    assert client.get("/movements", params={"date_from": "18/08/2026"}).status_code == 422
    assert client.get("/movements", params={"date_from": "yesterday"}).status_code == 422
    assert client.get("/movements", params={"date_to": "2026/08/18"}).status_code == 422
    assert client.get("/movements", params={"date_to": ""}).status_code == 422


def test_list_movements_invalid_query_is_422(client: TestClient) -> None:
    assert client.get("/movements", params={"sort": "unknown"}).status_code == 422
    assert client.get("/movements", params={"limit": 0}).status_code == 422
    assert client.get("/movements", params={"limit": 201}).status_code == 422
    assert client.get("/movements", params={"offset": -1}).status_code == 422


def test_sort_movements(client: TestClient, sample_movements: list) -> None:
    assert _deltas(client.get("/movements").json()) == [7, -5, 20, -3, 10]  # 既定は新しい順

    asc = client.get("/movements", params={"sort": "occurred_asc"}).json()
    assert _deltas(asc) == [10, -3, 20, -5, 7]

    by_id = client.get("/movements", params={"sort": "id"}).json()
    assert [movement["id"] for movement in by_id["items"]] == sorted(
        movement["id"] for movement in by_id["items"]
    )

    delta_asc = client.get("/movements", params={"sort": "delta_asc"}).json()
    assert _deltas(delta_asc) == [-5, -3, 7, 10, 20]

    delta_desc = client.get("/movements", params={"sort": "delta_desc"}).json()
    assert _deltas(delta_desc) == [20, 10, 7, -3, -5]


def test_movements_limit_and_offset(client: TestClient, sample_movements: list) -> None:
    first = client.get("/movements", params={"sort": "occurred_asc", "limit": 2}).json()
    assert first["total"] == 5  # total は limit の影響を受けない
    assert _deltas(first) == [10, -3]

    second = client.get(
        "/movements", params={"sort": "occurred_asc", "limit": 2, "offset": 2}
    ).json()
    assert _deltas(second) == [20, -5]

    beyond = client.get("/movements", params={"sort": "occurred_asc", "offset": 10}).json()
    assert beyond["total"] == 5
    assert beyond["items"] == []


def test_movements_total_is_filtered_count(client: TestClient, sample_movements: list) -> None:
    body = client.get("/movements", params={"product_id": 1, "limit": 1}).json()
    assert body["total"] == 2  # 絞り込み後の件数
    assert len(body["items"]) == 1


# --- サンプルデータ -----------------------------------------------------


def test_seed_data_registers_sample_inventory(client: TestClient, seed_module) -> None:
    seed_module.seed(do_reset=True)

    expected_items = len(seed_module.load_product_names())
    assert expected_items > 0

    summary = client.get("/stats").json()
    assert summary["item_count"] == expected_items
    assert 2 * expected_items <= summary["movement_count"] <= 5 * expected_items
    assert summary["out_of_stock_count"] >= 1  # 在庫切れのサンプルが含まれる
    assert summary["min_quantity"] == 0

    items = client.get("/items", params={"sort": "product_id", "limit": 200}).json()
    assert [item["product_id"] for item in items["items"]] == list(range(1, expected_items + 1))
    assert [item["product_name"] for item in items["items"]] == seed_module.load_product_names()
    assert all(item["quantity"] >= 0 for item in items["items"])

    movements = client.get("/movements", params={"limit": 200}).json()
    assert movements["total"] == summary["movement_count"]
    oldest_allowed = _now_naive_utc() - timedelta(days=seed_module.HISTORY_DAYS)
    for movement in movements["items"]:
        occurred_at = datetime.fromisoformat(movement["occurred_at"])
        assert oldest_allowed <= occurred_at <= _now_naive_utc()
        assert movement["quantity_after"] >= 0
        assert movement["delta"] != 0


def test_seed_data_is_reproducible(client: TestClient, seed_module) -> None:
    """乱数のシードを固定しているので、何度実行しても同じ増減になる."""
    seed_module.seed(do_reset=True)
    first = [
        (movement["product_id"], movement["delta"])
        for movement in client.get("/movements", params={"sort": "id", "limit": 200}).json()["items"]
    ]

    seed_module.seed(do_reset=True)
    second = [
        (movement["product_id"], movement["delta"])
        for movement in client.get("/movements", params={"sort": "id", "limit": 200}).json()["items"]
    ]

    assert first == second


def test_seed_data_cli_uses_given_database(tmp_path: Path) -> None:
    """別プロセスから INVENTORY_DATABASE_URL を指定して実行できる(本番 DB は触らない)."""
    db_path = tmp_path / "cli_inventory.db"
    env = {**os.environ, "INVENTORY_DATABASE_URL": f"sqlite:///{db_path}"}

    result = subprocess.run(
        [sys.executable, str(SEED_SCRIPT), "--reset"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "サンプルデータ登録完了" in result.stdout
    assert db_path.exists()

    with sqlite3.connect(db_path) as connection:
        item_count = connection.execute("SELECT COUNT(*) FROM inventory_items").fetchone()[0]
        movement_count = connection.execute("SELECT COUNT(*) FROM stock_movements").fetchone()[0]
        min_quantity = connection.execute("SELECT MIN(quantity) FROM inventory_items").fetchone()[0]
    assert item_count > 0
    assert 2 * item_count <= movement_count <= 5 * item_count
    assert min_quantity == 0
