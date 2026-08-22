"""商品カタログ REST API をラップする MCP サーバー.

Product-Web-Service(FastAPI) の REST API を、MCP のツールとして LLM / クライアントに公開する。

起動方法:
    python Product-MCP-Server/server.py                     # stdio トランスポート
    CATALOG_API_BASE_URL=http://127.0.0.1:8000 python Product-MCP-Server/server.py

環境変数:
    CATALOG_API_BASE_URL  ラップ対象の Web サービスのベース URL (既定: http://127.0.0.1:8000)
    MCP_LOG_FILE          共通トレースログの出力先 (既定: <プロジェクトルート>/logs/mcp-trace.log)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from mcp.server.mcpserver import MCPServer
from pydantic import Field

# 全モジュール共通のトレースログ(Shared-Logging)を import できるようにする
SHARED_LOGGING_DIR = Path(__file__).resolve().parent.parent / "Shared-Logging"
if str(SHARED_LOGGING_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_LOGGING_DIR))

import trace_log  # noqa: E402
from mcp_trace import server_middleware  # noqa: E402

API_BASE_URL = os.getenv("CATALOG_API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
REQUEST_TIMEOUT = float(os.getenv("CATALOG_API_TIMEOUT", "10"))

# 受信したツール呼び出しと REST 呼び出しを共通のトレースログへ記録する
trace_log.setup("product-mcp-server", api_base_url=API_BASE_URL)

server = MCPServer(
    name="product-catalog",
    title="商品カタログ MCP サーバー",
    version="1.0.0",
    instructions=(
        "商品(ID・名前・詳細・値段・タグ)を扱うカタログサービスへのアクセスを提供する。\n"
        "商品を探すときは search_products を使い、値段の条件は min_price / max_price (円) で指定する。\n"
        "「1万円以上」なら min_price=10000、「5万円以下」なら max_price=50000 となる。\n"
        "タグでの絞り込みは tags に タグ名の配列を渡す。登録・更新・削除用のツールも用意されている。"
    ),
    middleware=[server_middleware()],
)


def _url(path: str) -> str:
    return f"{API_BASE_URL}{path}"


async def _request(method: str, path: str, **kwargs: Any) -> Any:
    """REST API を呼び出し、JSON を返す. エラーは分かりやすい例外に変換する.

    呼び出しの内容と結果はトレースログに記録し、trace ID を HTTP ヘッダで
    Web サービス側へ引き継ぐ(1 依頼の流れを 1 本のログで追えるようにするため)。
    """
    with trace_log.span(
        "rest",
        target=f"{method} {path}",
        data={"url": _url(path), "params": kwargs.get("params"), "json": kwargs.get("json")},
    ) as span:
        headers = {**kwargs.pop("headers", {}), **trace_log.trace_headers()}
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
            try:
                response = await client.request(method, _url(path), headers=headers, **kwargs)
            except httpx.HTTPError as exc:  # 接続不能など
                raise RuntimeError(
                    f"商品カタログ API ({API_BASE_URL}) に接続できません: {exc}. Web サービスが起動しているか確認してください。"
                ) from exc

        if response.status_code >= 400:
            detail: Any
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text
            # 例外は span が `rest.error` として記録する(status と detail はメッセージに含まれる)
            raise RuntimeError(f"API エラー ({response.status_code}): {detail}")

        body = response.json() if response.content else None
        span.finish(summary=str(response.status_code), status=response.status_code, body=body)
        return body


# --- 商品ツール ---------------------------------------------------------


@server.tool(
    name="search_products",
    title="商品検索",
    description=(
        "条件を指定して商品を検索する。値段は円単位の整数。"
        "min_price は『〜円以上』、max_price は『〜円以下』に対応する。"
        "tags にタグ名の配列を渡すとタグで絞り込める。"
    ),
)
async def search_products(
    keyword: Annotated[str | None, Field(description="商品名・詳細に対するキーワード")] = None,
    min_price: Annotated[int | None, Field(ge=0, description="この値段以上(円)")] = None,
    max_price: Annotated[int | None, Field(ge=0, description="この値段以下(円)")] = None,
    tags: Annotated[list[str] | None, Field(description="タグ名の配列 (例: [\"パソコン\"])")] = None,
    match_all_tags: Annotated[bool, Field(description="true なら指定した全タグを持つ商品のみ")] = False,
    sort: Annotated[
        Literal["id", "price_asc", "price_desc", "name", "newest"],
        Field(description="並び順"),
    ] = "id",
    limit: Annotated[int, Field(ge=1, le=200, description="最大取得件数")] = 20,
    offset: Annotated[int, Field(ge=0, description="スキップ件数")] = 0,
) -> dict[str, Any]:
    params: list[tuple[str, Any]] = [
        ("match_all_tags", str(match_all_tags).lower()),
        ("sort", sort),
        ("limit", limit),
        ("offset", offset),
    ]
    if keyword:
        params.append(("q", keyword))
    if min_price is not None:
        params.append(("min_price", min_price))
    if max_price is not None:
        params.append(("max_price", max_price))
    for tag in tags or []:
        params.append(("tag", tag))
    return await _request("GET", "/products", params=params)


@server.tool(name="get_product", title="商品取得", description="商品 ID を指定して商品を 1 件取得する。")
async def get_product(product_id: Annotated[int, Field(ge=1, description="商品 ID")]) -> dict[str, Any]:
    return await _request("GET", f"/products/{product_id}")


@server.tool(
    name="create_product",
    title="商品登録",
    description="商品を新規登録する。tags に存在しないタグ名を渡した場合は自動的に作成される。",
)
async def create_product(
    name: Annotated[str, Field(min_length=1, description="商品名")],
    price: Annotated[int, Field(ge=0, description="値段(円)")],
    description: Annotated[str | None, Field(description="商品詳細")] = None,
    tags: Annotated[list[str] | None, Field(description="タグ名の配列")] = None,
) -> dict[str, Any]:
    payload = {"name": name, "price": price, "description": description, "tags": tags or []}
    return await _request("POST", "/products", json=payload)


@server.tool(
    name="update_product",
    title="商品更新",
    description="商品を部分更新する。指定した項目のみ更新される。tags を渡すとタグ一覧が置き換わる。",
)
async def update_product(
    product_id: Annotated[int, Field(ge=1, description="商品 ID")],
    name: Annotated[str | None, Field(min_length=1, description="新しい商品名")] = None,
    price: Annotated[int | None, Field(ge=0, description="新しい値段(円)")] = None,
    description: Annotated[str | None, Field(description="新しい商品詳細")] = None,
    tags: Annotated[list[str] | None, Field(description="置き換え後のタグ名の配列")] = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if name is not None:
        payload["name"] = name
    if price is not None:
        payload["price"] = price
    if description is not None:
        payload["description"] = description
    if tags is not None:
        payload["tags"] = tags
    return await _request("PUT", f"/products/{product_id}", json=payload)


@server.tool(name="delete_product", title="商品削除", description="商品 ID を指定して商品を削除する。")
async def delete_product(product_id: Annotated[int, Field(ge=1, description="商品 ID")]) -> dict[str, Any]:
    return await _request("DELETE", f"/products/{product_id}")


# --- タグツール ---------------------------------------------------------


@server.tool(name="list_tags", title="タグ一覧", description="登録されているタグを一覧する。")
async def list_tags(
    keyword: Annotated[str | None, Field(description="タグ名の部分一致検索")] = None,
) -> dict[str, Any]:
    params = {"q": keyword} if keyword else None
    return await _request("GET", "/tags", params=params)


@server.tool(name="get_tag", title="タグ取得", description="タグ ID を指定してタグを 1 件取得する。")
async def get_tag(tag_id: Annotated[int, Field(ge=1, description="タグ ID")]) -> dict[str, Any]:
    return await _request("GET", f"/tags/{tag_id}")


@server.tool(name="create_tag", title="タグ登録", description="タグを新規登録する。")
async def create_tag(
    name: Annotated[str, Field(min_length=1, description="タグ名")],
    description: Annotated[str | None, Field(description="タグの説明")] = None,
) -> dict[str, Any]:
    return await _request("POST", "/tags", json={"name": name, "description": description})


@server.tool(name="update_tag", title="タグ更新", description="タグ名や説明を更新する。")
async def update_tag(
    tag_id: Annotated[int, Field(ge=1, description="タグ ID")],
    name: Annotated[str | None, Field(min_length=1, description="新しいタグ名")] = None,
    description: Annotated[str | None, Field(description="新しい説明")] = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if name is not None:
        payload["name"] = name
    if description is not None:
        payload["description"] = description
    return await _request("PUT", f"/tags/{tag_id}", json=payload)


@server.tool(
    name="delete_tag",
    title="タグ削除",
    description="タグを削除する。商品自体は削除されず、その商品からタグ付けが外れる。",
)
async def delete_tag(tag_id: Annotated[int, Field(ge=1, description="タグ ID")]) -> dict[str, Any]:
    return await _request("DELETE", f"/tags/{tag_id}")


# --- メタ情報ツール -----------------------------------------------------


@server.tool(
    name="catalog_stats",
    title="カタログ統計",
    description="商品数・タグ数・最安値・最高値・平均価格を返す。",
)
async def catalog_stats() -> dict[str, Any]:
    return await _request("GET", "/stats")


@server.tool(name="health_check", title="ヘルスチェック", description="ラップしている Web サービスの稼働状況を返す。")
async def health_check() -> dict[str, Any]:
    result = await _request("GET", "/health")
    return {"api_base_url": API_BASE_URL, **(result or {})}


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
