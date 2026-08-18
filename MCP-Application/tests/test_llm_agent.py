"""LLMAgent のテスト.

LLM API は `httpx.MockTransport` で差し替えるため、実際の API キーやネットワークは不要。
「ツール定義の渡し方」「LLM が選んだツールが正しいサーバーへ届くか」
「ツール結果を返して最終回答になるか」「会話履歴が続くか」を確認する。
"""

from __future__ import annotations

import asyncio
import json

import pytest
from conftest import (
    FakeLLM,
    FakeMCPClient,
    anthropic_text,
    anthropic_tool_use,
    openai_text,
    openai_tool_call,
)

from llm_agent import BASE_SYSTEM_PROMPT, LLMAgent, LLMConfig, anthropic_tools, build_system_prompt, openai_tools
from tool_router import ToolRouter

OPENAI = LLMConfig(provider="openai", model="gpt-test", api_key="sk-test", base_url="https://llm.test/v1")
ANTHROPIC = LLMConfig(
    provider="anthropic", model="claude-test", api_key="sk-ant-test", base_url="https://llm.test"
)


def agent(router: ToolRouter, llm: FakeLLM, config: LLMConfig = OPENAI) -> LLMAgent:
    return LLMAgent(router, config, verbose=False, transport=llm.transport)


# --- ツール定義の変換 ---


def test_openai_tools_use_qualified_names(router: ToolRouter) -> None:
    tools = openai_tools(router)

    names = [tool["function"]["name"] for tool in tools]
    assert "inventory__adjust_stock" in names
    assert "product__search_products" in names
    assert all(tool["type"] == "function" for tool in tools)
    assert tools[0]["function"]["parameters"]["type"] == "object"


def test_anthropic_tools_use_qualified_names(router: ToolRouter) -> None:
    tools = anthropic_tools(router)

    assert [tool["name"] for tool in tools][:2] == ["product__search_products", "product__get_product"]
    assert tools[0]["input_schema"]["properties"] == {"min_price": {"type": "integer"}}


def test_system_prompt_lists_connected_servers(router: ToolRouter) -> None:
    prompt = build_system_prompt(router)

    assert BASE_SYSTEM_PROMPT in prompt
    assert "商品カタログ" in prompt
    assert "在庫管理" in prompt


def test_system_prompt_without_servers() -> None:
    assert build_system_prompt(ToolRouter([])) == BASE_SYSTEM_PROMPT


# --- OpenAI 経路 ---


def test_openai_tool_call_is_routed_and_answered(
    router: ToolRouter, inventory_client: FakeMCPClient
) -> None:
    inventory_client.results["search_inventory"] = {"total": 1, "items": [{"product_name": "マウス", "quantity": 12}]}
    llm = FakeLLM(
        [
            openai_tool_call("inventory__search_inventory", {"min_quantity": 10}),
            openai_text("在庫管理サービスによると、マウスが 12 個あります。"),
        ]
    )

    answer = asyncio.run(agent(router, llm).ask("在庫が10個以上ある製品を教えて"))

    assert answer == "在庫管理サービスによると、マウスが 12 個あります。"
    assert inventory_client.calls == [("search_inventory", {"min_quantity": 10})]
    # 2 回目のリクエストにツール結果が含まれている
    tool_messages = [m for m in llm.requests[1]["messages"] if m["role"] == "tool"]
    assert json.loads(tool_messages[0]["content"])["total"] == 1


def test_openai_request_contains_system_prompt_and_tools(router: ToolRouter) -> None:
    llm = FakeLLM([openai_text("はい。")])

    asyncio.run(agent(router, llm).ask("こんにちは"))

    request = llm.requests[0]
    assert request["model"] == "gpt-test"
    assert request["messages"][0]["role"] == "system"
    assert "在庫管理" in request["messages"][0]["content"]
    assert len(request["tools"]) == 6


def test_openai_can_call_tools_on_both_servers(
    router: ToolRouter, product_client: FakeMCPClient, inventory_client: FakeMCPClient
) -> None:
    llm = FakeLLM(
        [
            openai_tool_call("product__search_products", {"min_price": 10000}, call_id="c1"),
            openai_tool_call("inventory__search_inventory", {"min_quantity": 1}, call_id="c2"),
            openai_text("商品カタログと在庫管理の両方を確認しました。"),
        ]
    )

    answer = asyncio.run(agent(router, llm).ask("1万円以上の商品の在庫を教えて"))

    assert "両方" in answer
    assert product_client.calls == [("search_products", {"min_price": 10000})]
    assert inventory_client.calls == [("search_inventory", {"min_quantity": 1})]


def test_openai_conversation_history_is_kept(router: ToolRouter) -> None:
    llm = FakeLLM([openai_text("1 件目の回答"), openai_text("2 件目の回答")])
    chat = agent(router, llm)

    asyncio.run(chat.ask("最初の質問"))
    asyncio.run(chat.ask("続きの質問"))

    roles = [m["role"] for m in llm.requests[1]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert llm.requests[1]["messages"][1]["content"] == "最初の質問"
    assert llm.requests[1]["messages"][3]["content"] == "続きの質問"


def test_reset_clears_conversation(router: ToolRouter) -> None:
    llm = FakeLLM([openai_text("A"), openai_text("B")])
    chat = agent(router, llm)

    asyncio.run(chat.ask("最初の質問"))
    chat.reset()
    asyncio.run(chat.ask("別の話題"))

    assert chat.messages[1]["content"] == "別の話題"
    assert [m["role"] for m in llm.requests[1]["messages"]] == ["system", "user"]


def test_tool_error_is_sent_back_to_llm(router: ToolRouter, inventory_client: FakeMCPClient) -> None:
    inventory_client.errors["adjust_stock"] = "API エラー (409): 在庫が不足しています(現在 2)"
    llm = FakeLLM(
        [
            openai_tool_call("inventory__adjust_stock", {"delta": -5}),
            openai_text("在庫が 2 個しかないため出庫できませんでした。"),
        ]
    )

    answer = asyncio.run(agent(router, llm).ask("5個出庫して"))

    tool_message = [m for m in llm.requests[1]["messages"] if m["role"] == "tool"][0]
    assert "在庫が不足" in json.loads(tool_message["content"])["error"]
    assert "出庫できませんでした" in answer


def test_unknown_tool_name_is_reported_as_error(router: ToolRouter) -> None:
    llm = FakeLLM([openai_tool_call("no_such_tool", {}), openai_text("そのツールはありません。")])

    asyncio.run(agent(router, llm).ask("何かして"))

    tool_message = [m for m in llm.requests[1]["messages"] if m["role"] == "tool"][0]
    assert "未知のツール" in json.loads(tool_message["content"])["error"]


def test_broken_tool_arguments_fall_back_to_empty(router: ToolRouter, product_client: FakeMCPClient) -> None:
    broken = openai_tool_call("product__health_check", {})
    broken["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = "{壊れた JSON"
    llm = FakeLLM([broken, openai_text("確認しました。")])

    asyncio.run(agent(router, llm).ask("状態を教えて"))

    assert product_client.calls == [("health_check", {})]


def test_max_rounds_is_respected(router: ToolRouter, product_client: FakeMCPClient) -> None:
    llm = FakeLLM([openai_tool_call("product__health_check", {}) for _ in range(2)])

    answer = asyncio.run(agent(router, llm).ask("繰り返して", max_rounds=2))

    assert answer == "ツール呼び出しの回数上限に達しました。"
    assert len(product_client.calls) == 2


def test_http_error_is_raised(router: ToolRouter) -> None:
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"message": "model not found"}})

    chat = LLMAgent(router, OPENAI, verbose=False, transport=httpx.MockTransport(handler))

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(chat.ask("こんにちは"))


# --- Anthropic 経路 ---


def test_anthropic_tool_use_is_routed_and_answered(
    router: ToolRouter, product_client: FakeMCPClient
) -> None:
    product_client.results["search_products"] = {"total": 2, "items": []}
    llm = FakeLLM(
        [
            anthropic_tool_use("product__search_products", {"min_price": 10000}),
            anthropic_text("商品カタログに 2 件ありました。"),
        ]
    )

    answer = asyncio.run(agent(router, llm, ANTHROPIC).ask("1万円以上の商品が欲しい"))

    assert answer == "商品カタログに 2 件ありました。"
    assert product_client.calls == [("search_products", {"min_price": 10000})]
    assert llm.requests[0]["system"].startswith("あなたは商品カタログと在庫管理のアシスタントです。")
    tool_results = [
        block
        for message in llm.requests[1]["messages"]
        if isinstance(message["content"], list)
        for block in message["content"]
        if isinstance(block, dict) and block.get("type") == "tool_result"
    ]
    assert json.loads(tool_results[0]["content"])["total"] == 2


def test_anthropic_conversation_history_is_kept(router: ToolRouter) -> None:
    llm = FakeLLM([anthropic_text("1 回目"), anthropic_text("2 回目")])
    chat = agent(router, llm, ANTHROPIC)

    asyncio.run(chat.ask("最初"))
    asyncio.run(chat.ask("次"))

    assert [m["role"] for m in llm.requests[1]["messages"]] == ["user", "assistant", "user"]


def test_anthropic_max_rounds(router: ToolRouter, inventory_client: FakeMCPClient) -> None:
    llm = FakeLLM([anthropic_tool_use("inventory__health_check", {}) for _ in range(3)])

    answer = asyncio.run(agent(router, llm, ANTHROPIC).ask("繰り返して", max_rounds=3))

    assert answer == "ツール呼び出しの回数上限に達しました。"
    assert len(inventory_client.calls) == 3
