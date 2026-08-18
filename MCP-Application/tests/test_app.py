"""MCP-Application の CLI と接続先定義(servers / app)のテスト."""

from __future__ import annotations

import asyncio

import pytest
from conftest import FakeMCPClient

import app
import servers
from tool_router import ToolRouter

# --- CLI 引数 ---


def test_default_arguments_start_interactive_chat() -> None:
    args = app.build_parser().parse_args([])

    assert args.questions == []  # 質問が無ければプロンプトに入る
    assert args.server is None
    assert args.list_tools is False
    assert args.quiet is False
    assert args.debug is False
    assert args.env_file is None


def test_questions_are_collected() -> None:
    args = app.build_parser().parse_args(["1万円以上の商品が欲しい", "在庫を教えて"])

    assert args.questions == ["1万円以上の商品が欲しい", "在庫を教えて"]


def test_server_option_can_be_repeated() -> None:
    args = app.build_parser().parse_args(["--server", "product", "--server", "inventory"])

    assert args.server == ["product", "inventory"]


def test_unknown_server_is_rejected() -> None:
    with pytest.raises(SystemExit):
        app.build_parser().parse_args(["--server", "unknown"])


def test_api_base_url_options() -> None:
    args = app.build_parser().parse_args(
        ["--product-api-base-url", "http://127.0.0.1:9001", "--inventory-api-base-url", "http://127.0.0.1:9002"]
    )

    assert args.product_api_base_url == "http://127.0.0.1:9001"
    assert args.inventory_api_base_url == "http://127.0.0.1:9002"


# --- 接続先の組み立て ---


def test_build_specs_connects_to_both_servers_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CATALOG_API_BASE_URL", raising=False)
    monkeypatch.delenv("INVENTORY_API_BASE_URL", raising=False)
    args = app.build_parser().parse_args([])

    specs = app.build_specs(args)

    assert [spec.name for spec in specs] == ["product", "inventory"]
    assert specs[0].env["CATALOG_API_BASE_URL"] == "http://127.0.0.1:8000"
    assert specs[1].env["INVENTORY_API_BASE_URL"] == "http://127.0.0.1:8001"
    assert specs[0].resolved_script().is_file()
    assert specs[1].resolved_script().is_file()


def test_build_specs_uses_only_selected_server() -> None:
    args = app.build_parser().parse_args(["--server", "inventory"])

    specs = app.build_specs(args)

    assert [spec.name for spec in specs] == ["inventory"]


def test_build_specs_prefers_cli_option_over_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CATALOG_API_BASE_URL", "http://from-env:8000")
    args = app.build_parser().parse_args(["--product-api-base-url", "http://from-cli:9000/"])

    specs = app.build_specs(args)

    assert specs[0].env["CATALOG_API_BASE_URL"] == "http://from-cli:9000"


def test_build_specs_uses_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CATALOG_API_BASE_URL", "http://127.0.0.1:8765")
    monkeypatch.setenv("INVENTORY_API_BASE_URL", "http://127.0.0.1:8766")
    args = app.build_parser().parse_args([])

    specs = app.build_specs(args)

    assert specs[0].env["CATALOG_API_BASE_URL"] == "http://127.0.0.1:8765"
    assert specs[1].env["INVENTORY_API_BASE_URL"] == "http://127.0.0.1:8766"


def test_server_definitions() -> None:
    assert servers.server_keys() == ["product", "inventory"]
    assert servers.get_definition("product").script == "Product-MCP-Server/server.py"
    assert servers.get_definition("inventory").script == "Inventory-MCP-Server/server.py"
    assert "在庫" in servers.get_definition("inventory").summary


def test_get_definition_rejects_unknown_key() -> None:
    with pytest.raises(KeyError) as excinfo:
        servers.get_definition("ghost")

    assert "product" in str(excinfo.value)


def test_build_specs_rejects_unknown_key_via_cli() -> None:
    args = app.build_parser().parse_args([])
    args.server = ["ghost"]

    with pytest.raises(SystemExit):
        app.build_specs(args)


# --- 表示 ---


def test_print_tools_groups_by_server(router: ToolRouter, capsys: pytest.CaptureFixture[str]) -> None:
    app.print_tools(router)

    out = capsys.readouterr().out
    assert "[商品カタログ] (product) ツール 3 個" in out
    assert "product__search_products: 商品を検索する" in out
    assert "inventory__adjust_stock: 在庫を増減する" in out


def test_print_servers_shows_health(
    router: ToolRouter,
    product_client: FakeMCPClient,
    inventory_client: FakeMCPClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    product_client.results["health_check"] = {"status": "ok", "api_base_url": "http://127.0.0.1:8000"}
    inventory_client.errors["health_check"] = "在庫管理 API に接続できません"

    asyncio.run(app.print_servers(router))

    out = capsys.readouterr().out
    assert "商品カタログ: ok (対象 Web サービス: http://127.0.0.1:8000, ツール 3 個)" in out
    assert "在庫管理: 接続できません" in out


def test_help_text_lists_commands() -> None:
    for command in ("/tools", "/servers", "/reset", "/help", "exit"):
        assert command in app.HELP_TEXT
