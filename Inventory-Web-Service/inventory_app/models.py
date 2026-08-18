"""SQLAlchemy モデル定義(正規化された在庫アイテム・変動履歴構造)."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """全モデルの基底クラス."""


def _now() -> datetime:
    return datetime.now(tz=timezone.utc)


class InventoryItem(Base):
    """製品ごとの在庫(例: 製品ID 1 / パソコン / 在庫 12 個)."""

    __tablename__ = "inventory_items"
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_inventory_items_quantity_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(Integer, unique=True, nullable=False, index=True)
    product_name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    quantity: Mapped[int] = mapped_column(Integer, default=0, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now, nullable=False
    )

    # item を削除すると履歴も一緒に消える(DB 側の ON DELETE CASCADE に任せる)
    movements: Mapped[list["StockMovement"]] = relationship(
        back_populates="item",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="StockMovement.occurred_at.desc()",
    )


class StockMovement(Base):
    """在庫の変動履歴(入庫は delta が正、出庫は負)."""

    __tablename__ = "stock_movements"
    __table_args__ = (CheckConstraint("delta <> 0", name="ck_stock_movements_delta_not_zero"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    delta: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    quantity_after: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)

    item: Mapped[InventoryItem] = relationship(back_populates="movements", lazy="joined")

    @property
    def product_id(self) -> int:
        """所属する在庫アイテムの製品ID(応答スキーマ用)."""
        return self.item.product_id

    @property
    def product_name(self) -> str:
        """所属する在庫アイテムの製品名(応答スキーマ用)."""
        return self.item.product_name
