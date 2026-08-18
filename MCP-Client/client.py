"""MCP サーバーを使う商品カタログ クライアントアプリケーション.

自然言語の質問を受け取り、MCP サーバー(MCP-Server/server.py)のツールを呼び出して回答する。

使い方:
    python MCP-Client/client.py "1万円以上の商品が欲しい"
    python MCP-Client/client.py --interactive
    python MCP-Client/client.py --list-tools

環境変数:
    CATALOG_API_BASE_URL  Web サービスのベース URL (既定: http://127.0.0.1:8000)
    ANTHROPIC_API_KEY / OPENAI_API_KEY  設定されていれば LLM がツールを選ぶ(未設定ならルールベース)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import catalog_client  # noqa: E402
import nl_agent  # noqa: E402
from llm_agent import LLMAgent, LLMConfig  # noqa: E402

DEFAULT_QUESTION = "1万円以上の商品が欲しい"


async def fetch_known_tags(client: catalog_client.CatalogMCPClient) -> list[str]:
    """ルールベースの解釈に使うため、登録済みタグ名の一覧を取得する."""
    try:
        result = await client.call("list_tags", {})
    except Exception:
        return []
    if isinstance(result, dict):
        return [tag.get("name", "") for tag in result.get("items", [])]
    return []


async def answer_with_rules(
    client: catalog_client.CatalogMCPClient,
    question: str,
    *,
    known_tags: list[str],
    verbose: bool = True,
) -> str:
    """ルールベースで自然言語を解釈し、MCP ツールを呼んで回答を作る."""
    plan = nl_agent.plan_from_query(question, known_tags)
    if verbose:
        print(f"  → 解釈: {plan.reason}")
        print(f"  → MCP ツール呼び出し: {plan.tool}({json.dumps(plan.arguments, ensure_ascii=False)})")
    result = await client.call(plan.tool, plan.arguments)
    return nl_agent.format_answer(plan, result)


async def answer_question(
    client: catalog_client.CatalogMCPClient,
    question: str,
    *,
    agent: str,
    known_tags: list[str],
    verbose: bool = True,
) -> str:
    config = LLMConfig.from_env() if agent in {"auto", "llm"} else None
    if agent == "llm" and config is None:
        raise SystemExit("LLM を使うには ANTHROPIC_API_KEY か OPENAI_API_KEY を設定してください。")
    if config is not None:
        if verbose:
            print(f"  → LLM ({config.provider}/{config.model}) がツールを選択します")
        return await LLMAgent(client, config, verbose=verbose).answer(question)
    return await answer_with_rules(client, question, known_tags=known_tags, verbose=verbose)


async def run(args: argparse.Namespace) -> int:
    async with catalog_client.connect(api_base_url=args.api_base_url, quiet=not args.debug) as client:
        health = await client.call("health_check", {})
        print(f"MCP サーバーに接続しました (公開ツール {len(client.tools)} 個)")
        print(f"対象 Web サービス: {health.get('api_base_url')} / 状態: {health.get('status')}\n")

        if args.list_tools:
            for tool in client.tools:
                print(f"- {tool.name}: {tool.description}")
            return 0

        known_tags = await fetch_known_tags(client)

        if args.interactive:
            print("自然言語で質問してください (終了: exit / quit / 空行)")
            while True:
                try:
                    question = input("\nあなた> ").strip()
                except (EOFError, KeyboardInterrupt):
                    print()
                    break
                if not question or question in {"exit", "quit"}:
                    break
                try:
                    answer = await answer_question(
                        client, question, agent=args.agent, known_tags=known_tags
                    )
                except Exception as exc:
                    print(f"エラー: {exc}")
                    continue
                print(f"\nアシスタント>\n{answer}")
            return 0

        for question in args.questions or [DEFAULT_QUESTION]:
            print(f"あなた> {question}")
            answer = await answer_question(client, question, agent=args.agent, known_tags=known_tags)
            print(f"\nアシスタント>\n{answer}\n")
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="MCP サーバー経由で商品カタログに自然言語で問い合わせる")
    parser.add_argument("questions", nargs="*", help="自然言語の質問(複数指定可)")
    parser.add_argument(
        "--api-base-url",
        default=None,
        help="ラップ対象 Web サービスの URL (既定: 環境変数 CATALOG_API_BASE_URL か http://127.0.0.1:8000)",
    )
    parser.add_argument("--interactive", "-i", action="store_true", help="対話モードで起動する")
    parser.add_argument("--list-tools", action="store_true", help="MCP サーバーのツール一覧を表示する")
    parser.add_argument(
        "--agent",
        choices=["auto", "rule", "llm"],
        default="auto",
        help="auto: API キーがあれば LLM、無ければルールベース / rule: 常にルールベース / llm: 常に LLM",
    )
    parser.add_argument("--debug", action="store_true", help="MCP サーバーのログを表示する")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
