"""複数の MCP サーバーを自然言語で使うチャットアプリケーション(MCP の Host に相当).

起動するとプロンプトに入り、チャットのようにやりたいことを書くと、LLM が
接続中の MCP サーバー(商品カタログ / 在庫管理)の中から適切なツールを選んで実行する。

役割分担:
    MCP-Application (このディレクトリ) … ユーザー対話・`.env` 読み込み・LLM 呼び出し・
                                          複数クライアントの管理とツールの振り分け
    MCP-Client                        … MCP サーバー 1 台との接続とツール呼び出しのみ

使い方:
    python MCP-Application/app.py                        # プロンプトに入る(チャット)
    python MCP-Application/app.py "1万円以上の商品が欲しい"  # 単発で質問して終了
    python MCP-Application/app.py --list-tools           # 接続先とツールの一覧
    python MCP-Application/app.py --server inventory     # 特定の MCP サーバーだけに接続
    python MCP-Application/app.py --log-file logs/a.log  # トレースログの出力先を指定

このプロセスが決めたログファイルは子プロセス(MCP サーバー)にも引き継がれるので、
依頼 1 件ごとの trace ID で LLM ・MCP サーバー・Web サービスの動きが 1 本のログに並ぶ。

環境変数(プロジェクトルートか MCP-Application の `.env` に書いても読み込まれる):
    CATALOG_API_BASE_URL    商品カタログ Web サービスの URL (既定: http://127.0.0.1:8000)
    INVENTORY_API_BASE_URL  在庫管理 Web サービスの URL (既定: http://127.0.0.1:8001)
    MCP_ENV_FILE            読み込む .env のパス (--env-file と同じ)
    MCP_LOG_FILE            トレースログの出力先 (--log-file と同じ。既定: logs/mcp-trace.log)
    ANTHROPIC_API_KEY / OPENAI_API_KEY  どちらか必須(LLM がツールを選ぶ)
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
for _path in (APP_DIR, PROJECT_ROOT / "MCP-Client", PROJECT_ROOT / "Shared-Logging"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import env_config  # noqa: E402
import mcp_client  # noqa: E402
import servers  # noqa: E402
import trace_log  # noqa: E402
from llm_agent import LLMAgent, LLMConfig  # noqa: E402
from tool_router import ToolRouter  # noqa: E402

PROMPT = "あなた> "
HELP_TEXT = """
使えるコマンド:
  /tools     接続中の MCP サーバーが公開しているツールの一覧
  /servers   接続中の MCP サーバーと対象 Web サービスの状態
  /reset     会話の履歴を消して最初から話す
  /help      このヘルプ
  exit, quit 終了 (Ctrl-D でも終了)
それ以外の入力は、そのまま LLM への依頼として扱われる。
""".strip()


def resolve_llm_config() -> LLMConfig:
    """API キー(環境変数 or `.env`)から LLM 設定を決める. 無ければ終了する."""
    config = LLMConfig.from_env()
    if config is None:
        raise SystemExit(
            "LLM の API キーが必要です。ANTHROPIC_API_KEY か OPENAI_API_KEY を設定してください"
            "(.env に書くか export する。詳細は README の「API キーの設定方法」)。"
        )
    return config


def build_specs(args: argparse.Namespace) -> list[mcp_client.ServerSpec]:
    """CLI 引数から接続する MCP サーバーの設定を組み立てる."""
    overrides: dict[str, str] = {}
    if args.product_api_base_url:
        overrides["product"] = args.product_api_base_url
    if args.inventory_api_base_url:
        overrides["inventory"] = args.inventory_api_base_url
    try:
        return servers.build_specs(only=args.server or None, api_base_urls=overrides)
    except KeyError as exc:
        raise SystemExit(str(exc).strip("'")) from exc


def print_tools(router: ToolRouter) -> None:
    """サーバーごとにツールを一覧表示する."""
    for client in router.clients:
        print(f"\n[{client.display_name}] ({client.name}) ツール {len(client.tools)} 個")
        for routed in router.tools_of(client.name):
            print(f"  - {routed.qualified_name}: {routed.tool.description}")


async def print_servers(router: ToolRouter) -> None:
    """各 MCP サーバーの health_check を呼んで、ラップ先 Web サービスの状態を表示する."""
    for client in router.clients:
        if client.find_tool("health_check") is None:
            print(f"- {client.display_name}: ツール {len(client.tools)} 個")
            continue
        try:
            health = await client.call("health_check", {})
        except Exception as exc:  # Web サービスが起動していない場合など
            print(f"- {client.display_name}: 接続できません ({exc})")
            continue
        print(
            f"- {client.display_name}: {health.get('status')} "
            f"(対象 Web サービス: {health.get('api_base_url')}, ツール {len(client.tools)} 個)"
        )


async def ask(agent: LLMAgent, question: str) -> str:
    """LLM に 1 ターン分の依頼をする(この 1 依頼に trace ID を発番してログに残す)."""
    if agent.verbose:
        print(f"  → LLM ({agent.config.provider}/{agent.config.model}) がツールを選択します")
    trace_log.new_trace()
    with trace_log.span("turn", target="user", summary=question) as span:
        answer = await agent.ask(question)
        span.finish(answer=answer)
        return answer


async def chat_loop(agent: LLMAgent, router: ToolRouter) -> int:
    """プロンプトを出して対話を続ける."""
    print("やりたいことを自然言語で入力してください (/help でコマンド一覧、exit で終了)")
    while True:
        try:
            line = input(f"\n{PROMPT}").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            continue
        if line in {"exit", "quit", "/exit", "/quit"}:
            return 0
        if line in {"/help", "help", "?"}:
            print(HELP_TEXT)
            continue
        if line == "/tools":
            print_tools(router)
            continue
        if line == "/servers":
            await print_servers(router)
            continue
        if line == "/reset":
            agent.reset()
            print("会話の履歴を消しました。")
            continue
        try:
            answer = await ask(agent, line)
        except Exception as exc:
            print(f"エラー: {type(exc).__name__}: {exc}")
            continue
        print(f"\nアシスタント>\n{answer}")


async def run(args: argparse.Namespace, config: LLMConfig) -> int:
    specs = build_specs(args)
    async with mcp_client.connect_all(specs, quiet=not args.debug) as clients:
        router = ToolRouter(clients)
        print(
            f"MCP サーバー {len(clients)} 台に接続しました "
            f"(ツール合計 {len(router)} 個 / {router.summary()})"
        )
        await print_servers(router)

        if args.list_tools:
            print_tools(router)
            return 0

        agent = LLMAgent(router, config, verbose=not args.quiet)
        if not args.questions:
            return await chat_loop(agent, router)

        for question in args.questions:
            print(f"\n{PROMPT}{question}")
            try:
                answer = await ask(agent, question)
            except Exception as exc:
                print(f"エラー: {type(exc).__name__}: {exc}")
                return 1
            print(f"\nアシスタント>\n{answer}")
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="複数の MCP サーバーを自然言語で使うチャットアプリケーション",
    )
    parser.add_argument(
        "questions",
        nargs="*",
        help="依頼したい内容(省略するとプロンプトに入る。複数指定すると順に処理する)",
    )
    parser.add_argument(
        "--server",
        action="append",
        choices=servers.server_keys(),
        help=f"接続する MCP サーバー(複数指定可。既定: {', '.join(servers.server_keys())})",
    )
    parser.add_argument(
        "--product-api-base-url",
        default=None,
        help="商品カタログ Web サービスの URL (既定: 環境変数 CATALOG_API_BASE_URL)",
    )
    parser.add_argument(
        "--inventory-api-base-url",
        default=None,
        help="在庫管理 Web サービスの URL (既定: 環境変数 INVENTORY_API_BASE_URL)",
    )
    parser.add_argument("--list-tools", action="store_true", help="接続先とツールの一覧を表示して終了する")
    parser.add_argument(
        "--env-file",
        default=None,
        help="API キーなどを書いた .env のパス (既定: MCP_ENV_FILE か MCP-Application/.env・プロジェクトルートの .env)",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help=(
            "トレースログ(全モジュール共通)の出力先 "
            "(既定: 環境変数 MCP_LOG_FILE か logs/mcp-trace.log。off で無効化)"
        ),
    )
    parser.add_argument("--quiet", action="store_true", help="ツール呼び出しのログを表示しない")
    parser.add_argument("--debug", action="store_true", help="MCP サーバーのログ(stderr)を表示する")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    try:
        loaded = env_config.load_env_files(args.env_file)
    except FileNotFoundError as exc:
        raise SystemExit(str(exc))
    for path in loaded:
        print(f"設定を読み込みました: {path}")
    # ログの出力先を決め、export_env=True で子プロセス(MCP サーバー)にも引き継がせる
    log_file = trace_log.setup(
        "mcp-application",
        path=args.log_file,
        export_env=True,
        servers=args.server or servers.server_keys(),
    )
    print(f"トレースログ: {log_file}" if log_file else "トレースログ: 無効")
    config = resolve_llm_config()
    raise SystemExit(asyncio.run(run(args, config)))


if __name__ == "__main__":
    main()
