"""在庫管理 MCP サーバーのエンドツーエンドテスト用の共通設定.

流れ:
  1. 一時ディレクトリの SQLite を INVENTORY_DATABASE_URL に指定して Inventory-Web-Service(uvicorn)を空きポートで起動する
  2. Inventory-Web-Service/seed_data.py の seed(do_reset=True) を同じ DB に対して実行してサンプルデータを入れる
  3. MCP-Client の SyncMCPSession で MCP サーバー(子プロセス)に接続する

MCP サーバーの起動はコストが高いので、接続はセッションスコープで 1 回だけ行う。
期待値はハードコードせず、REST API を直接叩いて得たオラクルと突き合わせる。
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
CLIENT_DIR = PROJECT_ROOT / "MCP-Client"
WEBSERVICE_DIR = PROJECT_ROOT / "Inventory-Web-Service"
SEED_SCRIPT = WEBSERVICE_DIR / "seed_data.py"
SERVER_SCRIPT = PROJECT_ROOT / "Inventory-MCP-Server" / "server.py"

if str(CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(CLIENT_DIR))

from mcp_client import ServerSpec  # noqa: E402
from sync_client import SyncMCPSession  # noqa: E402

STARTUP_TIMEOUT = 40.0
CALL_TIMEOUT = 30.0

#: 一覧系 API を全件取れるようにするための取得件数 (REST の上限)
FETCH_ALL = 200


def _free_port() -> int:
    """OS に空きポートを 1 つ払い出してもらう."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_health(base_url: str, process: subprocess.Popen[bytes], timeout: float) -> None:
    """/health が 200 を返すまでポーリングする."""
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Web サービスが終了しました (exit={process.returncode})")
        try:
            response = httpx.get(f"{base_url}/health", timeout=2.0)
            if response.status_code == 200:
                return
        except httpx.HTTPError as exc:
            last_error = exc
        time.sleep(0.2)
    raise RuntimeError(f"Web サービス ({base_url}) が起動しませんでした: {last_error}")


@pytest.fixture(scope="session")
def inventory_api() -> Iterator[str]:
    """一時 SQLite を使う Inventory-Web-Service を起動し、ベース URL を返す."""
    tmp_dir = tempfile.mkdtemp(prefix="inventory-mcp-tests-")
    db_path = Path(tmp_dir) / "inventory.db"
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"

    env = {**os.environ, "INVENTORY_DATABASE_URL": f"sqlite:///{db_path}"}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "inventory_app.main:app",
            "--app-dir",
            str(WEBSERVICE_DIR),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_health(base_url, process, STARTUP_TIMEOUT)

        # サンプルデータ投入 (同じ INVENTORY_DATABASE_URL を見る別プロセスで seed(do_reset=True) を実行)
        seeded = subprocess.run(
            [sys.executable, str(SEED_SCRIPT), "--reset"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert seeded.returncode == 0, f"サンプルデータの投入に失敗しました: {seeded.stderr}"

        yield base_url
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        shutil.rmtree(tmp_dir, ignore_errors=True)


class InventoryMCP:
    """テストから同期的に在庫管理 MCP サーバーのツールを呼ぶための薄いラッパ."""

    def __init__(self, session: SyncMCPSession) -> None:
        self._session = session

    @property
    def tools(self) -> list[Any]:
        return list(self._session.client("inventory").tools)

    @property
    def tool_names(self) -> list[str]:
        return list(self._session.client("inventory").tool_names)

    def find_tool(self, name: str) -> Any:
        return self._session.client("inventory").find_tool(name)

    def call(self, name: str, arguments: dict[str, Any] | None = None, *, timeout: float = CALL_TIMEOUT) -> Any:
        """MCP ツールを同期的に呼び出す. 失敗時は RuntimeError が伝播する."""
        return self._session.call(name, arguments, server="inventory", timeout=timeout)


@pytest.fixture(scope="session")
def mcp_client(inventory_api: str) -> Iterator[InventoryMCP]:
    """MCP サーバーを 1 回だけ起動して使い回すクライアント."""
    spec = ServerSpec(
        name="inventory",
        script=SERVER_SCRIPT,
        title="在庫管理",
        env={"INVENTORY_API_BASE_URL": inventory_api},
    )
    with SyncMCPSession([spec], start_timeout=STARTUP_TIMEOUT) as session:
        yield InventoryMCP(session)


@pytest.fixture(scope="session")
def rest_client(inventory_api: str) -> Iterator[httpx.Client]:
    """期待値を組み立てるために REST API を直接叩くクライアント."""
    with httpx.Client(base_url=inventory_api, timeout=10.0) as client:
        yield client


def fetch_items(client: httpx.Client, **params: Any) -> list[dict[str, Any]]:
    """REST から在庫アイテムを取得する (期待値計算用のオラクル)."""
    response = client.get("/items", params={"limit": FETCH_ALL, **params})
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def fetch_movements(client: httpx.Client, **params: Any) -> list[dict[str, Any]]:
    """REST から変動履歴を取得する (期待値計算用のオラクル)."""
    response = client.get("/movements", params={"limit": FETCH_ALL, **params})
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def fetch_stats(client: httpx.Client) -> dict[str, Any]:
    """REST から統計情報を取得する (期待値計算用のオラクル)."""
    response = client.get("/stats")
    assert response.status_code == 200, response.text
    return dict(response.json())


@pytest.fixture
def all_items(rest_client: httpx.Client) -> list[dict[str, Any]]:
    """その時点の全在庫アイテム (テストごとに取り直す)."""
    return fetch_items(rest_client)


@pytest.fixture
def all_movements(rest_client: httpx.Client) -> list[dict[str, Any]]:
    """その時点の全変動履歴 (テストごとに取り直す)."""
    return fetch_movements(rest_client)


@pytest.fixture(scope="session", autouse=True)
def baseline_stats(rest_client: httpx.Client) -> dict[str, Any]:
    """サンプルデータ投入直後の統計 (CRUD 後に元に戻ったか確認するための基準値).

    autouse にして最初のテストが動く前に記録し、テスト中の変更が混ざらないようにする。
    """
    return fetch_stats(rest_client)


@pytest.fixture
def unused_product_id(rest_client: httpx.Client) -> int:
    """まだ在庫登録されていない product_id を払い出す."""
    used = {item["product_id"] for item in fetch_items(rest_client)}
    candidate = 9001
    while candidate in used:
        candidate += 1
    return candidate
