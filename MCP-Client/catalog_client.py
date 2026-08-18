"""MCP サーバー(商品カタログ)への接続をまとめたヘルパー.

MCP-Server/server.py を子プロセスとして起動し、stdio トランスポート経由でツールを呼び出す。
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp import StdioServerParameters
from mcp.client.client import Client
from mcp.client.stdio import stdio_client

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SERVER_SCRIPT = PROJECT_ROOT / "MCP-Server" / "server.py"


@dataclass
class ToolInfo:
    """MCP サーバーが公開しているツールの情報."""

    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)


class CatalogMCPClient:
    """MCP サーバーのツールを呼び出すクライアント."""

    def __init__(self, session: Client, tools: list[ToolInfo]) -> None:
        self._session = session
        self.tools = tools

    @property
    def tool_names(self) -> list[str]:
        return [t.name for t in self.tools]

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """ツールを呼び出して、構造化された結果(dict など)を返す."""
        result = await self._session.call_tool(name, arguments or {})
        texts = [getattr(block, "text", "") for block in result.content if getattr(block, "text", None)]
        if result.is_error:
            raise RuntimeError("\n".join(texts) or f"ツール {name} の呼び出しに失敗しました")
        if result.structured_content is not None:
            return result.structured_content
        for text in texts:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                continue
        return "\n".join(texts)


@asynccontextmanager
async def connect(
    *,
    api_base_url: str | None = None,
    server_script: Path | None = None,
    python_executable: str | None = None,
    quiet: bool = True,
) -> AsyncIterator[CatalogMCPClient]:
    """MCP サーバーを起動して接続する非同期コンテキストマネージャ."""
    script = server_script or DEFAULT_SERVER_SCRIPT
    # 現在の環境変数(PATH や CATALOG_API_TIMEOUT など)を引き継いだ上で接続先を上書きする
    env = {
        **os.environ,
        "CATALOG_API_BASE_URL": api_base_url or os.getenv("CATALOG_API_BASE_URL", "http://127.0.0.1:8000"),
    }
    params = StdioServerParameters(
        command=python_executable or sys.executable,
        args=[str(script)],
        env=env,
    )
    errlog = open(os.devnull, "w") if quiet else sys.stderr  # noqa: SIM115
    try:
        async with Client(server=stdio_client(params, errlog=errlog), mode="auto") as session:
            listed = await session.list_tools()
            tools = [
                ToolInfo(
                    name=tool.name,
                    description=tool.description or "",
                    input_schema=dict(tool.input_schema or {}),
                )
                for tool in listed.tools
            ]
            yield CatalogMCPClient(session, tools)
    finally:
        if quiet:
            errlog.close()
