"""Inventory report, movement ledger, and adjustment schemas."""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..models.inventory_movement import InventoryMovementType, InventoryReason
from .product import ProductOut

InventoryStatus = Literal["all", "in", "low", "out"]
InventorySort = Literal[
    "urgency", "name", "stock-asc", "stock-desc", "updated-desc", "value-desc"
]
AdjustmentMode = Literal["add", "reduce", "set"]


class InventoryItemOut(BaseModel):
    """One product on the stock report."""

    id: uuid.UUID
    name: str
    slug: str
    sku: str | None = None
    category: str | None = None
    category_name: str | None = None
    image_url: str
    price: Decimal
    stock_quantity: int
    reserved_quantity: int = 0
    sold_quantity: int = 0
    in_stock: bool
    is_low_stock: bool
    is_active: bool
    updated_at: datetime

    @classmethod
    def from_entity(
        cls,
        product,
        *,
        reserved_quantity: int = 0,
        sold_quantity: int = 0,
        low_stock_threshold: int = 10,
    ) -> "InventoryItemOut":
        category = getattr(product, "category", None)
        return cls(
            id=product.id,
            name=product.name,
            slug=product.slug,
            sku=product.sku,
            category=category.slug if category else None,
            category_name=category.name if category else None,
            image_url=product.image_url,
            price=product.price,
            stock_quantity=product.stock_quantity,
            reserved_quantity=reserved_quantity,
            sold_quantity=sold_quantity,
            in_stock=product.stock_quantity > 0,
            is_low_stock=0 < product.stock_quantity <= low_stock_threshold,
            is_active=product.is_active,
            updated_at=product.updated_at,
        )


class InventoryPageOut(BaseModel):
    """Paginated stock report plus catalogue-wide tallies."""

    products: list[InventoryItemOut]
    total: int
    page: int
    limit: int
    pages: int
    sort: str
    filters: dict[str, object] = Field(default_factory=dict)
    low_stock_threshold: int


class InventorySummaryOut(BaseModel):
    """Dashboard totals. ``reserved`` and ``sold`` come from order history."""

    total_products: int
    active_products: int
    available_units: int
    reserved_units: int
    sold_units: int
    inventory_value: Decimal
    low_stock: int
    out_of_stock: int
    in_stock: int
    low_stock_threshold: int


class InventoryMovementOut(BaseModel):
    """One immutable ledger entry, enriched with product identity."""

    id: uuid.UUID
    product_id: uuid.UUID
    product_name: str | None = None
    product_slug: str | None = None
    sku: str | None = None
    movement_type: InventoryMovementType
    reason: str
    note: str | None = None
    quantity_change: int
    previous_quantity: int
    new_quantity: int
    reference_type: str | None = None
    reference_id: str | None = None
    performed_by_id: uuid.UUID | None = None
    performed_by_name: str | None = None
    performed_by_email: str | None = None
    created_at: datetime

    @classmethod
    def from_entity(cls, movement) -> "InventoryMovementOut":
        product = getattr(movement, "product", None)
        return cls(
            id=movement.id,
            product_id=movement.product_id,
            product_name=getattr(product, "name", None),
            product_slug=getattr(product, "slug", None),
            sku=getattr(product, "sku", None),
            movement_type=movement.movement_type,
            reason=movement.reason,
            note=movement.note,
            quantity_change=movement.quantity_change,
            previous_quantity=movement.previous_quantity,
            new_quantity=movement.new_quantity,
            reference_type=movement.reference_type,
            reference_id=movement.reference_id,
            performed_by_id=movement.performed_by_id,
            performed_by_name=movement.performed_by_name,
            performed_by_email=movement.performed_by_email,
            created_at=movement.created_at,
        )


class InventoryMovementPage(BaseModel):
    movements: list[InventoryMovementOut]
    total: int
    page: int
    limit: int
    pages: int
    filters: dict[str, object] = Field(default_factory=dict)


class InventoryMovementSummaryOut(BaseModel):
    """Totals for the ledger in the requested date range."""

    total_movements: int
    total_in: int
    total_out: int
    net_change: int
    by_type: dict[str, int] = Field(default_factory=dict)
    by_reason: dict[str, int] = Field(default_factory=dict)


class InventoryAdjustmentIn(BaseModel):
    """Mode-based manual adjustment used by the inventory screen.

    ``add`` and ``reduce`` are relative and require a positive ``quantity``;
    ``set`` is an absolute physical count and may be zero.
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    mode: AdjustmentMode
    quantity: int = Field(ge=0, le=10_000_000)
    reason: InventoryReason = InventoryReason.OTHER
    note: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def _quantity_matches_mode(self) -> "InventoryAdjustmentIn":
        if self.mode in {"add", "reduce"} and self.quantity <= 0:
            raise ValueError("quantity must be greater than zero for add or reduce")
        return self


class InventoryAdjustmentOut(BaseModel):
    product: ProductOut
    movement: InventoryMovementOut
    previous_quantity: int
    new_quantity: int
    delta: int
    reason: str
    note: str | None = None


__all__ = [
    "AdjustmentMode",
    "InventoryAdjustmentIn",
    "InventoryAdjustmentOut",
    "InventoryItemOut",
    "InventoryMovementOut",
    "InventoryMovementPage",
    "InventoryMovementSummaryOut",
    "InventoryPageOut",
    "InventorySort",
    "InventoryStatus",
    "InventorySummaryOut",
]
