"""在庫変動(入庫・出庫)のエンドポイント."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from .. import crud, schemas
from ..database import get_db

router = APIRouter(prefix="/movements", tags=["movements"])


def _parse_date_bound(value: str, *, upper: bool = False) -> tuple[datetime, bool]:
    """日付パラメータを解釈する. 形式が不正なら 422 を返す."""
    try:
        return crud.parse_date_bound(value, upper=upper)
    except crud.InvalidDateError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc


@router.get("", response_model=schemas.MovementList, summary="在庫変動履歴を検索・一覧する")
def list_movements(
    product_id: int | None = Query(None, description="商品IDの完全一致"),
    product_name: str | None = Query(None, description="製品名の部分一致検索"),
    min_delta: int | None = Query(None, description="この増減数以上(負値も指定できる)"),
    max_delta: int | None = Query(None, description="この増減数以下(負値も指定できる)"),
    reason: str | None = Query(None, description="変動理由の完全一致"),
    date_from: str | None = Query(None, description="変動日付の下限 (YYYY-MM-DD か ISO8601 の日時)"),
    date_to: str | None = Query(None, description="変動日付の上限 (日付だけの場合はその日を含む)"),
    sort: str = Query(
        "occurred_desc", pattern="^(occurred_desc|occurred_asc|id|delta_asc|delta_desc)$"
    ),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> schemas.MovementList:
    date_from_at = _parse_date_bound(date_from)[0] if date_from is not None else None
    date_to_at: datetime | None = None
    date_to_exclusive = False
    if date_to is not None:
        date_to_at, date_to_exclusive = _parse_date_bound(date_to, upper=True)

    total, movements = crud.search_movements(
        db,
        product_id=product_id,
        product_name=product_name,
        min_delta=min_delta,
        max_delta=max_delta,
        reason=reason,
        date_from=date_from_at,
        date_to=date_to_at,
        date_to_exclusive=date_to_exclusive,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return schemas.MovementList(
        total=total, items=[schemas.MovementRead.model_validate(m) for m in movements]
    )


@router.post("", response_model=schemas.MovementRead, status_code=status.HTTP_201_CREATED, summary="在庫を増減する")
def create_movement(payload: schemas.MovementCreate, db: Session = Depends(get_db)) -> schemas.MovementRead:
    """製品IDと製品名を指定して在庫を増減させる(正で入庫・負で出庫).

    在庫アイテムが無ければ自動作成する。在庫不足・製品名不一致は 409 になる。
    """
    try:
        movement = crud.create_movement(db, payload)
    except crud.ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return schemas.MovementRead.model_validate(movement)
