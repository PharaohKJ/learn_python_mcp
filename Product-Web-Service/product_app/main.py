"""FastAPI アプリ本体(商品カタログ REST API over JSON)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from sqlalchemy.orm import Session

from . import crud
from .database import get_db, init_db
from .routers import products, tags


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

app.include_router(products.router)
app.include_router(tags.router)


@app.get("/health", tags=["meta"], summary="ヘルスチェック")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/stats", tags=["meta"], summary="カタログの統計情報")
def get_stats(db: Session = Depends(get_db)) -> dict[str, int | float | None]:
    return crud.stats(db)
