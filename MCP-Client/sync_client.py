"""同期コードから MCP サーバー群を使うためのブリッジ.

MCP の接続は asyncio 前提だが、テストや素朴なスクリプトからは同期的に呼びたいことがある。
`SyncMCPSession` は専用スレッドでイベントループを動かし続け、その上で接続を維持したまま
同期メソッドとしてツールを呼び出せるようにする
(テストごとに `asyncio.run` すると接続を張ったタスクと別タスクになり、接続を維持できない)。

使い方:
    with SyncMCPSession([product_spec, inventory_spec]) as session:
        session.call("search_products", {"min_price": 10000}, server="product")
        session.client("inventory").tool_names
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Coroutine, Sequence
from typing import Any

from mcp_client import MCPClient, ServerSpec, connect_all

DEFAULT_START_TIMEOUT = 60.0
DEFAULT_CALL_TIMEOUT = 30.0


class SyncMCPSession:
    """バックグラウンドスレッド上で MCP 接続を維持し、同期的に呼び出せるようにする."""

    def __init__(
        self,
        specs: Sequence[ServerSpec],
        *,
        quiet: bool = True,
        start_timeout: float = DEFAULT_START_TIMEOUT,
    ) -> None:
        self._specs = list(specs)
        self._quiet = quiet
        self._start_timeout = start_timeout
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: list[MCPClient] = []
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._thread_main, name="mcp-sync-session", daemon=True)

    # --- ライフサイクル ---

    def start(self) -> "SyncMCPSession":
        self._thread.start()
        if not self._ready.wait(self._start_timeout):
            raise RuntimeError("MCP サーバーへの接続がタイムアウトしました")
        if self._error is not None:
            raise self._error
        return self

    def stop(self, timeout: float = 15.0) -> None:
        if self._loop is not None and self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout)

    def __enter__(self) -> "SyncMCPSession":
        return self.start()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._async_main())
        except BaseException as exc:  # noqa: BLE001  接続失敗を呼び出し側へ伝える
            self._error = exc
        finally:
            self._ready.set()

    async def _async_main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        async with connect_all(self._specs, quiet=self._quiet) as clients:
            self._clients = clients
            self._ready.set()
            await self._stop.wait()

    # --- 同期 API ---

    @property
    def clients(self) -> list[MCPClient]:
        return list(self._clients)

    def client(self, name: str) -> MCPClient:
        for client in self._clients:
            if client.name == name:
                return client
        raise KeyError(f"MCP サーバー '{name}' には接続していません")

    def run(self, coro: Coroutine[Any, Any, Any], *, timeout: float = DEFAULT_CALL_TIMEOUT) -> Any:
        """接続を維持しているイベントループ上で coroutine を実行する."""
        if self._loop is None:
            raise RuntimeError("MCP セッションが開始されていません")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def call(
        self,
        tool: str,
        arguments: dict[str, Any] | None = None,
        *,
        server: str | None = None,
        timeout: float = DEFAULT_CALL_TIMEOUT,
    ) -> Any:
        """ツールを同期的に呼び出す(server 省略時はツール名から接続先を解決する)."""
        target = self.client(server) if server is not None else self._resolve(tool)
        return self.run(target.call(tool, arguments), timeout=timeout)

    def _resolve(self, tool: str) -> MCPClient:
        matched = [client for client in self._clients if client.find_tool(tool) is not None]
        if not matched:
            raise KeyError(f"ツール '{tool}' を公開しているサーバーがありません")
        if len(matched) > 1:
            names = ", ".join(client.name for client in matched)
            raise KeyError(f"ツール '{tool}' は複数のサーバーにあります({names}). server を指定してください")
        return matched[0]
