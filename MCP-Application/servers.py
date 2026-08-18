"""この Application が接続する MCP サーバーの定義.

「どの MCP サーバーを、どんな設定で起動するか」は Application(Host) の責務なので、
接続先の一覧はここで持つ。MCP-Client 側はサーバーの中身を知らない。

環境変数(`.env` でも指定可):
    CATALOG_API_BASE_URL    商品カタログ Web サービスの URL (既定: http://127.0.0.1:8000)
    INVENTORY_API_BASE_URL  在庫管理 Web サービスの URL (既定: http://127.0.0.1:8001)
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from mcp_client import ServerSpec


@dataclass(frozen=True)
class ServerDefinition:
    """接続する MCP サーバー 1 台の定義."""

    key: str
    title: str
    summary: str
    script: str
    api_base_url_env: str
    default_api_base_url: str

    def api_base_url(self, override: str | None = None) -> str:
        """ラップ先 Web サービスの URL を決める(引数 → 環境変数 → 既定値)."""
        url = override or os.getenv(self.api_base_url_env) or self.default_api_base_url
        return url.rstrip("/")

    def to_spec(self, override: str | None = None) -> ServerSpec:
        return ServerSpec(
            name=self.key,
            script=self.script,
            title=self.title,
            env={self.api_base_url_env: self.api_base_url(override)},
        )


SERVER_DEFINITIONS: tuple[ServerDefinition, ...] = (
    ServerDefinition(
        key="product",
        title="商品カタログ",
        summary=(
            "商品(商品ID・商品名・詳細・値段・タグ)を扱う。"
            "値段での検索(〜円以上/以下)、タグでの絞り込み、商品とタグの登録・更新・削除はこちら。"
        ),
        script="Product-MCP-Server/server.py",
        api_base_url_env="CATALOG_API_BASE_URL",
        default_api_base_url="http://127.0.0.1:8000",
    ),
    ServerDefinition(
        key="inventory",
        title="在庫管理",
        summary=(
            "製品の在庫数(製品ID・製品名・在庫数)と、その変動履歴を扱う。"
            "在庫の増減(入庫・出庫)の登録、在庫数での検索(〜個以上/以下)、"
            "変動した日付での履歴検索はこちら。値段の情報は持っていない。"
        ),
        script="Inventory-MCP-Server/server.py",
        api_base_url_env="INVENTORY_API_BASE_URL",
        default_api_base_url="http://127.0.0.1:8001",
    ),
)


def server_keys() -> list[str]:
    """定義済みサーバーの識別名一覧."""
    return [definition.key for definition in SERVER_DEFINITIONS]


def get_definition(key: str) -> ServerDefinition:
    for definition in SERVER_DEFINITIONS:
        if definition.key == key:
            return definition
    raise KeyError(f"未知の MCP サーバーです: {key} (指定できるのは {', '.join(server_keys())})")


def build_specs(
    *,
    only: Sequence[str] | None = None,
    api_base_urls: Mapping[str, str] | None = None,
) -> list[ServerSpec]:
    """接続する MCP サーバーの起動設定を組み立てる.

    only を指定するとそのサーバーだけに接続する(既定は定義済みの全サーバー)。
    api_base_urls は {サーバー識別名: Web サービスの URL} の上書き指定。
    """
    keys = list(only) if only else server_keys()
    overrides = dict(api_base_urls or {})
    return [get_definition(key).to_spec(overrides.get(key)) for key in keys]
