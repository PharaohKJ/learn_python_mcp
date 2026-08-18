"""商品の CRUD エンドポイント."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from .. import crud, schemas
from ..database import get_db

router = APIRouter(prefix="/products", tags=["products"])


@router.get("", response_model=schemas.ProductList, summary="商品を検索・一覧する")
def list_products(
    q: str | None = Query(None, description="商品名・詳細に対するキーワード検索"),
    min_price: int | None = Query(None, ge=0, description="この値段以上"),
    max_price: int | None = Query(None, ge=0, description="この値段以下"),
    tag: list[str] = Query(default_factory=list, description="タグ名(複数指定可)"),
    match_all_tags: bool = Query(False, description="true なら指定した全タグを持つ商品のみ"),
    sort: str = Query("id", pattern="^(id|price_asc|price_desc|name|newest)$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> schemas.ProductList:
    total, items = crud.search_products(
        db,
        q=q,
        min_price=min_price,
        max_price=max_price,
        tags=tag,
        match_all_tags=match_all_tags,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return schemas.ProductList(total=total, items=[schemas.ProductRead.model_validate(p) for p in items])


@router.post("", response_model=schemas.ProductRead, status_code=status.HTTP_201_CREATED, summary="商品を登録する")
def create_product(payload: schemas.ProductCreate, db: Session = Depends(get_db)) -> schemas.ProductRead:
    product = crud.create_product(db, payload)
    return schemas.ProductRead.model_validate(product)


@router.get("/{product_id}", response_model=schemas.ProductRead, summary="商品を1件取得する")
def get_product(product_id: int, db: Session = Depends(get_db)) -> schemas.ProductRead:
    try:
        product = crud.get_product(db, product_id)
    except crud.NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return schemas.ProductRead.model_validate(product)


@router.put("/{product_id}", response_model=schemas.ProductRead, summary="商品を更新する")
def update_product(
    product_id: int, payload: schemas.ProductUpdate, db: Session = Depends(get_db)
) -> schemas.ProductRead:
    try:
        product = crud.update_product(db, product_id, payload)
    except crud.NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return schemas.ProductRead.model_validate(product)


@router.delete("/{product_id}", response_model=schemas.Message, summary="商品を削除する")
def delete_product(product_id: int, db: Session = Depends(get_db)) -> schemas.Message:
    try:
        crud.delete_product(db, product_id)
    except crud.NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return schemas.Message(detail=f"product id={product_id} を削除しました")
