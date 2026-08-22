"""LLM に複数 MCP サーバーのツールを渡し、自然言語の依頼をこなさせるエージェント.

Application(Host) の中核。`ToolRouter` が束ねたツール一覧を LLM の function calling に
そのまま渡し、LLM が「どのサーバーの、どのツールを、どんな引数で呼ぶか」を決める。
会話履歴を保持するので、チャットのように続けて依頼できる。

API キー(ANTHROPIC_API_KEY もしくは OPENAI_API_KEY)は必須で、どちらも無い場合は
アプリケーションが設定方法を案内して終了する(キー無しで動く代替経路は用意していない)。

LLM との往復(送った依頼と、返ってきた回答やツール選択)は共通のトレースログに
`llm.request` / `llm.response` として記録する(API キーは伏せ字になる)。

環境変数(`.env` ファイルに書いても読み込まれる。詳細は env_config.py):
    ANTHROPIC_API_KEY / ANTHROPIC_MODEL (既定: claude-sonnet-4-5)
    OPENAI_API_KEY / OPENAI_MODEL (既定: gpt-4o-mini) / OPENAI_BASE_URL
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

# 全モジュール共通のトレースログ(Shared-Logging)を import できるようにする
SHARED_LOGGING_DIR = Path(__file__).resolve().parent.parent / "Shared-Logging"
if str(SHARED_LOGGING_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_LOGGING_DIR))

import trace_log  # noqa: E402

from env_config import load_env_files  # noqa: E402
from tool_router import ToolRouter  # noqa: E402

BASE_SYSTEM_PROMPT = (
    "あなたは商品カタログと在庫管理のアシスタントです。"
    "複数の MCP サーバーのツールが渡されています。依頼の内容に応じて適切なサーバーのツールを選び、"
    "必要なら複数のツールを続けて呼び出してください。"
    "値段は円単位の整数で指定します(「1万円以上」なら min_price=10000)。"
    "在庫数は個数の整数で指定します(「10個以下」なら max_quantity=10)。"
    "日付は YYYY-MM-DD 形式で指定します。"
    "推測でデータを作らず、必ずツールの結果だけを根拠に日本語で簡潔に回答してください。"
    "どのサーバーの情報を使ったかが分かるように答えてください。"
)


def build_system_prompt(router: ToolRouter) -> str:
    """接続中の MCP サーバーの説明を含めたシステムプロンプトを作る."""
    description = router.describe_servers()
    if not description:
        return BASE_SYSTEM_PROMPT
    return f"{BASE_SYSTEM_PROMPT}\n\n利用できる MCP サーバー:\n{description}"


@dataclass
class LLMConfig:
    """使用する LLM プロバイダの設定."""

    provider: str
    model: str
    api_key: str
    base_url: str

    @classmethod
    def from_env(cls) -> "LLMConfig | None":
        """環境変数(と `.env`)から設定を作る. キーが無ければ None."""
        load_env_files()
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


def anthropic_tools(router: ToolRouter) -> list[dict[str, Any]]:
    """MCP のツール定義を Anthropic の tools 形式へ変換する."""
    return [
        {
            "name": routed.qualified_name,
            "description": routed.description,
            "input_schema": routed.input_schema,
        }
        for routed in router.tools
    ]


def openai_tools(router: ToolRouter) -> list[dict[str, Any]]:
    """MCP のツール定義を OpenAI の tools(function calling) 形式へ変換する."""
    return [
        {
            "type": "function",
            "function": {
                "name": routed.qualified_name,
                "description": routed.description,
                "parameters": routed.input_schema,
            },
        }
        for routed in router.tools
    ]


class LLMAgent:
    """MCP のツールを LLM の function calling に接続する会話エージェント."""

    def __init__(
        self,
        router: ToolRouter,
        config: LLMConfig,
        *,
        verbose: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 120.0,
    ) -> None:
        self.router = router
        self.config = config
        self.verbose = verbose
        trace_log.register_secret(config.api_key)  # ログに API キーを流してしまわないように
        self.system_prompt = build_system_prompt(router)
        self._transport = transport  # テストで LLM API を差し替えるための注入口
        self._timeout = timeout
        self.messages: list[dict[str, Any]] = []

    def reset(self) -> None:
        """会話履歴を捨てて最初の状態に戻す."""
        self.messages = []

    async def ask(self, question: str, *, max_rounds: int = 6) -> str:
        """1 ターン分の依頼を処理して回答文を返す(会話履歴は保持される)."""
        if self.config.provider == "anthropic":
            return await self._ask_anthropic(question, max_rounds=max_rounds)
        return await self._ask_openai(question, max_rounds=max_rounds)

    # --- 内部処理 ---

    def _log(self, message: str) -> None:
        if self.verbose:
            print(message)

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self._timeout, transport=self._transport)

    @property
    def _llm_target(self) -> str:
        return f"{self.config.provider}/{self.config.model}"

    def _request_log(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        """LLM へのリクエストをログに載せる形にする(既定は要約、DEBUG なら全文)."""
        data: dict[str, Any] = {
            "model": self.config.model,
            "message_count": len(messages),
            "tool_count": len(tools),
            "last_message": messages[-1] if messages else None,
        }
        if trace_log.debug_enabled():
            data["messages"] = messages
            data["tool_names"] = [
                tool.get("name") or tool.get("function", {}).get("name") for tool in tools
            ]
        return data

    async def _call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        """LLM が選んだツールを MCP 経由で呼び、結果を JSON 文字列で返す."""
        self._log(f"  → MCP ツール呼び出し: {name}({json.dumps(arguments, ensure_ascii=False)})")
        try:
            result = await self.router.call(name, arguments)
        except Exception as exc:  # ツールのエラーも LLM に伝えて回復させる
            return json.dumps({"error": str(exc)}, ensure_ascii=False)
        return json.dumps(result, ensure_ascii=False, default=str)

    async def _ask_anthropic(self, question: str, *, max_rounds: int) -> str:
        self.messages.append({"role": "user", "content": question})
        tools = anthropic_tools(self.router)
        async with self._http() as http:
            for _ in range(max_rounds):
                with trace_log.span(
                    "llm",
                    target=self._llm_target,
                    data=self._request_log(self.messages, tools),
                ) as span:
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
                            "system": self.system_prompt,
                            "tools": tools,
                            "messages": self.messages,
                        },
                    )
                    response.raise_for_status()
                    body = response.json()
                    blocks = body.get("content", [])
                    span.finish(
                        summary=str(body.get("stop_reason") or ""),
                        status=response.status_code,
                        usage=body.get("usage"),
                        content=blocks,
                    )
                self.messages.append({"role": "assistant", "content": blocks})

                tool_uses = [b for b in blocks if b.get("type") == "tool_use"]
                if not tool_uses:
                    return "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()

                results = []
                for block in tool_uses:
                    output = await self._call_tool(block.get("name", ""), block.get("input", {}) or {})
                    results.append(
                        {"type": "tool_result", "tool_use_id": block.get("id"), "content": output}
                    )
                self.messages.append({"role": "user", "content": results})
        return "ツール呼び出しの回数上限に達しました。"

    async def _ask_openai(self, question: str, *, max_rounds: int) -> str:
        if not self.messages:
            self.messages.append({"role": "system", "content": self.system_prompt})
        self.messages.append({"role": "user", "content": question})
        tools = openai_tools(self.router)
        async with self._http() as http:
            for _ in range(max_rounds):
                with trace_log.span(
                    "llm",
                    target=self._llm_target,
                    data=self._request_log(self.messages, tools),
                ) as span:
                    response = await http.post(
                        f"{self.config.base_url}/chat/completions",
                        headers={
                            "Authorization": f"Bearer {self.config.api_key}",
                            "content-type": "application/json",
                        },
                        json={"model": self.config.model, "messages": self.messages, "tools": tools},
                    )
                    response.raise_for_status()
                    body = response.json()
                    choice = body["choices"][0]
                    message = choice["message"]
                    span.finish(
                        summary=str(choice.get("finish_reason") or ""),
                        status=response.status_code,
                        usage=body.get("usage"),
                        message=message,
                    )
                self.messages.append(message)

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
                    self.messages.append(
                        {"role": "tool", "tool_call_id": call.get("id"), "content": output}
                    )
        return "ツール呼び出しの回数上限に達しました。"
