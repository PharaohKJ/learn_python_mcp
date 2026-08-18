"""商品エンドポイント(/products)のテスト."""

from __future__ import annotations

from fastapi.testclient import TestClient


def _names(payload: dict) -> list[str]:
    return [item["name"] for item in payload["items"]]


def _tag_names(product: dict) -> list[str]:
    return sorted(tag["name"] for tag in product["tags"])


# --- メタ情報 -----------------------------------------------------------


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_stats_reflects_registered_products(client: TestClient, sample_products: dict) -> None:
    response = client.get("/stats")
    assert response.status_code == 200
    body = response.json()
    assert body["product_count"] == 5
    assert body["tag_count"] == 4  # 機材 / パソコン / 周辺機器 / 家具
    assert body["min_price"] == 3000
    assert body["max_price"] == 100000
    assert body["avg_price"] == (100000 + 3000 + 10000 + 25000 + 50000) / 5


# --- CRUD ---------------------------------------------------------------


def test_create_get_update_delete_product(client: TestClient) -> None:
    created = client.post(
        "/products",
        json={
            "name": "パソコン",
            "description": "高性能なノートパソコン",
            "price": 100000,
            "tags": ["機材", "パソコン"],
        },
    )
    assert created.status_code == 201, created.text
    product = created.json()
    product_id = product["id"]
    assert product["name"] == "パソコン"
    assert product["price"] == 100000
    assert _tag_names(product) == ["パソコン", "機材"]

    fetched = client.get(f"/products/{product_id}")
    assert fetched.status_code == 200
    assert fetched.json() == product

    # 部分更新: 値段だけ変更し、他の項目は保持される
    updated = client.put(f"/products/{product_id}", json={"price": 88000})
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["price"] == 88000
    assert body["name"] == "パソコン"
    assert body["description"] == "高性能なノートパソコン"
    assert _tag_names(body) == ["パソコン", "機材"]

    # tags を指定すると置き換えられる(存在しないタグは自動作成される)
    replaced = client.put(f"/products/{product_id}", json={"tags": ["家電"]})
    assert replaced.status_code == 200, replaced.text
    assert _tag_names(replaced.json()) == ["家電"]

    tag_names = [tag["name"] for tag in client.get("/tags").json()["items"]]
    assert "家電" in tag_names

    deleted = client.delete(f"/products/{product_id}")
    assert deleted.status_code == 200
    assert str(product_id) in deleted.json()["detail"]

    assert client.get(f"/products/{product_id}").status_code == 404


def test_create_product_creates_missing_tags(client: TestClient, create_product) -> None:
    create_product("マウス", 3000, tags=["機材", "周辺機器"])

    tags = client.get("/tags").json()
    assert tags["total"] == 2
    assert sorted(tag["name"] for tag in tags["items"]) == ["周辺機器", "機材"]


def test_create_product_without_tags(client: TestClient, create_product) -> None:
    product = create_product("ケーブル", 500)
    assert product["tags"] == []
    assert product["description"] is None


def test_product_not_found(client: TestClient) -> None:
    assert client.get("/products/9999").status_code == 404
    assert client.put("/products/9999", json={"price": 100}).status_code == 404
    assert client.delete("/products/9999").status_code == 404


# --- バリデーション -----------------------------------------------------


def test_create_product_negative_price_is_422(client: TestClient) -> None:
    response = client.post("/products", json={"name": "壊れた商品", "price": -1, "tags": []})
    assert response.status_code == 422, response.text


def test_create_product_empty_name_is_422(client: TestClient) -> None:
    response = client.post("/products", json={"name": "", "price": 1000, "tags": []})
    assert response.status_code == 422, response.text


def test_create_product_missing_price_is_422(client: TestClient) -> None:
    response = client.post("/products", json={"name": "値段なし"})
    assert response.status_code == 422, response.text


def test_update_product_invalid_values_are_422(client: TestClient, create_product) -> None:
    product = create_product("マウス", 3000)
    assert client.put(f"/products/{product['id']}", json={"price": -100}).status_code == 422
    assert client.put(f"/products/{product['id']}", json={"name": ""}).status_code == 422


def test_list_products_invalid_query_is_422(client: TestClient) -> None:
    assert client.get("/products", params={"sort": "unknown"}).status_code == 422
    assert client.get("/products", params={"limit": 0}).status_code == 422
    assert client.get("/products", params={"offset": -1}).status_code == 422
    assert client.get("/products", params={"min_price": -1}).status_code == 422


# --- 検索・絞り込み -----------------------------------------------------


def test_list_products_returns_all(client: TestClient, sample_products: dict) -> None:
    body = client.get("/products").json()
    assert body["total"] == 5
    assert len(body["items"]) == 5


def test_min_price_includes_boundary(client: TestClient, sample_products: dict) -> None:
    body = client.get("/products", params={"min_price": 10000}).json()
    assert body["total"] == 4
    assert "キーボード" in _names(body)  # 10000 円ちょうどの商品が含まれる
    assert "マウス" not in _names(body)


def test_max_price_includes_boundary(client: TestClient, sample_products: dict) -> None:
    body = client.get("/products", params={"max_price": 10000}).json()
    assert body["total"] == 2
    assert sorted(_names(body)) == sorted(["マウス", "キーボード"])


def test_price_range(client: TestClient, sample_products: dict) -> None:
    body = client.get("/products", params={"min_price": 10000, "max_price": 50000}).json()
    assert body["total"] == 3
    assert sorted(_names(body)) == sorted(["キーボード", "椅子", "机"])


def test_price_range_without_match(client: TestClient, sample_products: dict) -> None:
    body = client.get("/products", params={"min_price": 200000}).json()
    assert body["total"] == 0
    assert body["items"] == []


def test_filter_by_single_tag(client: TestClient, sample_products: dict) -> None:
    body = client.get("/products", params={"tag": "家具"}).json()
    assert body["total"] == 2
    assert sorted(_names(body)) == sorted(["椅子", "机"])


def test_filter_by_multiple_tags_is_or(client: TestClient, sample_products: dict) -> None:
    body = client.get("/products", params=[("tag", "パソコン"), ("tag", "家具")]).json()
    assert body["total"] == 3
    assert sorted(_names(body)) == sorted(["パソコン", "椅子", "机"])


def test_filter_by_multiple_tags_match_all(client: TestClient, sample_products: dict) -> None:
    params = [("tag", "機材"), ("tag", "周辺機器"), ("match_all_tags", "true")]
    body = client.get("/products", params=params).json()
    assert body["total"] == 2
    assert sorted(_names(body)) == sorted(["マウス", "キーボード"])

    params = [("tag", "機材"), ("tag", "家具"), ("match_all_tags", "true")]
    body = client.get("/products", params=params).json()
    assert body["total"] == 0


def test_filter_by_unknown_tag(client: TestClient, sample_products: dict) -> None:
    body = client.get("/products", params={"tag": "存在しないタグ"}).json()
    assert body["total"] == 0


def test_keyword_search_matches_name_and_description(client: TestClient, sample_products: dict) -> None:
    by_name = client.get("/products", params={"q": "椅子"}).json()
    assert _names(by_name) == ["椅子"]

    by_description = client.get("/products", params={"q": "昇降式"}).json()
    assert _names(by_description) == ["机"]

    # 名前と詳細の両方に跨って一致する
    both = client.get("/products", params={"q": "マウス"}).json()
    assert _names(both) == ["マウス"]

    nothing = client.get("/products", params={"q": "存在しない語"}).json()
    assert nothing["total"] == 0


def test_keyword_search_combined_with_price(client: TestClient, sample_products: dict) -> None:
    body = client.get("/products", params={"q": "パソコン", "max_price": 50000}).json()
    assert body["total"] == 0


def test_sort_price_asc_and_desc(client: TestClient, sample_products: dict) -> None:
    asc = client.get("/products", params={"sort": "price_asc"}).json()
    assert [item["price"] for item in asc["items"]] == [3000, 10000, 25000, 50000, 100000]

    desc = client.get("/products", params={"sort": "price_desc"}).json()
    assert [item["price"] for item in desc["items"]] == [100000, 50000, 25000, 10000, 3000]


def test_sort_by_id_is_default(client: TestClient, sample_products: dict) -> None:
    body = client.get("/products").json()
    ids = [item["id"] for item in body["items"]]
    assert ids == sorted(ids)


def test_limit_and_offset(client: TestClient, sample_products: dict) -> None:
    first = client.get("/products", params={"sort": "price_asc", "limit": 2}).json()
    assert first["total"] == 5  # total は limit の影響を受けない
    assert [item["price"] for item in first["items"]] == [3000, 10000]

    second = client.get("/products", params={"sort": "price_asc", "limit": 2, "offset": 2}).json()
    assert second["total"] == 5
    assert [item["price"] for item in second["items"]] == [25000, 50000]

    last = client.get("/products", params={"sort": "price_asc", "limit": 2, "offset": 4}).json()
    assert [item["price"] for item in last["items"]] == [100000]

    beyond = client.get("/products", params={"sort": "price_asc", "offset": 10}).json()
    assert beyond["total"] == 5
    assert beyond["items"] == []


def test_total_is_filtered_count(client: TestClient, sample_products: dict) -> None:
    body = client.get("/products", params={"tag": "機材", "limit": 1}).json()
    assert body["total"] == 3  # 絞り込み後の件数
    assert len(body["items"]) == 1


def test_deleting_product_keeps_tags(client: TestClient, create_product) -> None:
    product = create_product("マウス", 3000, tags=["機材"])
    assert client.delete(f"/products/{product['id']}").status_code == 200

    tags = client.get("/tags").json()
    assert [tag["name"] for tag in tags["items"]] == ["機材"]
    assert client.get("/products").json()["total"] == 0
