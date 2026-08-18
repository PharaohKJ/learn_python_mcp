"""テスト共通設定(一時 SQLite を使った FastAPI TestClient の提供)."""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

# Inventory-Web-Service ディレクトリを import パスに追加して `from inventory_app...` を可能にする
WEBSERVICE_DIR = Path(__file__).resolve().parent.parent
if str(WEBSERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(WEBSERVICE_DIR))

# inventory_app.database は import 時に INVENTORY_DATABASE_URL を読むため、inventory_app の import より先に設定する
TMP_DIR = tempfile.mkdtemp(prefix="inventory-tests-")
TEST_DB_PATH = Path(TMP_DIR) / "test_inventory.db"
os.environ["INVENTORY_DATABASE_URL"] = f"sqlite:///{TEST_DB_PATH}"

from fastapi.testclient import TestClient  # noqa: E402

from inventory_app import models  # noqa: E402
from inventory_app.database import DATABASE_URL, engine, init_db  # noqa: E402
from inventory_app.main import app as fastapi_app  # noqa: E402

assert DATABASE_URL == f"sqlite:///{TEST_DB_PATH}", "テストが本番 DB を指しています"


def pytest_sessionfinish(session, exitstatus) -> None:  # noqa: ANN001, ARG001
    """テスト用の一時ディレクトリを片付ける."""
    shutil.rmtree(TMP_DIR, ignore_errors=True)


def _reset_tables() -> None:
    """全テーブルを空にしてクリーンな状態に戻す."""
    with engine.begin() as conn:
        conn.execute(models.StockMovement.__table__.delete())
        conn.execute(models.InventoryItem.__table__.delete())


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


@pytest.fixture(scope="session")
def seed_module():
    """seed_data.py をファイルパス指定で読み込む.

    商品カタログ側にも同名の seed_data.py があるため、名前で import せず
    衝突しないモジュール名(inventory_seed_data)で読み込む。
    """
    spec = importlib.util.spec_from_file_location(
        "inventory_seed_data", WEBSERVICE_DIR / "seed_data.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def create_item(client: TestClient):
    """在庫アイテムを1件登録して応答 JSON を返すヘルパー."""

    def _create(
        product_id: int,
        product_name: str,
        quantity: int = 0,
        *,
        note: str | None = None,
    ) -> dict:
        response = client.post(
            "/items",
            json={
                "product_id": product_id,
                "product_name": product_name,
                "quantity": quantity,
                "note": note,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    return _create


@pytest.fixture
def move_stock(client: TestClient):
    """在庫を増減させて応答 JSON を返すヘルパー."""

    def _move(
        product_id: int,
        product_name: str,
        delta: int,
        *,
        reason: str | None = None,
        note: str | None = None,
        occurred_at: str | None = None,
    ) -> dict:
        response = client.post(
            "/movements",
            json={
                "product_id": product_id,
                "product_name": product_name,
                "delta": delta,
                "reason": reason,
                "note": note,
                "occurred_at": occurred_at,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    return _move


#: 検索系テストで共有する在庫データ (product_id, 製品名, 在庫数)
SAMPLE_ITEMS: list[tuple[int, str, int]] = [
    (1, "パソコン", 10),
    (2, "マウス", 5),
    (3, "キーボード", 25),
    (4, "椅子", 0),
    (5, "机", 40),
]


@pytest.fixture
def sample_items(create_item) -> dict[str, dict]:
    """検索テスト用の在庫アイテムを登録し、製品名をキーにした辞書を返す."""
    created: dict[str, dict] = {}
    for product_id, product_name, quantity in SAMPLE_ITEMS:
        created[product_name] = create_item(product_id, product_name, quantity)
    return created


#: 日付検索テストで共有する変動データ (product_id, 製品名, 増減数, 理由, 変動日時)
SAMPLE_MOVEMENTS: list[tuple[int, str, int, str, str]] = [
    (1, "パソコン", 10, "purchase", "2026-08-10T09:00:00"),
    (1, "パソコン", -3, "sale", "2026-08-15T12:30:00"),
    (2, "マウス", 20, "purchase", "2026-08-18T23:30:00"),
    (2, "マウス", -5, "sale", "2026-08-20T08:00:00"),
    (3, "キーボード", 7, "return", "2026-08-25T15:45:00"),
]


@pytest.fixture
def sample_movements(move_stock) -> list[dict]:
    """日付検索テスト用の変動履歴を登録し、登録順の応答 JSON を返す."""
    return [
        move_stock(product_id, product_name, delta, reason=reason, occurred_at=occurred_at)
        for product_id, product_name, delta, reason, occurred_at in SAMPLE_MOVEMENTS
    ]
