"""タグの CRUD エンドポイント."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from .. import crud, schemas
from ..database import get_db

router = APIRouter(prefix="/tags", tags=["tags"])


@router.get("", response_model=schemas.TagList, summary="タグを一覧する")
def list_tags(
    q: str | None = Query(None, description="タグ名の部分一致検索"),
    db: Session = Depends(get_db),
) -> schemas.TagList:
    items = crud.list_tags(db, q=q)
    return schemas.TagList(total=len(items), items=[schemas.TagRead.model_validate(t) for t in items])


@router.post("", response_model=schemas.TagRead, status_code=status.HTTP_201_CREATED, summary="タグを登録する")
def create_tag(payload: schemas.TagCreate, db: Session = Depends(get_db)) -> schemas.TagRead:
    try:
        tag = crud.create_tag(db, payload)
    except crud.DuplicateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return schemas.TagRead.model_validate(tag)


@router.get("/{tag_id}", response_model=schemas.TagRead, summary="タグを1件取得する")
def get_tag(tag_id: int, db: Session = Depends(get_db)) -> schemas.TagRead:
    try:
        tag = crud.get_tag(db, tag_id)
    except crud.NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return schemas.TagRead.model_validate(tag)


@router.put("/{tag_id}", response_model=schemas.TagRead, summary="タグを更新する")
def update_tag(tag_id: int, payload: schemas.TagUpdate, db: Session = Depends(get_db)) -> schemas.TagRead:
    try:
        tag = crud.update_tag(db, tag_id, payload)
    except crud.NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except crud.DuplicateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return schemas.TagRead.model_validate(tag)


@router.delete("/{tag_id}", response_model=schemas.Message, summary="タグを削除する")
def delete_tag(tag_id: int, db: Session = Depends(get_db)) -> schemas.Message:
    try:
        crud.delete_tag(db, tag_id)
    except crud.NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return schemas.Message(detail=f"tag id={tag_id} を削除しました")
