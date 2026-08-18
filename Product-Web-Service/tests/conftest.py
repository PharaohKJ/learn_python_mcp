"""テスト共通設定(一時 SQLite を使った FastAPI TestClient の提供)."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

# Product-Web-Service ディレクトリを import パスに追加して `from product_app...` を可能にする
WEBSERVICE_DIR = Path(__file__).resolve().parent.parent
if str(WEBSERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(WEBSERVICE_DIR))

# app.database は import 時に CATALOG_DATABASE_URL を読むため、app の import より先に設定する
TMP_DIR = tempfile.mkdtemp(prefix="catalog-tests-")
TEST_DB_PATH = Path(TMP_DIR) / "test_catalog.db"
os.environ["CATALOG_DATABASE_URL"] = f"sqlite:///{TEST_DB_PATH}"

from fastapi.testclient import TestClient  # noqa: E402

from product_app import models  # noqa: E402
from product_app.database import DATABASE_URL, engine, init_db  # noqa: E402
from product_app.main import app as fastapi_app  # noqa: E402

assert DATABASE_URL == f"sqlite:///{TEST_DB_PATH}", "テストが本番 DB を指しています"


def pytest_sessionfinish(session, exitstatus) -> None:  # noqa: ANN001, ARG001
    """テスト用の一時ディレクトリを片付ける."""
    shutil.rmtree(TMP_DIR, ignore_errors=True)


def _reset_tables() -> None:
    """全テーブルを空にしてクリーンな状態に戻す."""
    with engine.begin() as conn:
        conn.execute(models.product_tags.delete())
        conn.execute(models.Product.__table__.delete())
        conn.execute(models.Tag.__table__.delete())


@pytest.fixture(scope="session", autouse=True)
def _create_schema() -> None:
    """セッション開始時にテーブルを作成する."""
    init_db()


@pytest.fixture
def client(_create_schema: None) -> Iterator[TestClient]:
    """テスト関数ごとに空の DB を持つ TestClient を返す."""
    _reset_tables()
    with TestClient(fastapi_app) as test_client:
        yield test_client
    _reset_tables()


@pytest.fixture
def create_product(client: TestClient):
    """商品を1件登録して応答 JSON を返すヘルパー."""

    def _create(
        name: str,
        price: int,
        *,
        description: str | None = None,
        tags: list[str] | None = None,
    ) -> dict:
        response = client.post(
            "/products",
            json={
                "name": name,
                "description": description,
                "price": price,
                "tags": tags or [],
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    return _create


#: 検索系テストで共有する商品データ (名前, 値段, 詳細, タグ)
SAMPLE_PRODUCTS: list[tuple[str, int, str, list[str]]] = [
    ("パソコン", 100000, "高性能なノートパソコン", ["機材", "パソコン"]),
    ("マウス", 3000, "静音タイプのワイヤレスマウス", ["機材", "周辺機器"]),
    ("キーボード", 10000, "メカニカル方式のキーボード", ["機材", "周辺機器"]),
    ("椅子", 25000, "腰にやさしいワークチェア", ["家具"]),
    ("机", 50000, "昇降式のデスク", ["家具"]),
]


@pytest.fixture
def sample_products(create_product) -> dict[str, dict]:
    """検索テスト用の商品を登録し、商品名をキーにした辞書を返す."""
    created: dict[str, dict] = {}
    for name, price, description, tags in SAMPLE_PRODUCTS:
        created[name] = create_product(name, price, description=description, tags=tags)
    return created
