"""MCP サーバー 1 台との接続(セッション)を担う汎用クライアント.

MCP 仕様上の **Client** に相当する層で、担当するのは次の 3 つだけ。

  1. MCP サーバーを子プロセスとして起動し、stdio トランスポートで接続する
  2. サーバーが公開しているツールの一覧を取得する (`tools`)
  3. ツールを呼び出して結果を返す (`call`)

自然言語の解釈・LLM の呼び出し・複数サーバーの使い分けは **Application(Host)** の責務なので、
このモジュールには一切含めない(`MCP-Application/` 側が担当する)。

使い方:
    spec = ServerSpec(name="product", script=Path("Product-MCP-Server/server.py"))
    async with connect(spec) as client:
        result = await client.call("search_products", {"min_price": 10000})

    # 複数サーバーへ同時に接続する場合(Application から 2 つのクライアントを持つ)
    async with connect_all([product_spec, inventory_spec]) as clients:
        ...
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp import StdioServerParameters
from mcp.client.client import Client
from mcp.client.stdio import stdio_client

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 全モジュール共通のトレースログ(Shared-Logging)を import できるようにする
if str(PROJECT_ROOT / "Shared-Logging") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "Shared-Logging"))

import trace_log  # noqa: E402


@dataclass(frozen=True)
class ToolInfo:
    """MCP サーバーが公開しているツールの情報."""

    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)
    title: str = ""


@dataclass(frozen=True)
class ServerSpec:
    """接続する MCP サーバー 1 台の起動方法."""

    name: str
    script: Path
    title: str = ""
    env: dict[str, str] = field(default_factory=dict)
    python_executable: str | None = None

    @property
    def display_name(self) -> str:
        return self.title or self.name

    def resolved_script(self) -> Path:
        """相対パスはプロジェクトルート基準で解決する."""
        script = Path(self.script).expanduser()
        return script if script.is_absolute() else (PROJECT_ROOT / script)

    def server_parameters(self) -> StdioServerParameters:
        """stdio トランスポート用の起動パラメータを組み立てる."""
        script = self.resolved_script()
        if not script.is_file():
            raise FileNotFoundError(f"MCP サーバーのスクリプトが見つかりません: {script}")
        return StdioServerParameters(
            command=self.python_executable or sys.executable,
            args=[str(script)],
            # 現在の環境変数(PATH など)を引き継いだ上で、サーバー固有の設定を上書きする
            env={**os.environ, **self.env},
        )


class MCPClient:
    """MCP サーバー 1 台と 1:1 で対応するクライアント."""

    def __init__(
        self,
        spec: ServerSpec,
        session: Client,
        tools: list[ToolInfo],
        *,
        instructions: str = "",
    ) -> None:
        self.spec = spec
        self.tools = tools
        self.instructions = instructions
        self._session = session

    @property
    def name(self) -> str:
        """サーバーの識別名 (例: "product")."""
        return self.spec.name

    @property
    def display_name(self) -> str:
        return self.spec.display_name

    @property
    def tool_names(self) -> list[str]:
        return [tool.name for tool in self.tools]

    def find_tool(self, name: str) -> ToolInfo | None:
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """ツールを呼び出して、構造化された結果(dict など)を返す.

        呼び出しと結果は共通のトレースログに記録し、trace ID を MCP の `_meta` に載せて
        サーバー側へ引き継ぐ(サーバー・Web サービスのログと同じ trace で並ぶ)。
        """
        with trace_log.span(
            "mcp.call",
            target=f"{self.name}/{name}",
            data={"arguments": arguments or {}},
        ) as span:
            result = await self._session.call_tool(name, arguments or {}, meta=trace_log.trace_meta())
            texts = [getattr(block, "text", "") for block in result.content if getattr(block, "text", None)]
            if result.is_error:
                raise RuntimeError("\n".join(texts) or f"ツール {name} の呼び出しに失敗しました")
            value = self._decode(result, texts)
            span.finish(data={"result": value})
            return value

    @staticmethod
    def _decode(result: Any, texts: list[str]) -> Any:
        """MCP の応答から使いやすい値(dict など)を取り出す."""
        if result.structured_content is not None:
            return result.structured_content
        for text in texts:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                continue
        return "\n".join(texts)

    def __repr__(self) -> str:  # デバッグ表示
        return f"MCPClient(name={self.name!r}, tools={len(self.tools)})"


@asynccontextmanager
async def connect(spec: ServerSpec, *, quiet: bool = True) -> AsyncIterator[MCPClient]:
    """MCP サーバーを起動して接続する非同期コンテキストマネージャ."""
    params = spec.server_parameters()
    errlog = open(os.devnull, "w") if quiet else sys.stderr  # noqa: SIM115
    try:
        async with Client(server=stdio_client(params, errlog=errlog), mode="auto") as session:
            listed = await session.list_tools()
            tools = [
                ToolInfo(
                    name=tool.name,
                    description=tool.description or "",
                    input_schema=dict(tool.input_schema or {}),
                    title=getattr(tool, "title", None) or "",
                )
                for tool in listed.tools
            ]
            trace_log.log_event(
                "mcp.connect",
                target=spec.name,
                summary=f"{spec.display_name}: ツール {len(tools)} 個",
                data={"script": str(params.args), "tools": [tool.name for tool in tools]},
            )
            yield MCPClient(spec, session, tools, instructions=session.instructions or "")
    finally:
        if quiet:
            errlog.close()


@asynccontextmanager
async def connect_all(
    specs: Sequence[ServerSpec], *, quiet: bool = True
) -> AsyncIterator[list[MCPClient]]:
    """複数の MCP サーバーへ同時に接続し、クライアントのリストを返す.

    1 クライアント = 1 サーバーという MCP の原則を守りつつ、Application が複数の
    サーバーを同時に扱えるようにするためのヘルパー。
    """
    names = [spec.name for spec in specs]
    duplicated = {name for name in names if names.count(name) > 1}
    if duplicated:
        raise ValueError(f"MCP サーバーの識別名が重複しています: {', '.join(sorted(duplicated))}")

    async with AsyncExitStack() as stack:
        clients = [await stack.enter_async_context(connect(spec, quiet=quiet)) for spec in specs]
        yield clients
