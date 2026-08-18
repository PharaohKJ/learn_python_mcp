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


class TagBase(BaseModel):
    """タグの共通項目."""

    name: str = Field(..., min_length=1, max_length=64, description="タグ名 (例: パソコン)")
    description: str | None = Field(None, description="タグの説明")

    _normalize_name = field_validator("name")(_strip_required)


class TagCreate(TagBase):
    """タグ作成リクエスト."""


class TagUpdate(BaseModel):
    """タグ更新リクエスト(部分更新)."""

    name: str | None = Field(None, min_length=1, max_length=64)
    description: str | None = None

    _normalize_name = field_validator("name")(_strip_optional)


class TagRead(TagBase):
    """タグ応答."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime


class ProductBase(BaseModel):
    """商品の共通項目."""

    name: str = Field(..., min_length=1, max_length=128, description="商品名 (例: パソコン)")
    description: str | None = Field(None, description="商品詳細")
    price: int = Field(..., ge=0, description="値段(円・税込の整数)")

    _normalize_name = field_validator("name")(_strip_required)


class ProductCreate(ProductBase):
    """商品作成リクエスト. tags はタグ名の配列で、存在しないタグは自動作成される."""

    tags: list[str] = Field(default_factory=list, description="タグ名の配列 (例: [\"機材\", \"パソコン\"])")


class ProductUpdate(BaseModel):
    """商品更新リクエスト(部分更新). tags を指定するとタグを置き換える."""

    name: str | None = Field(None, min_length=1, max_length=128)
    description: str | None = None
    price: int | None = Field(None, ge=0)
    tags: list[str] | None = None

    _normalize_name = field_validator("name")(_strip_optional)


class ProductRead(ProductBase):
    """商品応答."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    tags: list[TagRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class ProductList(BaseModel):
    """商品一覧応答."""

    total: int = Field(..., description="条件に一致した件数")
    items: list[ProductRead] = Field(default_factory=list)


class TagList(BaseModel):
    """タグ一覧応答."""

    total: int
    items: list[TagRead] = Field(default_factory=list)


class Message(BaseModel):
    """単純なメッセージ応答."""

    detail: str
