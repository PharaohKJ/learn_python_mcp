"""MCP-Application のテスト共通設定.

MCP-Application と MCP-Client を import パスに追加し、
LLM API を呼ばずに検証するための偽クライアント・偽 LLM を用意する。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

APP_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = APP_DIR.parent
for _path in (APP_DIR, PROJECT_ROOT / "MCP-Client"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from mcp_client import ToolInfo  # noqa: E402
from tool_router import ToolRouter  # noqa: E402


class FakeMCPClient:
    """MCP サーバーに繋がずに ToolRouter を試すための偽クライアント."""

    def __init__(self, name: str, display_name: str, tools: list[ToolInfo], *, instructions: str = "") -> None:
        self.name = name
        self.display_name = display_name
        self.tools = tools
        self.instructions = instructions
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.results: dict[str, Any] = {}
        self.errors: dict[str, str] = {}

    @property
    def tool_names(self) -> list[str]:
        return [tool.name for tool in self.tools]

    def find_tool(self, name: str) -> ToolInfo | None:
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        self.calls.append((name, dict(arguments or {})))
        if name in self.errors:
            raise RuntimeError(self.errors[name])
        return self.results.get(name, {"ok": True, "tool": name, "arguments": arguments or {}})


def make_tool(name: str, description: str, properties: dict[str, Any] | None = None) -> ToolInfo:
    return ToolInfo(
        name=name,
        description=description,
        input_schema={"type": "object", "properties": properties or {}},
        title=name,
    )


@pytest.fixture
def product_client() -> FakeMCPClient:
    return FakeMCPClient(
        "product",
        "商品カタログ",
        [
            make_tool("search_products", "商品を検索する", {"min_price": {"type": "integer"}}),
            make_tool("get_product", "商品を 1 件取得する", {"product_id": {"type": "integer"}}),
            make_tool("health_check", "稼働状況を返す"),
        ],
        instructions="商品(ID・名前・値段・タグ)を扱う。",
    )


@pytest.fixture
def inventory_client() -> FakeMCPClient:
    return FakeMCPClient(
        "inventory",
        "在庫管理",
        [
            make_tool("search_inventory", "在庫を検索する", {"min_quantity": {"type": "integer"}}),
            make_tool("adjust_stock", "在庫を増減する", {"delta": {"type": "integer"}}),
            make_tool("health_check", "稼働状況を返す"),
        ],
        instructions="製品の在庫数と変動履歴を扱う。",
    )


@pytest.fixture
def router(product_client: FakeMCPClient, inventory_client: FakeMCPClient) -> ToolRouter:
    return ToolRouter([product_client, inventory_client])


class FakeLLM:
    """LLM API を差し替えるためのモック(httpx.MockTransport のハンドラ)."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content.decode()))
        if not self._responses:
            raise AssertionError("LLM への想定外の追加リクエストです")
        return httpx.Response(200, json=self._responses.pop(0))


def openai_tool_call(name: str, arguments: dict[str, Any], *, call_id: str = "call_1") -> dict[str, Any]:
    """OpenAI 形式の「ツールを呼びたい」応答を作る."""
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)},
                        }
                    ],
                }
            }
        ]
    }


def openai_text(text: str) -> dict[str, Any]:
    """OpenAI 形式の最終回答を作る."""
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def anthropic_tool_use(name: str, arguments: dict[str, Any], *, block_id: str = "toolu_1") -> dict[str, Any]:
    """Anthropic 形式の「ツールを呼びたい」応答を作る."""
    return {
        "content": [
            {"type": "text", "text": "調べます。"},
            {"type": "tool_use", "id": block_id, "name": name, "input": arguments},
        ]
    }


def anthropic_text(text: str) -> dict[str, Any]:
    """Anthropic 形式の最終回答を作る."""
    return {"content": [{"type": "text", "text": text}]}
