"""FastAPI アプリ本体(在庫管理 REST API over JSON)."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from sqlalchemy.orm import Session

from . import crud
from .database import DATABASE_URL, get_db, init_db
from .routers import items, movements

# 全モジュール共通のトレースログ(Shared-Logging)を import できるようにする
SHARED_LOGGING_DIR = Path(__file__).resolve().parents[2] / "Shared-Logging"
if str(SHARED_LOGGING_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_LOGGING_DIR))

from fastapi_trace import install as install_trace_log  # noqa: E402


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """起動時にテーブルを作成する."""
    init_db()
    yield


app = FastAPI(
    title="在庫管理 API",
    description=(
        "製品ごとの在庫数と、その増減の履歴を扱う REST API over JSON。\n\n"
        "内部は inventory_items / stock_movements に正規化されている。\n"
        "在庫数の変更は必ず履歴が残るよう POST /movements 経由で行う。"
    ),
    version="1.0.0",
    lifespan=lifespan,
)

# リクエスト・レスポンスを共通のトレースログへ記録する(出力先は環境変数 MCP_LOG_FILE)
install_trace_log(app, "inventory-web-service", database_url=DATABASE_URL)

app.include_router(items.router)
app.include_router(movements.router)


@app.get("/health", tags=["meta"], summary="ヘルスチェック")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/stats", tags=["meta"], summary="在庫の統計情報")
def get_stats(db: Session = Depends(get_db)) -> dict[str, int | None]:
    return crud.stats(db)
