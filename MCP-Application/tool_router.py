"""複数の MCP クライアントのツールを 1 つのカタログにまとめ、呼び出しを振り分ける.

Application(Host) は MCP サーバーごとに Client を 1 つ持つ(1 Client : 1 Server)。
LLM から見ると「ツールが並んでいる」だけにしたいので、ここでツール名に
サーバーの識別名を前置し(`product__search_products` など)、呼び出しを適切な
クライアントへルーティングする。

これは Application の責務であり、MCP-Client 側には持たせない。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from mcp_client import MCPClient, ToolInfo

SEPARATOR = "__"


@dataclass(frozen=True)
class RoutedTool:
    """どのサーバーのどのツールかを表す、LLM に見せる単位."""

    server: str
    server_title: str
    tool: ToolInfo

    @property
    def qualified_name(self) -> str:
        return f"{self.server}{SEPARATOR}{self.tool.name}"

    @property
    def description(self) -> str:
        """サーバー名を前置した説明(LLM がサーバーを選ぶ手がかりにする)."""
        return f"[{self.server_title}] {self.tool.description}".strip()

    @property
    def input_schema(self) -> dict[str, Any]:
        return self.tool.input_schema or {"type": "object", "properties": {}}


class ToolRouter:
    """接続中の全 MCP クライアントのツールを束ねるルーター."""

    def __init__(self, clients: Sequence[MCPClient]) -> None:
        self.clients = list(clients)
        self._by_server = {client.name: client for client in self.clients}
        self.tools: list[RoutedTool] = [
            RoutedTool(server=client.name, server_title=client.display_name, tool=tool)
            for client in self.clients
            for tool in client.tools
        ]

    def __len__(self) -> int:
        return len(self.tools)

    @property
    def server_names(self) -> list[str]:
        return [client.name for client in self.clients]

    def tools_of(self, server: str) -> list[RoutedTool]:
        return [routed for routed in self.tools if routed.server == server]

    def resolve(self, name: str) -> RoutedTool:
        """LLM が指定したツール名から呼び出し先を決める.

        `product__search_products` のような修飾名が基本だが、LLM が接頭辞を
        落として `search_products` と言ってきた場合も、一意なら受け付ける。
        """
        for routed in self.tools:
            if routed.qualified_name == name:
                return routed

        matched = [routed for routed in self.tools if routed.tool.name == name]
        if len(matched) == 1:
            return matched[0]
        if len(matched) > 1:
            candidates = ", ".join(routed.qualified_name for routed in matched)
            raise KeyError(f"ツール名 '{name}' が複数のサーバーにあります: {candidates}")
        raise KeyError(f"未知のツールです: {name}")

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """修飾名を解決して、対応する MCP クライアント経由でツールを呼ぶ."""
        routed = self.resolve(name)
        client = self._by_server[routed.server]
        return await client.call(routed.tool.name, arguments or {})

    def describe_servers(self) -> str:
        """LLM のシステムプロンプトに載せるサーバー一覧の説明文."""
        lines: list[str] = []
        for client in self.clients:
            instructions = " ".join((client.instructions or "").split())
            lines.append(f"- {client.display_name} (ツール名の接頭辞 `{client.name}{SEPARATOR}`): {instructions}")
        return "\n".join(lines)

    def summary(self) -> str:
        """人間向けの接続状況(サーバー名とツール数)."""
        parts = [f"{client.display_name}: {len(client.tools)} 個" for client in self.clients]
        return " / ".join(parts)
