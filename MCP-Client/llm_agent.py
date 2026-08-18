"""LLM に MCP のツールを渡して自然言語の問い合わせに答えさせるエージェント.

API キー(ANTHROPIC_API_KEY もしくは OPENAI_API_KEY)が設定されている場合に利用される。
どちらも無い場合は nl_agent.py のルールベースエージェントが使われる。

環境変数:
    ANTHROPIC_API_KEY / ANTHROPIC_MODEL (既定: claude-sonnet-4-5)
    OPENAI_API_KEY / OPENAI_MODEL (既定: gpt-4o-mini) / OPENAI_BASE_URL
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

import httpx

from catalog_client import CatalogMCPClient, ToolInfo

SYSTEM_PROMPT = (
    "あなたは商品カタログの検索アシスタントです。"
    "与えられたツールを使ってユーザーの質問に答えてください。"
    "値段の条件は円単位の整数で指定します(「1万円以上」なら min_price=10000)。"
    "推測で商品を作らず、必ずツールの結果だけを根拠に日本語で簡潔に回答してください。"
    "回答には商品名・値段・タグを含めてください。"
)


@dataclass
class LLMConfig:
    """使用する LLM プロバイダの設定."""

    provider: str
    model: str
    api_key: str
    base_url: str

    @classmethod
    def from_env(cls) -> "LLMConfig | None":
        anthropic_key = os.getenv("ANTHROPIC_API_KEY")
        if anthropic_key:
            return cls(
                provider="anthropic",
                model=os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5"),
                api_key=anthropic_key,
                base_url=os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/"),
            )
        openai_key = os.getenv("OPENAI_API_KEY")
        if openai_key:
            return cls(
                provider="openai",
                model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
                api_key=openai_key,
                base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            )
        return None


def _anthropic_tools(tools: list[ToolInfo]) -> list[dict[str, Any]]:
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.input_schema or {"type": "object", "properties": {}},
        }
        for tool in tools
    ]


def _openai_tools(tools: list[ToolInfo]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.input_schema or {"type": "object", "properties": {}},
            },
        }
        for tool in tools
    ]


class LLMAgent:
    """MCP のツールを LLM の function calling に接続するエージェント."""

    def __init__(self, client: CatalogMCPClient, config: LLMConfig, *, verbose: bool = True) -> None:
        self.client = client
        self.config = config
        self.verbose = verbose

    async def answer(self, question: str, *, max_rounds: int = 5) -> str:
        if self.config.provider == "anthropic":
            return await self._answer_anthropic(question, max_rounds=max_rounds)
        return await self._answer_openai(question, max_rounds=max_rounds)

    def _log(self, message: str) -> None:
        if self.verbose:
            print(message)

    async def _call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        self._log(f"  → MCP ツール呼び出し: {name}({json.dumps(arguments, ensure_ascii=False)})")
        try:
            result = await self.client.call(name, arguments)
        except Exception as exc:  # ツールのエラーも LLM に伝えて回復させる
            return json.dumps({"error": str(exc)}, ensure_ascii=False)
        return json.dumps(result, ensure_ascii=False)

    async def _answer_anthropic(self, question: str, *, max_rounds: int) -> str:
        messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
        tools = _anthropic_tools(self.client.tools)
        async with httpx.AsyncClient(timeout=120) as http:
            for _ in range(max_rounds):
                response = await http.post(
                    f"{self.config.base_url}/v1/messages",
                    headers={
                        "x-api-key": self.config.api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={
                        "model": self.config.model,
                        "max_tokens": 1500,
                        "system": SYSTEM_PROMPT,
                        "tools": tools,
                        "messages": messages,
                    },
                )
                response.raise_for_status()
                data = response.json()
                blocks = data.get("content", [])
                messages.append({"role": "assistant", "content": blocks})

                tool_uses = [b for b in blocks if b.get("type") == "tool_use"]
                if not tool_uses:
                    return "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()

                results = []
                for block in tool_uses:
                    output = await self._call_tool(block.get("name", ""), block.get("input", {}) or {})
                    results.append(
                        {"type": "tool_result", "tool_use_id": block.get("id"), "content": output}
                    )
                messages.append({"role": "user", "content": results})
        return "ツール呼び出しの回数上限に達しました。"

    async def _answer_openai(self, question: str, *, max_rounds: int) -> str:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ]
        tools = _openai_tools(self.client.tools)
        async with httpx.AsyncClient(timeout=120) as http:
            for _ in range(max_rounds):
                response = await http.post(
                    f"{self.config.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.config.api_key}",
                        "content-type": "application/json",
                    },
                    json={"model": self.config.model, "messages": messages, "tools": tools},
                )
                response.raise_for_status()
                message = response.json()["choices"][0]["message"]
                messages.append(message)

                tool_calls = message.get("tool_calls") or []
                if not tool_calls:
                    return (message.get("content") or "").strip()

                for call in tool_calls:
                    function = call.get("function", {})
                    try:
                        arguments = json.loads(function.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        arguments = {}
                    output = await self._call_tool(function.get("name", ""), arguments)
                    messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": output})
        return "ツール呼び出しの回数上限に達しました。"
