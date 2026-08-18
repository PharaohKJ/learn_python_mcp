"""データアクセス層(商品・タグの CRUD 実装)."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import models, schemas


class NotFoundError(Exception):
    """対象のレコードが見つからない場合の例外."""


class DuplicateError(Exception):
    """一意制約に反する場合の例外."""


# --- タグ ---------------------------------------------------------------


def get_tag(db: Session, tag_id: int) -> models.Tag:
    tag = db.get(models.Tag, tag_id)
    if tag is None:
        raise NotFoundError(f"tag id={tag_id} は存在しません")
    return tag


def get_tag_by_name(db: Session, name: str) -> models.Tag | None:
    return db.scalar(select(models.Tag).where(models.Tag.name == name.strip()))


def _escape_like(value: str) -> str:
    """LIKE のワイルドカード(% と _)をエスケープする."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_tags(db: Session, *, q: str | None = None) -> list[models.Tag]:
    stmt = select(models.Tag).order_by(models.Tag.name)
    if q:
        stmt = stmt.where(models.Tag.name.like(f"%{_escape_like(q)}%", escape="\\"))
    return list(db.scalars(stmt))


def create_tag(db: Session, payload: schemas.TagCreate) -> models.Tag:
    if get_tag_by_name(db, payload.name) is not None:
        raise DuplicateError(f"タグ '{payload.name}' はすでに存在します")
    tag = models.Tag(name=payload.name, description=payload.description)
    db.add(tag)
    db.commit()
    db.refresh(tag)
    return tag


def update_tag(db: Session, tag_id: int, payload: schemas.TagUpdate) -> models.Tag:
    tag = get_tag(db, tag_id)
    if payload.name is not None and payload.name != tag.name:
        if get_tag_by_name(db, payload.name) is not None:
            raise DuplicateError(f"タグ '{payload.name}' はすでに存在します")
        tag.name = payload.name
    if "description" in payload.model_fields_set:
        tag.description = payload.description
    db.commit()
    db.refresh(tag)
    return tag


def delete_tag(db: Session, tag_id: int) -> None:
    tag = get_tag(db, tag_id)
    db.delete(tag)
    db.commit()


def _resolve_tags(db: Session, names: list[str]) -> list[models.Tag]:
    """タグ名の配列から Tag を取得し、存在しないものは作成する."""
    resolved: list[models.Tag] = []
    for raw in names:
        name = raw.strip()
        if not name:
            continue
        tag = get_tag_by_name(db, name)
        if tag is None:
            tag = models.Tag(name=name)
            db.add(tag)
            db.flush()
        if tag not in resolved:
            resolved.append(tag)
    return resolved


# --- 商品 ---------------------------------------------------------------


def get_product(db: Session, product_id: int) -> models.Product:
    product = db.get(models.Product, product_id)
    if product is None:
        raise NotFoundError(f"product id={product_id} は存在しません")
    return product


def search_products(
    db: Session,
    *,
    q: str | None = None,
    min_price: int | None = None,
    max_price: int | None = None,
    tags: list[str] | None = None,
    match_all_tags: bool = False,
    sort: str = "id",
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[models.Product]]:
    """条件に合う商品を検索して (総件数, 一覧) を返す."""
    stmt = select(models.Product)
    if q:
        keyword = f"%{_escape_like(q)}%"
        stmt = stmt.where(
            models.Product.name.ilike(keyword, escape="\\")
            | models.Product.description.ilike(keyword, escape="\\")
        )
    if min_price is not None:
        stmt = stmt.where(models.Product.price >= min_price)
    if max_price is not None:
        stmt = stmt.where(models.Product.price <= max_price)

    normalized_tags = [t.strip() for t in (tags or []) if t and t.strip()]
    if normalized_tags:
        if match_all_tags:
            for name in normalized_tags:
                stmt = stmt.where(models.Product.tags.any(models.Tag.name == name))
        else:
            stmt = stmt.where(models.Product.tags.any(models.Tag.name.in_(normalized_tags)))

    count_stmt = select(func.count()).select_from(stmt.subquery())
    total = db.scalar(count_stmt) or 0

    sort_map = {
        "id": models.Product.id.asc(),
        "price_asc": models.Product.price.asc(),
        "price_desc": models.Product.price.desc(),
        "name": models.Product.name.asc(),
        "newest": models.Product.created_at.desc(),
    }
    stmt = stmt.order_by(sort_map.get(sort, models.Product.id.asc()))
    stmt = stmt.offset(max(offset, 0)).limit(max(min(limit, 200), 1))
    return total, list(db.scalars(stmt).unique())


def create_product(db: Session, payload: schemas.ProductCreate) -> models.Product:
    product = models.Product(
        name=payload.name,
        description=payload.description,
        price=payload.price,
        tags=_resolve_tags(db, payload.tags),
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def update_product(db: Session, product_id: int, payload: schemas.ProductUpdate) -> models.Product:
    product = get_product(db, product_id)
    if payload.name is not None:
        product.name = payload.name
    if "description" in payload.model_fields_set:
        product.description = payload.description
    if payload.price is not None:
        product.price = payload.price
    if payload.tags is not None:
        product.tags = _resolve_tags(db, payload.tags)
    db.commit()
    db.refresh(product)
    return product


def delete_product(db: Session, product_id: int) -> None:
    product = get_product(db, product_id)
    db.delete(product)
    db.commit()


def stats(db: Session) -> dict[str, int | float | None]:
    """商品数・タグ数・価格統計を返す(MCP からの概要取得に利用)."""
    return {
        "product_count": db.scalar(select(func.count()).select_from(models.Product)) or 0,
        "tag_count": db.scalar(select(func.count()).select_from(models.Tag)) or 0,
        "min_price": db.scalar(select(func.min(models.Product.price))),
        "max_price": db.scalar(select(func.max(models.Product.price))),
        "avg_price": db.scalar(select(func.avg(models.Product.price))),
    }
