"""Pydantic スキーマ(API の入出力定義)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _strip_required(value: str) -> str:
    """前後の空白を除去し、空文字なら検証エラーにする."""
    stripped = value.strip()
    if not stripped:
        raise ValueError("空文字は指定できません")
    return stripped


def _strip_optional(value: str | None) -> str | None:
    return _strip_required(value) if value is not None else None


class ItemBase(BaseModel):
    """在庫アイテムの共通項目."""

    product_id: int = Field(..., description="商品カタログ側の商品ID (例: 1)")
    product_name: str = Field(..., min_length=1, max_length=128, description="製品名 (例: パソコン)")

    _normalize_product_name = field_validator("product_name")(_strip_required)


class ItemCreate(ItemBase):
    """在庫アイテム登録リクエスト.

    quantity > 0 のときは reason='initial' の変動履歴が1件記録される(note はその履歴に残る)。
    """

    quantity: int = Field(0, ge=0, description="初期在庫数(0 以上)")
    note: str | None = Field(None, description="初期在庫の履歴に残すメモ")


class ItemUpdate(BaseModel):
    """在庫アイテム更新リクエスト(部分更新).

    変更できるのは製品名だけ。在庫数は必ず履歴を残すため、
    このエンドポイントでは変更できず POST /movements で増減させる。
    """

    product_name: str | None = Field(None, min_length=1, max_length=128, description="新しい製品名")

    _normalize_product_name = field_validator("product_name")(_strip_optional)


class ItemRead(ItemBase):
    """在庫アイテム応答."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    quantity: int
    created_at: datetime
    updated_at: datetime


class MovementCreate(BaseModel):
    """在庫増減リクエスト(製品IDと製品名を指定して在庫を増減させる).

    delta は正で入庫、負で出庫。0 は指定できない。
    product_id の在庫アイテムが無ければ product_name で自動作成される。
    """

    product_id: int = Field(..., description="商品カタログ側の商品ID (例: 1)")
    product_name: str = Field(..., min_length=1, max_length=128, description="製品名 (例: パソコン)")
    delta: int = Field(..., description="増減数(正で入庫・負で出庫、0 は不可)")
    reason: str | None = Field(None, max_length=64, description="変動理由 (例: purchase, sale)")
    note: str | None = Field(None, description="変動のメモ")
    occurred_at: datetime | None = Field(None, description="変動日時(省略時は現在時刻 UTC)")

    _normalize_product_name = field_validator("product_name")(_strip_required)

    @field_validator("delta")
    @classmethod
    def _reject_zero_delta(cls, value: int) -> int:
        """0 の増減は履歴として意味がないので受け付けない."""
        if value == 0:
            raise ValueError("delta に 0 は指定できません")
        return value


class MovementRead(BaseModel):
    """在庫変動履歴の応答."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    item_id: int
    product_id: int
    product_name: str
    delta: int
    quantity_after: int
    reason: str | None = None
    note: str | None = None
    occurred_at: datetime
    created_at: datetime


class ItemList(BaseModel):
    """在庫アイテム一覧応答."""

    total: int = Field(..., description="条件に一致した件数")
    items: list[ItemRead] = Field(default_factory=list)


class MovementList(BaseModel):
    """在庫変動履歴一覧応答."""

    total: int = Field(..., description="条件に一致した件数")
    items: list[MovementRead] = Field(default_factory=list)


class Message(BaseModel):
    """単純なメッセージ応答."""

    detail: str
