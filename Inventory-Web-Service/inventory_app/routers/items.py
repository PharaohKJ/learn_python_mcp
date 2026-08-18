"""在庫アイテムの CRUD エンドポイント."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from .. import crud, schemas
from ..database import get_db

router = APIRouter(prefix="/items", tags=["items"])


@router.get("", response_model=schemas.ItemList, summary="在庫を検索・一覧する")
def list_items(
    product_id: int | None = Query(None, description="商品IDの完全一致"),
    product_name: str | None = Query(None, description="製品名の部分一致検索"),
    min_quantity: int | None = Query(None, ge=0, description="この在庫数以上"),
    max_quantity: int | None = Query(None, ge=0, description="この在庫数以下"),
    sort: str = Query("id", pattern="^(id|product_id|quantity_asc|quantity_desc|name|newest|updated)$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> schemas.ItemList:
    total, items = crud.search_items(
        db,
        product_id=product_id,
        product_name=product_name,
        min_quantity=min_quantity,
        max_quantity=max_quantity,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return schemas.ItemList(total=total, items=[schemas.ItemRead.model_validate(i) for i in items])


@router.post("", response_model=schemas.ItemRead, status_code=status.HTTP_201_CREATED, summary="在庫アイテムを登録する")
def create_item(payload: schemas.ItemCreate, db: Session = Depends(get_db)) -> schemas.ItemRead:
    """在庫アイテムを登録する. quantity > 0 のときは reason='initial' の変動履歴を1件残す."""
    try:
        item = crud.create_item(db, payload)
    except crud.DuplicateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return schemas.ItemRead.model_validate(item)


@router.get("/{item_id}", response_model=schemas.ItemRead, summary="在庫アイテムを1件取得する")
def get_item(item_id: int, db: Session = Depends(get_db)) -> schemas.ItemRead:
    try:
        item = crud.get_item(db, item_id)
    except crud.NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return schemas.ItemRead.model_validate(item)


@router.put("/{item_id}", response_model=schemas.ItemRead, summary="在庫アイテムを更新する(製品名のみ)")
def update_item(
    item_id: int, payload: schemas.ItemUpdate, db: Session = Depends(get_db)
) -> schemas.ItemRead:
    """製品名を部分更新する.

    在庫数は必ず変動履歴を残すため、このエンドポイントでは変更できない
    (quantity を送っても無視される)。増減は POST /movements を使う。
    """
    try:
        item = crud.update_item(db, item_id, payload)
    except crud.NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return schemas.ItemRead.model_validate(item)


@router.delete("/{item_id}", response_model=schemas.Message, summary="在庫アイテムを削除する")
def delete_item(item_id: int, db: Session = Depends(get_db)) -> schemas.Message:
    """在庫アイテムを削除する. 紐づく変動履歴も一緒に削除される."""
    try:
        crud.delete_item(db, item_id)
    except crud.NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return schemas.Message(detail=f"inventory item id={item_id} を削除しました")


@router.get("/{item_id}/movements", response_model=schemas.MovementList, summary="在庫アイテムの変動履歴を一覧する")
def list_item_movements(
    item_id: int,
    sort: str = Query("occurred_desc", pattern="^(occurred_desc|occurred_asc|id|delta_asc|delta_desc)$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> schemas.MovementList:
    try:
        crud.get_item(db, item_id)
    except crud.NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    total, movements = crud.search_movements(
        db, item_id=item_id, sort=sort, limit=limit, offset=offset
    )
    return schemas.MovementList(
        total=total, items=[schemas.MovementRead.model_validate(m) for m in movements]
    )
