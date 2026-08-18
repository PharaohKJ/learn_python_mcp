"""MCP-Client のテスト共通設定.

MCP-Client ディレクトリを import パスに追加して `import mcp_client` などを可能にする。
テストでは Web サービスを起動せず、MCP サーバー(子プロセス)への接続と
ツール一覧の取得・呼び出しの振る舞いだけを確認する。
"""

from __future__ import annotations

import socket
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

CLIENT_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = CLIENT_DIR.parent
if str(CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(CLIENT_DIR))

from mcp_client import ServerSpec  # noqa: E402
from sync_client import SyncMCPSession  # noqa: E402

PRODUCT_SERVER = PROJECT_ROOT / "Product-MCP-Server" / "server.py"
INVENTORY_SERVER = PROJECT_ROOT / "Inventory-MCP-Server" / "server.py"


def closed_port() -> int:
    """誰も listen していないポート番号を返す(接続すると必ず失敗する)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="session")
def unreachable_urls() -> dict[str, str]:
    """Web サービスが居ないベース URL(接続エラーの確認に使う)."""
    return {
        "product": f"http://127.0.0.1:{closed_port()}",
        "inventory": f"http://127.0.0.1:{closed_port()}",
    }


@pytest.fixture(scope="session")
def specs(unreachable_urls: dict[str, str]) -> list[ServerSpec]:
    """商品カタログと在庫管理、2 台の MCP サーバーの起動設定."""
    return [
        ServerSpec(
            name="product",
            script=PRODUCT_SERVER,
            title="商品カタログ",
            env={"CATALOG_API_BASE_URL": unreachable_urls["product"]},
        ),
        ServerSpec(
            name="inventory",
            script=INVENTORY_SERVER,
            title="在庫管理",
            env={"INVENTORY_API_BASE_URL": unreachable_urls["inventory"]},
        ),
    ]


@pytest.fixture(scope="session")
def session(specs: list[ServerSpec]) -> Iterator[SyncMCPSession]:
    """2 台の MCP サーバーへ同時接続したセッション(セッション内で 1 回だけ起動)."""
    with SyncMCPSession(specs) as mcp_session:
        yield mcp_session
