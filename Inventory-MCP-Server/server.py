"""在庫管理 REST API をラップする MCP サーバー.

Inventory-Web-Service(FastAPI) の REST API を、MCP のツールとして LLM / クライアントに公開する。

起動方法:
    python Inventory-MCP-Server/server.py                        # stdio トランスポート
    INVENTORY_API_BASE_URL=http://127.0.0.1:8001 python Inventory-MCP-Server/server.py

環境変数:
    INVENTORY_API_BASE_URL  ラップ対象の Web サービスのベース URL (既定: http://127.0.0.1:8001)
    INVENTORY_API_TIMEOUT   HTTP タイムアウト(秒, 既定: 10)
    MCP_LOG_FILE            共通トレースログの出力先 (既定: <プロジェクトルート>/logs/mcp-trace.log)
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

API_BASE_URL = os.getenv("INVENTORY_API_BASE_URL", "http://127.0.0.1:8001").rstrip("/")
REQUEST_TIMEOUT = float(os.getenv("INVENTORY_API_TIMEOUT", "10"))

# 受信したツール呼び出しと REST 呼び出しを共通のトレースログへ記録する
trace_log.setup("inventory-mcp-server", api_base_url=API_BASE_URL)

server = MCPServer(
    name="product-inventory",
    title="在庫管理 MCP サーバー",
    version="1.0.0",
    instructions=(
        "製品の在庫(製品ID・製品名・在庫数)と、その変動履歴を扱う在庫管理サービスへのアクセスを提供する。\n"
        "在庫を探すときは search_inventory を使い、在庫数の条件は min_quantity / max_quantity (個) で指定する。\n"
        "「10個以上」なら min_quantity=10、「3個以下」なら max_quantity=3 となる。\n"
        "在庫の増減は adjust_stock で行い、製品ID・製品名と delta(入庫は正、出庫は負) を指定する。\n"
        "変動履歴は search_stock_movements で検索でき、date_from / date_to に YYYY-MM-DD を渡すと"
        "変動した日付で絞り込める(date_to はその日を含む)。日付・日時はすべて UTC 基準で扱う。\n"
        "このサービスは値段を持たない(値段は商品カタログ側のサービスが扱う)。"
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
                    f"在庫管理 API ({API_BASE_URL}) に接続できません: {exc}. Web サービスが起動しているか確認してください。"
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


# --- 在庫ツール ---------------------------------------------------------


@server.tool(
    name="search_inventory",
    title="在庫検索",
    description=(
        "条件を指定して製品の在庫を検索する。在庫数は個数の整数。"
        "min_quantity は『〜個以上』、max_quantity は『〜個以下』に対応する。"
        "product_name は部分一致、product_id は完全一致で絞り込む。"
    ),
)
async def search_inventory(
    product_id: Annotated[int | None, Field(ge=1, description="製品 ID (完全一致)")] = None,
    product_name: Annotated[str | None, Field(description="製品名 (部分一致)")] = None,
    min_quantity: Annotated[int | None, Field(ge=0, description="この在庫数以上(個)")] = None,
    max_quantity: Annotated[int | None, Field(ge=0, description="この在庫数以下(個)")] = None,
    sort: Annotated[
        Literal["id", "product_id", "quantity_asc", "quantity_desc", "name", "newest", "updated"],
        Field(description="並び順"),
    ] = "id",
    limit: Annotated[int, Field(ge=1, le=200, description="最大取得件数")] = 20,
    offset: Annotated[int, Field(ge=0, description="スキップ件数")] = 0,
) -> dict[str, Any]:
    params: dict[str, Any] = {"sort": sort, "limit": limit, "offset": offset}
    if product_id is not None:
        params["product_id"] = product_id
    if product_name:
        params["product_name"] = product_name
    if min_quantity is not None:
        params["min_quantity"] = min_quantity
    if max_quantity is not None:
        params["max_quantity"] = max_quantity
    return await _request("GET", "/items", params=params)


@server.tool(
    name="get_inventory_item",
    title="在庫取得",
    description="在庫 ID(item_id)を指定して在庫を 1 件取得する。製品 ID で調べたい場合は search_inventory を使う。",
)
async def get_inventory_item(item_id: Annotated[int, Field(ge=1, description="在庫 ID")]) -> dict[str, Any]:
    return await _request("GET", f"/items/{item_id}")


@server.tool(
    name="register_inventory_item",
    title="在庫登録",
    description=(
        "製品を在庫管理に新規登録する。quantity に初期在庫を指定できる(0 以上)。"
        "すでに登録済みの製品 ID を指定するとエラーになる。在庫の増減は adjust_stock を使う。"
    ),
)
async def register_inventory_item(
    product_id: Annotated[int, Field(ge=1, description="製品 ID")],
    product_name: Annotated[str, Field(min_length=1, description="製品名")],
    quantity: Annotated[int, Field(ge=0, description="初期在庫数(個)")] = 0,
    note: Annotated[str | None, Field(description="初期在庫の備考")] = None,
) -> dict[str, Any]:
    payload = {"product_id": product_id, "product_name": product_name, "quantity": quantity, "note": note}
    return await _request("POST", "/items", json=payload)


@server.tool(
    name="rename_inventory_item",
    title="製品名の更新",
    description="在庫 ID を指定して製品名を変更する。在庫数はこのツールでは変更できない(adjust_stock を使う)。",
)
async def rename_inventory_item(
    item_id: Annotated[int, Field(ge=1, description="在庫 ID")],
    product_name: Annotated[str, Field(min_length=1, description="新しい製品名")],
) -> dict[str, Any]:
    return await _request("PUT", f"/items/{item_id}", json={"product_name": product_name})


@server.tool(
    name="delete_inventory_item",
    title="在庫削除",
    description="在庫 ID を指定して在庫を削除する。その製品の変動履歴も一緒に削除される。",
)
async def delete_inventory_item(item_id: Annotated[int, Field(ge=1, description="在庫 ID")]) -> dict[str, Any]:
    return await _request("DELETE", f"/items/{item_id}")


# --- 変動履歴ツール -----------------------------------------------------


@server.tool(
    name="adjust_stock",
    title="在庫の増減",
    description=(
        "製品 ID と製品名を指定して在庫を増減させ、変動履歴に記録する。"
        "delta は入庫なら正の数、出庫なら負の数。未登録の製品 ID なら在庫 0 から自動で登録される。"
        "在庫が負になる増減や、登録済みの製品名と異なる名前を指定した場合はエラーになる。"
    ),
)
async def adjust_stock(
    product_id: Annotated[int, Field(ge=1, description="製品 ID")],
    product_name: Annotated[str, Field(min_length=1, description="製品名")],
    delta: Annotated[int, Field(description="増減数(個)。入庫は正、出庫は負。0 は指定できない")],
    reason: Annotated[str | None, Field(description="変動の理由 (例: 入荷, 出荷, 棚卸)")] = None,
    note: Annotated[str | None, Field(description="備考")] = None,
    occurred_at: Annotated[
        str | None, Field(description="変動日時 (YYYY-MM-DD もしくは ISO8601。UTC 基準。省略時は現在時刻)")
    ] = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "product_id": product_id,
        "product_name": product_name,
        "delta": delta,
        "reason": reason,
        "note": note,
    }
    if occurred_at:
        payload["occurred_at"] = occurred_at
    return await _request("POST", "/movements", json=payload)


@server.tool(
    name="search_stock_movements",
    title="変動履歴の検索",
    description=(
        "在庫の変動履歴を検索する。date_from / date_to に YYYY-MM-DD を渡すと変動した日付で絞り込める"
        "(date_to はその日を含む。日付は UTC 基準)。min_delta / max_delta で増減数の範囲(負の数も指定可)を絞り込める。"
    ),
)
async def search_stock_movements(
    product_id: Annotated[int | None, Field(ge=1, description="製品 ID (完全一致)")] = None,
    product_name: Annotated[str | None, Field(description="製品名 (部分一致)")] = None,
    min_delta: Annotated[int | None, Field(description="この増減数以上(個)")] = None,
    max_delta: Annotated[int | None, Field(description="この増減数以下(個)")] = None,
    reason: Annotated[str | None, Field(description="変動の理由 (完全一致)")] = None,
    date_from: Annotated[str | None, Field(description="この日付以降 (YYYY-MM-DD もしくは ISO8601)")] = None,
    date_to: Annotated[str | None, Field(description="この日付以前 (YYYY-MM-DD の場合はその日を含む)")] = None,
    sort: Annotated[
        Literal["occurred_desc", "occurred_asc", "id", "delta_asc", "delta_desc"],
        Field(description="並び順"),
    ] = "occurred_desc",
    limit: Annotated[int, Field(ge=1, le=200, description="最大取得件数")] = 20,
    offset: Annotated[int, Field(ge=0, description="スキップ件数")] = 0,
) -> dict[str, Any]:
    params: dict[str, Any] = {"sort": sort, "limit": limit, "offset": offset}
    if product_id is not None:
        params["product_id"] = product_id
    if product_name:
        params["product_name"] = product_name
    if min_delta is not None:
        params["min_delta"] = min_delta
    if max_delta is not None:
        params["max_delta"] = max_delta
    if reason:
        params["reason"] = reason
    if date_from:
        params["date_from"] = date_from
    if date_to:
        params["date_to"] = date_to
    return await _request("GET", "/movements", params=params)


@server.tool(
    name="get_item_movements",
    title="ある在庫の変動履歴",
    description="在庫 ID を指定して、その製品の変動履歴を新しい順に取得する。",
)
async def get_item_movements(
    item_id: Annotated[int, Field(ge=1, description="在庫 ID")],
    limit: Annotated[int, Field(ge=1, le=200, description="最大取得件数")] = 20,
    offset: Annotated[int, Field(ge=0, description="スキップ件数")] = 0,
) -> dict[str, Any]:
    params = {"limit": limit, "offset": offset}
    return await _request("GET", f"/items/{item_id}/movements", params=params)


# --- メタ情報ツール -----------------------------------------------------


@server.tool(
    name="inventory_stats",
    title="在庫統計",
    description="在庫を管理している製品数・在庫の合計数・変動履歴の件数・最小/最大在庫数・在庫切れ件数を返す。",
)
async def inventory_stats() -> dict[str, Any]:
    return await _request("GET", "/stats")


@server.tool(
    name="health_check",
    title="ヘルスチェック",
    description="ラップしている Web サービスの稼働状況を返す。",
)
async def health_check() -> dict[str, Any]:
    result = await _request("GET", "/health")
    return {"api_base_url": API_BASE_URL, **(result or {})}


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
