"""SQLAlchemy モデル定義(正規化された商品・タグ構造)."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Table, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """全モデルの基底クラス."""


def _now() -> datetime:
    return datetime.now(tz=timezone.utc)


# 商品とタグの多対多を表す中間テーブル(正規化のための連結テーブル)
product_tags = Table(
    "product_tags",
    Base.metadata,
    Column("product_id", Integer, ForeignKey("products.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
    UniqueConstraint("product_id", "tag_id", name="uq_product_tag"),
)


class Tag(Base):
    """商品に付けるタグ(例: 機材, パソコン)."""

    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)

    products: Mapped[list["Product"]] = relationship(
        secondary=product_tags,
        back_populates="tags",
        lazy="selectin",
    )


class Product(Base):
    """商品(例: パソコン / 100000円 / タグ: 機材, パソコン)."""

    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    price: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now, nullable=False
    )

    tags: Mapped[list[Tag]] = relationship(
        secondary=product_tags,
        back_populates="products",
        lazy="selectin",
        order_by="Tag.name",
    )
