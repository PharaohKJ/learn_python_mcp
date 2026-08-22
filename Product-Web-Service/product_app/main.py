"""FastAPI アプリ本体(商品カタログ REST API over JSON)."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from sqlalchemy.orm import Session

from . import crud
from .database import DATABASE_URL, get_db, init_db
from .routers import products, tags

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
    title="商品カタログ API",
    description=(
        "商品(ID・名前・詳細・値段)とタグ(複数付与可)を CRUD で扱う REST API over JSON。\n\n"
        "内部は products / tags / product_tags(中間テーブル)に正規化されている。"
    ),
    version="1.0.0",
    lifespan=lifespan,
)

# リクエスト・レスポンスを共通のトレースログへ記録する(出力先は環境変数 MCP_LOG_FILE)
install_trace_log(app, "product-web-service", database_url=DATABASE_URL)

app.include_router(products.router)
app.include_router(tags.router)


@app.get("/health", tags=["meta"], summary="ヘルスチェック")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/stats", tags=["meta"], summary="カタログの統計情報")
def get_stats(db: Session = Depends(get_db)) -> dict[str, int | float | None]:
    return crud.stats(db)
