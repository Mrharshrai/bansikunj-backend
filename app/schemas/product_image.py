"""Product gallery image request/response schemas."""
from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ProductImageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    url: str
    alt_text: str | None = None
    is_primary: bool
    display_order: int
    created_at: datetime

    @classmethod
    def from_entity(cls, image) -> "ProductImageOut":
        return cls(
            id=image.id,
            product_id=image.product_id,
            url=image.url,
            alt_text=image.alt_text,
            is_primary=image.is_primary,
            display_order=image.display_order,
            created_at=image.created_at,
        )


class ProductImageUpdate(BaseModel):
    """Patch an existing gallery image.

    ``alt_text`` accepts an explicit ``null`` (to clear it), which is why the
    service reads ``exclude_unset`` rather than treating ``None`` as absent.
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    alt_text: str | None = Field(default=None, max_length=255)
    is_primary: bool | None = None
    display_order: int | None = Field(default=None, ge=0, le=100_000)


class ProductImageList(BaseModel):
    images: list[ProductImageOut]
    total: int


__all__ = ["ProductImageList", "ProductImageOut", "ProductImageUpdate"]
