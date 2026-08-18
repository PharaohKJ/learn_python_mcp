"""タグエンドポイント(/tags)のテスト."""

from __future__ import annotations

from fastapi.testclient import TestClient


def _tag_names(product: dict) -> list[str]:
    return sorted(tag["name"] for tag in product["tags"])


# --- CRUD ---------------------------------------------------------------


def test_create_get_update_delete_tag(client: TestClient) -> None:
    created = client.post("/tags", json={"name": "機材", "description": "仕事で使う機材"})
    assert created.status_code == 201, created.text
    tag = created.json()
    tag_id = tag["id"]
    assert tag["name"] == "機材"
    assert tag["description"] == "仕事で使う機材"

    fetched = client.get(f"/tags/{tag_id}")
    assert fetched.status_code == 200
    assert fetched.json() == tag

    updated = client.put(f"/tags/{tag_id}", json={"name": "備品"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "備品"
    assert updated.json()["description"] == "仕事で使う機材"  # 未指定の項目は保持される

    deleted = client.delete(f"/tags/{tag_id}")
    assert deleted.status_code == 200
    assert str(tag_id) in deleted.json()["detail"]
    assert client.get(f"/tags/{tag_id}").status_code == 404


def test_create_tag_without_description(client: TestClient) -> None:
    tag = client.post("/tags", json={"name": "家具"}).json()
    assert tag["description"] is None


def test_list_tags_is_sorted_by_name(client: TestClient) -> None:
    for name in ["パソコン", "家具", "機材"]:
        assert client.post("/tags", json={"name": name}).status_code == 201

    body = client.get("/tags").json()
    assert body["total"] == 3
    names = [tag["name"] for tag in body["items"]]
    assert names == sorted(names)


def test_list_tags_partial_match(client: TestClient) -> None:
    for name in ["周辺機器", "機材", "家具"]:
        client.post("/tags", json={"name": name})

    body = client.get("/tags", params={"q": "機"}).json()
    assert body["total"] == 2
    assert sorted(tag["name"] for tag in body["items"]) == sorted(["周辺機器", "機材"])

    empty = client.get("/tags", params={"q": "存在しない"}).json()
    assert empty["total"] == 0
    assert empty["items"] == []


def test_tag_not_found(client: TestClient) -> None:
    assert client.get("/tags/9999").status_code == 404
    assert client.put("/tags/9999", json={"name": "なにか"}).status_code == 404
    assert client.delete("/tags/9999").status_code == 404


# --- 一意制約 -----------------------------------------------------------


def test_create_duplicate_tag_is_409(client: TestClient) -> None:
    assert client.post("/tags", json={"name": "機材"}).status_code == 201

    duplicated = client.post("/tags", json={"name": "機材"})
    assert duplicated.status_code == 409, duplicated.text
    assert "機材" in duplicated.json()["detail"]

    assert client.get("/tags").json()["total"] == 1


def test_create_tag_duplicating_auto_created_tag_is_409(client: TestClient, create_product) -> None:
    create_product("パソコン", 100000, tags=["機材"])

    duplicated = client.post("/tags", json={"name": "機材"})
    assert duplicated.status_code == 409, duplicated.text


def test_rename_tag_to_existing_name_is_409(client: TestClient) -> None:
    first = client.post("/tags", json={"name": "機材"}).json()
    client.post("/tags", json={"name": "家具"})

    conflict = client.put(f"/tags/{first['id']}", json={"name": "家具"})
    assert conflict.status_code == 409, conflict.text
    assert client.get(f"/tags/{first['id']}").json()["name"] == "機材"


def test_rename_tag_to_same_name_is_allowed(client: TestClient) -> None:
    tag = client.post("/tags", json={"name": "機材"}).json()

    response = client.put(f"/tags/{tag['id']}", json={"name": "機材"})
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "機材"


# --- バリデーション -----------------------------------------------------


def test_create_tag_empty_name_is_422(client: TestClient) -> None:
    assert client.post("/tags", json={"name": ""}).status_code == 422


def test_create_tag_missing_name_is_422(client: TestClient) -> None:
    assert client.post("/tags", json={"description": "名前なし"}).status_code == 422


def test_update_tag_empty_name_is_422(client: TestClient) -> None:
    tag = client.post("/tags", json={"name": "機材"}).json()
    assert client.put(f"/tags/{tag['id']}", json={"name": ""}).status_code == 422


# --- 商品との関連(中間テーブルの CASCADE) -----------------------------


def test_deleting_tag_keeps_products_and_removes_relation(client: TestClient, create_product) -> None:
    pc = create_product("パソコン", 100000, tags=["機材", "パソコン"])
    mouse = create_product("マウス", 3000, tags=["機材", "周辺機器"])

    tags = {tag["name"]: tag["id"] for tag in client.get("/tags").json()["items"]}
    assert client.delete(f"/tags/{tags['機材']}").status_code == 200

    # 商品自体は残る
    assert client.get("/products").json()["total"] == 2

    # 商品のタグ一覧からは消える(中間テーブルの行が CASCADE で削除される)
    assert _tag_names(client.get(f"/products/{pc['id']}").json()) == ["パソコン"]
    assert _tag_names(client.get(f"/products/{mouse['id']}").json()) == ["周辺機器"]

    # 削除したタグでは絞り込めなくなる
    assert client.get("/products", params={"tag": "機材"}).json()["total"] == 0
    assert client.get("/products", params={"tag": "パソコン"}).json()["total"] == 1


def test_deleting_only_tag_leaves_product_without_tags(client: TestClient, create_product) -> None:
    product = create_product("椅子", 25000, tags=["家具"])

    tag_id = client.get("/tags").json()["items"][0]["id"]
    assert client.delete(f"/tags/{tag_id}").status_code == 200

    fetched = client.get(f"/products/{product['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["tags"] == []


def test_renaming_tag_is_reflected_in_products(client: TestClient, create_product) -> None:
    product = create_product("パソコン", 100000, tags=["機材"])

    tag_id = client.get("/tags").json()["items"][0]["id"]
    assert client.put(f"/tags/{tag_id}", json={"name": "備品"}).status_code == 200

    assert _tag_names(client.get(f"/products/{product['id']}").json()) == ["備品"]
    assert client.get("/products", params={"tag": "備品"}).json()["total"] == 1


def test_tag_is_reused_between_products(client: TestClient, create_product) -> None:
    create_product("パソコン", 100000, tags=["機材"])
    create_product("マウス", 3000, tags=["機材"])

    tags = client.get("/tags").json()
    assert tags["total"] == 1
    assert client.get("/products", params={"tag": "機材"}).json()["total"] == 2
