"""在庫アイテムのエンドポイント(/items)のテスト."""

from __future__ import annotations

from fastapi.testclient import TestClient


def _names(payload: dict) -> list[str]:
    return [item["product_name"] for item in payload["items"]]


def _quantities(payload: dict) -> list[int]:
    return [item["quantity"] for item in payload["items"]]


# --- メタ情報 -----------------------------------------------------------


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_stats_reflects_registered_items(client: TestClient, sample_items: dict) -> None:
    response = client.get("/stats")
    assert response.status_code == 200
    body = response.json()
    assert body["item_count"] == 5
    assert body["total_quantity"] == 10 + 5 + 25 + 0 + 40
    assert body["movement_count"] == 4  # 在庫 0 の椅子だけ initial の履歴が作られない
    assert body["min_quantity"] == 0
    assert body["max_quantity"] == 40
    assert body["out_of_stock_count"] == 1  # 椅子


def test_stats_when_empty(client: TestClient) -> None:
    body = client.get("/stats").json()
    assert body["item_count"] == 0
    assert body["total_quantity"] == 0
    assert body["movement_count"] == 0
    assert body["out_of_stock_count"] == 0
    assert body["min_quantity"] is None
    assert body["max_quantity"] is None


# --- CRUD ---------------------------------------------------------------


def test_create_get_rename_delete_item(client: TestClient) -> None:
    created = client.post(
        "/items",
        json={"product_id": 1, "product_name": "パソコン", "quantity": 12, "note": "初期在庫"},
    )
    assert created.status_code == 201, created.text
    item = created.json()
    item_id = item["id"]
    assert item["product_id"] == 1
    assert item["product_name"] == "パソコン"
    assert item["quantity"] == 12

    fetched = client.get(f"/items/{item_id}")
    assert fetched.status_code == 200
    assert fetched.json() == item

    # 部分更新: 製品名だけ変更できる(改名)
    renamed = client.put(f"/items/{item_id}", json={"product_name": "ノートパソコン"})
    assert renamed.status_code == 200, renamed.text
    body = renamed.json()
    assert body["product_name"] == "ノートパソコン"
    assert body["quantity"] == 12
    assert body["product_id"] == 1

    deleted = client.delete(f"/items/{item_id}")
    assert deleted.status_code == 200
    assert str(item_id) in deleted.json()["detail"]

    assert client.get(f"/items/{item_id}").status_code == 404


def test_create_item_records_initial_movement(client: TestClient, create_item) -> None:
    item = create_item(1, "パソコン", 12, note="初期在庫")

    body = client.get(f"/items/{item['id']}/movements").json()
    assert body["total"] == 1
    movement = body["items"][0]
    assert movement["reason"] == "initial"
    assert movement["delta"] == 12
    assert movement["quantity_after"] == 12
    assert movement["note"] == "初期在庫"
    assert movement["product_id"] == 1
    assert movement["product_name"] == "パソコン"


def test_create_item_without_quantity_has_no_movement(client: TestClient, create_item) -> None:
    item = create_item(1, "パソコン")
    assert item["quantity"] == 0

    body = client.get(f"/items/{item['id']}/movements").json()
    assert body["total"] == 0
    assert body["items"] == []


def test_create_item_duplicate_product_id_is_409(client: TestClient, create_item) -> None:
    create_item(1, "パソコン", 3)

    response = client.post("/items", json={"product_id": 1, "product_name": "別名", "quantity": 1})
    assert response.status_code == 409, response.text
    assert "1" in response.json()["detail"]

    # 失敗しても既存の在庫は変化しない
    assert client.get("/items").json()["total"] == 1
    assert client.get("/items").json()["items"][0]["quantity"] == 3


def test_create_item_strips_product_name(client: TestClient) -> None:
    response = client.post("/items", json={"product_id": 1, "product_name": "  パソコン  "})
    assert response.status_code == 201, response.text
    assert response.json()["product_name"] == "パソコン"


def test_item_not_found(client: TestClient) -> None:
    assert client.get("/items/9999").status_code == 404
    assert client.put("/items/9999", json={"product_name": "パソコン"}).status_code == 404
    assert client.delete("/items/9999").status_code == 404
    assert client.get("/items/9999/movements").status_code == 404


# --- 在庫数は PUT では変更できない --------------------------------------


def test_update_item_cannot_change_quantity(client: TestClient, create_item) -> None:
    """在庫数は必ず履歴を残すため、PUT /items/{id} では変更できない."""
    item = create_item(1, "パソコン", 10)

    response = client.put(f"/items/{item['id']}", json={"quantity": 999})
    assert response.status_code == 200, response.text
    assert response.json()["quantity"] == 10  # quantity は無視される

    # 製品名と同時に送っても在庫数は変わらない
    response = client.put(
        f"/items/{item['id']}", json={"product_name": "ノートパソコン", "quantity": 0}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["product_name"] == "ノートパソコン"
    assert body["quantity"] == 10

    assert client.get(f"/items/{item['id']}").json()["quantity"] == 10
    # 履歴も増えていない(登録時の initial の 1 件だけ)
    assert client.get(f"/items/{item['id']}/movements").json()["total"] == 1


# --- バリデーション -----------------------------------------------------


def test_create_item_negative_quantity_is_422(client: TestClient) -> None:
    response = client.post(
        "/items", json={"product_id": 1, "product_name": "パソコン", "quantity": -1}
    )
    assert response.status_code == 422, response.text


def test_create_item_empty_product_name_is_422(client: TestClient) -> None:
    response = client.post("/items", json={"product_id": 1, "product_name": "", "quantity": 1})
    assert response.status_code == 422, response.text

    response = client.post("/items", json={"product_id": 1, "product_name": "   ", "quantity": 1})
    assert response.status_code == 422, response.text


def test_create_item_missing_product_id_is_422(client: TestClient) -> None:
    response = client.post("/items", json={"product_name": "パソコン"})
    assert response.status_code == 422, response.text


def test_update_item_empty_product_name_is_422(client: TestClient, create_item) -> None:
    item = create_item(1, "パソコン", 1)
    assert client.put(f"/items/{item['id']}", json={"product_name": ""}).status_code == 422


def test_list_items_invalid_query_is_422(client: TestClient) -> None:
    assert client.get("/items", params={"sort": "unknown"}).status_code == 422
    assert client.get("/items", params={"limit": 0}).status_code == 422
    assert client.get("/items", params={"limit": 201}).status_code == 422
    assert client.get("/items", params={"offset": -1}).status_code == 422
    assert client.get("/items", params={"min_quantity": -1}).status_code == 422
    assert client.get("/items", params={"max_quantity": -1}).status_code == 422


# --- 検索・絞り込み -----------------------------------------------------


def test_list_items_returns_all(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items").json()
    assert body["total"] == 5
    assert len(body["items"]) == 5


def test_min_quantity_includes_boundary(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items", params={"min_quantity": 10}).json()
    assert body["total"] == 3
    assert "パソコン" in _names(body)  # 在庫 10 ちょうどが含まれる
    assert "マウス" not in _names(body)


def test_max_quantity_includes_boundary(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items", params={"max_quantity": 10}).json()
    assert body["total"] == 3
    assert sorted(_names(body)) == sorted(["パソコン", "マウス", "椅子"])


def test_quantity_range(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items", params={"min_quantity": 5, "max_quantity": 25}).json()
    assert body["total"] == 3
    assert sorted(_names(body)) == sorted(["パソコン", "マウス", "キーボード"])


def test_out_of_stock_only(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items", params={"max_quantity": 0}).json()
    assert _names(body) == ["椅子"]


def test_quantity_range_without_match(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items", params={"min_quantity": 100}).json()
    assert body["total"] == 0
    assert body["items"] == []


def test_filter_by_product_id(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items", params={"product_id": 3}).json()
    assert body["total"] == 1
    assert _names(body) == ["キーボード"]

    assert client.get("/items", params={"product_id": 999}).json()["total"] == 0


def test_filter_by_product_name_is_partial_match(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items", params={"product_name": "ボード"}).json()
    assert _names(body) == ["キーボード"]

    body = client.get("/items", params={"product_name": "ウス"}).json()
    assert _names(body) == ["マウス"]

    assert client.get("/items", params={"product_name": "存在しない製品"}).json()["total"] == 0


def test_filter_by_product_name_escapes_like_wildcard(client: TestClient, create_item) -> None:
    create_item(1, "パソコン", 1)
    create_item(2, "100%ジュース", 1)

    body = client.get("/items", params={"product_name": "%"}).json()
    assert _names(body) == ["100%ジュース"]  # % はワイルドカードとして扱われない


def test_sort_quantity_asc_and_desc(client: TestClient, sample_items: dict) -> None:
    asc = client.get("/items", params={"sort": "quantity_asc"}).json()
    assert _quantities(asc) == [0, 5, 10, 25, 40]

    desc = client.get("/items", params={"sort": "quantity_desc"}).json()
    assert _quantities(desc) == [40, 25, 10, 5, 0]


def test_sort_by_id_is_default(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items").json()
    ids = [item["id"] for item in body["items"]]
    assert ids == sorted(ids)


def test_sort_by_product_id(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items", params={"sort": "product_id"}).json()
    assert [item["product_id"] for item in body["items"]] == [1, 2, 3, 4, 5]


def test_sort_by_name(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items", params={"sort": "name"}).json()
    assert _names(body) == sorted(_names(body))


def test_sort_newest_returns_latest_first(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items", params={"sort": "newest"}).json()
    ids = [item["id"] for item in body["items"]]
    assert ids == sorted(ids, reverse=True)


def test_sort_updated_returns_recently_updated_first(
    client: TestClient, sample_items: dict
) -> None:
    item_id = sample_items["パソコン"]["id"]
    assert client.put(f"/items/{item_id}", json={"product_name": "ノートパソコン"}).status_code == 200

    body = client.get("/items", params={"sort": "updated"}).json()
    assert body["items"][0]["id"] == item_id


def test_limit_and_offset(client: TestClient, sample_items: dict) -> None:
    first = client.get("/items", params={"sort": "quantity_asc", "limit": 2}).json()
    assert first["total"] == 5  # total は limit の影響を受けない
    assert _quantities(first) == [0, 5]

    second = client.get("/items", params={"sort": "quantity_asc", "limit": 2, "offset": 2}).json()
    assert second["total"] == 5
    assert _quantities(second) == [10, 25]

    last = client.get("/items", params={"sort": "quantity_asc", "limit": 2, "offset": 4}).json()
    assert _quantities(last) == [40]

    beyond = client.get("/items", params={"sort": "quantity_asc", "offset": 10}).json()
    assert beyond["total"] == 5
    assert beyond["items"] == []


def test_total_is_filtered_count(client: TestClient, sample_items: dict) -> None:
    body = client.get("/items", params={"min_quantity": 5, "limit": 1}).json()
    assert body["total"] == 4  # 絞り込み後の件数
    assert len(body["items"]) == 1


# --- 変動履歴との連動 ---------------------------------------------------


def test_item_movements_are_newest_first(client: TestClient, create_item, move_stock) -> None:
    item = create_item(1, "パソコン")
    move_stock(1, "パソコン", 10, reason="purchase", occurred_at="2026-08-10T09:00:00")
    move_stock(1, "パソコン", -4, reason="sale", occurred_at="2026-08-15T09:00:00")

    body = client.get(f"/items/{item['id']}/movements").json()
    assert body["total"] == 2
    assert [movement["delta"] for movement in body["items"]] == [-4, 10]  # 既定は新しい順

    asc = client.get(f"/items/{item['id']}/movements", params={"sort": "occurred_asc"}).json()
    assert [movement["delta"] for movement in asc["items"]] == [10, -4]

    paged = client.get(f"/items/{item['id']}/movements", params={"limit": 1, "offset": 1}).json()
    assert paged["total"] == 2
    assert [movement["delta"] for movement in paged["items"]] == [10]


def test_item_movements_only_contain_own_history(client: TestClient, create_item) -> None:
    pc = create_item(1, "パソコン", 10)
    mouse = create_item(2, "マウス", 5)

    body = client.get(f"/items/{pc['id']}/movements").json()
    assert body["total"] == 1
    assert body["items"][0]["item_id"] == pc["id"]
    assert client.get(f"/items/{mouse['id']}/movements").json()["total"] == 1


def test_deleting_item_removes_its_movements(client: TestClient, create_item, move_stock) -> None:
    item = create_item(1, "パソコン", 10)
    move_stock(1, "パソコン", -2, reason="sale")
    assert client.get("/movements").json()["total"] == 2

    assert client.delete(f"/items/{item['id']}").status_code == 200

    # 履歴も一緒に消える
    assert client.get("/movements").json()["total"] == 0
    assert client.get("/movements", params={"product_id": 1}).json()["total"] == 0
    assert client.get(f"/items/{item['id']}/movements").status_code == 404
    assert client.get("/stats").json()["movement_count"] == 0
