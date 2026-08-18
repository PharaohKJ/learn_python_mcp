"""データアクセス層(在庫アイテム・変動履歴の CRUD 実装)."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import models, schemas


class NotFoundError(Exception):
    """対象のレコードが見つからない場合の例外."""


class ConflictError(Exception):
    """現在の状態と矛盾する要求(HTTP 409 になる)の基底例外."""


class DuplicateError(ConflictError):
    """一意制約に反する場合の例外."""


class InsufficientStockError(ConflictError):
    """在庫が不足していて出庫できない場合の例外."""


class ProductNameMismatchError(ConflictError):
    """指定された製品名が登録済みの製品名と異なる場合の例外."""


class InvalidDateError(Exception):
    """日付パラメータの形式が不正な場合の例外."""


def _now() -> datetime:
    return datetime.now(tz=timezone.utc)


def _escape_like(value: str) -> str:
    """LIKE のワイルドカード(% と _)をエスケープする."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _to_naive_utc(value: datetime) -> datetime:
    """tz 付きの日時を UTC に正規化し、SQLite の保存形式に合わせて naive にする."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


#: 日付だけ(YYYY-MM-DD)の指定かどうかを判定する
_DATE_ONLY_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_date_bound(value: str, *, upper: bool = False) -> tuple[datetime, bool]:
    """日付検索の境界値を (naive UTC の日時, 「未満」で比較するか) に変換する.

    `YYYY-MM-DD` の日付だけでも ISO8601 の日時でも受け付ける。
    日付だけで upper=True の場合はその日の終わりまでを含めるため、
    翌日 00:00:00 を返して「未満」で比較させる。
    """
    text = value.strip()
    if _DATE_ONLY_PATTERN.match(text):
        try:
            day = date.fromisoformat(text)
        except ValueError as exc:
            raise InvalidDateError(f"日付として解釈できません: {value}") from exc
        start = datetime(day.year, day.month, day.day)
        return (start + timedelta(days=1), True) if upper else (start, False)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise InvalidDateError(
            f"日付として解釈できません: {value} (YYYY-MM-DD か ISO8601 の日時で指定してください)"
        ) from exc
    return _to_naive_utc(parsed), False


# --- 在庫アイテム -------------------------------------------------------


def get_item(db: Session, item_id: int) -> models.InventoryItem:
    item = db.get(models.InventoryItem, item_id)
    if item is None:
        raise NotFoundError(f"inventory item id={item_id} は存在しません")
    return item


def get_item_by_product_id(db: Session, product_id: int) -> models.InventoryItem | None:
    return db.scalar(select(models.InventoryItem).where(models.InventoryItem.product_id == product_id))


def search_items(
    db: Session,
    *,
    product_id: int | None = None,
    product_name: str | None = None,
    min_quantity: int | None = None,
    max_quantity: int | None = None,
    sort: str = "id",
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[models.InventoryItem]]:
    """条件に合う在庫アイテムを検索して (総件数, 一覧) を返す."""
    stmt = select(models.InventoryItem)
    if product_id is not None:
        stmt = stmt.where(models.InventoryItem.product_id == product_id)
    if product_name:
        keyword = f"%{_escape_like(product_name.strip())}%"
        stmt = stmt.where(models.InventoryItem.product_name.ilike(keyword, escape="\\"))
    if min_quantity is not None:
        stmt = stmt.where(models.InventoryItem.quantity >= min_quantity)
    if max_quantity is not None:
        stmt = stmt.where(models.InventoryItem.quantity <= max_quantity)

    count_stmt = select(func.count()).select_from(stmt.subquery())
    total = db.scalar(count_stmt) or 0

    sort_map = {
        "id": (models.InventoryItem.id.asc(),),
        "product_id": (models.InventoryItem.product_id.asc(),),
        "quantity_asc": (models.InventoryItem.quantity.asc(), models.InventoryItem.id.asc()),
        "quantity_desc": (models.InventoryItem.quantity.desc(), models.InventoryItem.id.asc()),
        "name": (models.InventoryItem.product_name.asc(), models.InventoryItem.id.asc()),
        "newest": (models.InventoryItem.created_at.desc(), models.InventoryItem.id.desc()),
        "updated": (models.InventoryItem.updated_at.desc(), models.InventoryItem.id.desc()),
    }
    stmt = stmt.order_by(*sort_map.get(sort, sort_map["id"]))
    stmt = stmt.offset(max(offset, 0)).limit(max(min(limit, 200), 1))
    return total, list(db.scalars(stmt).unique())


def create_item(db: Session, payload: schemas.ItemCreate) -> models.InventoryItem:
    """在庫アイテムを登録する. 初期在庫が 1 以上なら 'initial' の変動履歴も残す."""
    if get_item_by_product_id(db, payload.product_id) is not None:
        raise DuplicateError(f"product_id={payload.product_id} の在庫アイテムはすでに存在します")
    item = models.InventoryItem(
        product_id=payload.product_id,
        product_name=payload.product_name,
        quantity=payload.quantity,
    )
    db.add(item)
    db.flush()
    if payload.quantity > 0:
        db.add(
            models.StockMovement(
                item_id=item.id,
                delta=payload.quantity,
                quantity_after=payload.quantity,
                reason="initial",
                note=payload.note,
                occurred_at=_now(),
            )
        )
    db.commit()
    db.refresh(item)
    return item


def update_item(db: Session, item_id: int, payload: schemas.ItemUpdate) -> models.InventoryItem:
    """在庫アイテムの製品名を更新する. 在庫数はここでは変更できない(履歴を残すため)."""
    item = get_item(db, item_id)
    if payload.product_name is not None:
        item.product_name = payload.product_name
    db.commit()
    db.refresh(item)
    return item


def delete_item(db: Session, item_id: int) -> None:
    """在庫アイテムを削除する. 紐づく変動履歴も一緒に削除される."""
    item = get_item(db, item_id)
    db.delete(item)
    db.commit()


# --- 変動履歴 -----------------------------------------------------------


def search_movements(
    db: Session,
    *,
    item_id: int | None = None,
    product_id: int | None = None,
    product_name: str | None = None,
    min_delta: int | None = None,
    max_delta: int | None = None,
    reason: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    date_to_exclusive: bool = False,
    sort: str = "occurred_desc",
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[models.StockMovement]]:
    """条件に合う変動履歴を検索して (総件数, 一覧) を返す."""
    stmt = select(models.StockMovement).join(models.InventoryItem)
    if item_id is not None:
        stmt = stmt.where(models.StockMovement.item_id == item_id)
    if product_id is not None:
        stmt = stmt.where(models.InventoryItem.product_id == product_id)
    if product_name:
        keyword = f"%{_escape_like(product_name.strip())}%"
        stmt = stmt.where(models.InventoryItem.product_name.ilike(keyword, escape="\\"))
    if min_delta is not None:
        stmt = stmt.where(models.StockMovement.delta >= min_delta)
    if max_delta is not None:
        stmt = stmt.where(models.StockMovement.delta <= max_delta)
    if reason:
        stmt = stmt.where(models.StockMovement.reason == reason.strip())
    if date_from is not None:
        stmt = stmt.where(models.StockMovement.occurred_at >= date_from)
    if date_to is not None:
        if date_to_exclusive:
            stmt = stmt.where(models.StockMovement.occurred_at < date_to)
        else:
            stmt = stmt.where(models.StockMovement.occurred_at <= date_to)

    count_stmt = select(func.count()).select_from(stmt.subquery())
    total = db.scalar(count_stmt) or 0

    sort_map = {
        "occurred_desc": (models.StockMovement.occurred_at.desc(), models.StockMovement.id.desc()),
        "occurred_asc": (models.StockMovement.occurred_at.asc(), models.StockMovement.id.asc()),
        "id": (models.StockMovement.id.asc(),),
        "delta_asc": (models.StockMovement.delta.asc(), models.StockMovement.id.asc()),
        "delta_desc": (models.StockMovement.delta.desc(), models.StockMovement.id.asc()),
    }
    stmt = stmt.order_by(*sort_map.get(sort, sort_map["occurred_desc"]))
    stmt = stmt.offset(max(offset, 0)).limit(max(min(limit, 200), 1))
    return total, list(db.scalars(stmt).unique())


def create_movement(db: Session, payload: schemas.MovementCreate) -> models.StockMovement:
    """製品IDと製品名を指定して在庫を増減させ、変動履歴を1件残す.

    - product_id の在庫アイテムが無ければ、その product_name で在庫 0 から作成する
    - 登録済みの製品名と異なる名前が来たら ProductNameMismatchError
    - 適用後の在庫が負になる場合は InsufficientStockError
    """
    item = get_item_by_product_id(db, payload.product_id)
    if item is None:
        if payload.delta < 0:
            raise InsufficientStockError(
                f"product_id={payload.product_id} の在庫はありません"
                f"(現在の在庫 0 個, 要求 {payload.delta} 個)"
            )
        item = models.InventoryItem(
            product_id=payload.product_id,
            product_name=payload.product_name,
            quantity=0,
        )
        db.add(item)
        db.flush()
    elif item.product_name != payload.product_name:
        raise ProductNameMismatchError(
            f"product_id={payload.product_id} の登録済みの製品名は "
            f"'{item.product_name}' です(指定された製品名: '{payload.product_name}')"
        )

    quantity_after = item.quantity + payload.delta
    if quantity_after < 0:
        raise InsufficientStockError(
            f"product_id={payload.product_id} '{item.product_name}' の在庫が不足しています"
            f"(現在の在庫 {item.quantity} 個, 要求 {payload.delta} 個)"
        )

    movement = models.StockMovement(
        item_id=item.id,
        delta=payload.delta,
        quantity_after=quantity_after,
        reason=payload.reason,
        note=payload.note,
        occurred_at=_to_naive_utc(payload.occurred_at) if payload.occurred_at is not None else _now(),
    )
    item.quantity = quantity_after
    db.add(movement)
    db.commit()
    db.refresh(movement)
    return movement


def stats(db: Session) -> dict[str, int | None]:
    """在庫数・履歴件数・在庫切れ件数などを返す(MCP からの概要取得に利用)."""
    return {
        "item_count": db.scalar(select(func.count()).select_from(models.InventoryItem)) or 0,
        "total_quantity": db.scalar(select(func.sum(models.InventoryItem.quantity))) or 0,
        "movement_count": db.scalar(select(func.count()).select_from(models.StockMovement)) or 0,
        "min_quantity": db.scalar(select(func.min(models.InventoryItem.quantity))),
        "max_quantity": db.scalar(select(func.max(models.InventoryItem.quantity))),
        "out_of_stock_count": db.scalar(
            select(func.count()).select_from(models.InventoryItem).where(models.InventoryItem.quantity == 0)
        )
        or 0,
    }
