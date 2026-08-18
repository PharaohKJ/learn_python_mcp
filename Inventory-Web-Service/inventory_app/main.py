"""FastAPI アプリ本体(在庫管理 REST API over JSON)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from sqlalchemy.orm import Session

from . import crud
from .database import get_db, init_db
from .routers import items, movements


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

app.include_router(items.router)
app.include_router(movements.router)


@app.get("/health", tags=["meta"], summary="ヘルスチェック")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/stats", tags=["meta"], summary="在庫の統計情報")
def get_stats(db: Session = Depends(get_db)) -> dict[str, int | None]:
    return crud.stats(db)
