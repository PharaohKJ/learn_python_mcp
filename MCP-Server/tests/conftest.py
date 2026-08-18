"""MCP サーバーのエンドツーエンドテスト用の共通設定.

流れ:
  1. 一時ディレクトリの SQLite を CATALOG_DATABASE_URL に指定して WebService(uvicorn)を空きポートで起動する
  2. WebService/seed_data.py の seed(do_reset=True) を同じ DB に対して実行してサンプルデータを入れる
  3. MCP-Client/catalog_client.connect() で MCP サーバー(子プロセス)に接続する

MCP サーバーの起動はコストが高いので、接続はセッションスコープで 1 回だけ行う。
pytest-asyncio が無いため、専用スレッド上で 1 つのイベントループを動かし続け、
同期テストからは `mcp_client.call(...)` で呼び出す形にしている
(テストごとに asyncio.run すると接続を張ったタスクと別タスクになり接続を維持できない)。
"""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
CLIENT_DIR = PROJECT_ROOT / "MCP-Client"
WEBSERVICE_DIR = PROJECT_ROOT / "WebService"
SEED_SCRIPT = WEBSERVICE_DIR / "seed_data.py"

if str(CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(CLIENT_DIR))

from catalog_client import connect  # noqa: E402

STARTUP_TIMEOUT = 40.0
CALL_TIMEOUT = 30.0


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
def catalog_api() -> Iterator[str]:
    """一時 SQLite を使う WebService を起動し、ベース URL を返す."""
    tmp_dir = tempfile.mkdtemp(prefix="mcp-server-tests-")
    db_path = Path(tmp_dir) / "catalog.db"
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"

    env = {**os.environ, "CATALOG_DATABASE_URL": f"sqlite:///{db_path}"}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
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

        # サンプルデータ投入 (同じ CATALOG_DATABASE_URL を見る別プロセスで seed(do_reset=True) を実行)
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


class MCPClientRunner:
    """専用スレッドのイベントループ上で MCP 接続を維持し、同期的に呼び出せるようにする."""

    def __init__(self, api_base_url: str) -> None:
        self._api_base_url = api_base_url
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: Any = None
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._thread_main, name="mcp-client-loop", daemon=True)

    # --- ライフサイクル ---

    def start(self, timeout: float = STARTUP_TIMEOUT) -> None:
        self._thread.start()
        if not self._ready.wait(timeout):
            raise RuntimeError("MCP サーバーへの接続がタイムアウトしました")
        if self._error is not None:
            raise self._error

    def stop(self, timeout: float = 15.0) -> None:
        if self._loop is not None and self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout)

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._async_main())
        except BaseException as exc:  # noqa: BLE001  接続失敗をメインスレッドに伝える
            self._error = exc
        finally:
            self._ready.set()

    async def _async_main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        async with connect(api_base_url=self._api_base_url) as client:
            self._client = client
            self._ready.set()
            await self._stop.wait()

    # --- テストから使う API ---

    @property
    def tools(self) -> list[Any]:
        return list(self._client.tools)

    @property
    def tool_names(self) -> list[str]:
        return list(self._client.tool_names)

    def call(self, name: str, arguments: dict[str, Any] | None = None, *, timeout: float = CALL_TIMEOUT) -> Any:
        """MCP ツールを同期的に呼び出す. 失敗時は RuntimeError が伝播する."""
        assert self._loop is not None, "MCP クライアントが起動していません"
        future = asyncio.run_coroutine_threadsafe(self._client.call(name, arguments), self._loop)
        return future.result(timeout)


@pytest.fixture(scope="session")
def mcp_client(catalog_api: str) -> Iterator[MCPClientRunner]:
    """MCP サーバーを 1 回だけ起動して使い回すクライアント."""
    runner = MCPClientRunner(catalog_api)
    runner.start()
    try:
        yield runner
    finally:
        runner.stop()


@pytest.fixture(scope="session")
def rest_client(catalog_api: str) -> Iterator[httpx.Client]:
    """期待値を組み立てるために REST API を直接叩くクライアント."""
    with httpx.Client(base_url=catalog_api, timeout=10.0) as client:
        yield client


@pytest.fixture(scope="session")
def all_products(rest_client: httpx.Client) -> list[dict[str, Any]]:
    """投入済みの全商品 (期待値計算用のオラクル)."""
    response = rest_client.get("/products", params={"limit": 200})
    assert response.status_code == 200, response.text
    return list(response.json()["items"])
