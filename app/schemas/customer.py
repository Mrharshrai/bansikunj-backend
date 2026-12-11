"""Customer administration schemas.

These are admin-facing projections of customers, their addresses, orders and
lifetime spending. No authentication secret (password hash, refresh token,
verification token) is ever part of a response.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from ..models.order import OrderStatus, PaymentMethod
from ..models.payment import PaymentStatus
from .order import OrderOut


class CustomerAddressOut(BaseModel):
    """A customer's delivery address, safe to show an admin."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    label: str
    full_name: str
    phone: str
    line1: str
    line2: str | None = None
    city: str
    state: str
    pincode: str
    country: str
    is_default: bool
    created_at: datetime


class CustomerOrderOut(BaseModel):
    """A lightweight order summary for a customer's history."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: OrderStatus
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    customer_name: str
    address: str
    item_count: int
    line_count: int
    subtotal: Decimal
    delivery_charge: Decimal
    discount: Decimal
    total: Decimal
    created_at: datetime
    updated_at: datetime


class CustomerOut(BaseModel):
    """A customer profile plus lifetime activity, safe to show an admin."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str
    phone: str | None = None
    role: str
    is_active: bool
    is_email_verified: bool
    created_at: datetime
    updated_at: datetime

    #: Lifetime activity, computed server-side.
    total_orders: int = 0
    lifetime_spending: Decimal = Decimal("0.00")
    last_order_at: datetime | None = None

    addresses: list[CustomerAddressOut] = Field(default_factory=list)
    recent_orders: list[CustomerOrderOut] = Field(default_factory=list)


class CustomerPage(BaseModel):
    customers: list[CustomerOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    limit: int = 20
    pages: int = 0

    @classmethod
    def build(
        cls, customers: list[CustomerOut], *, total: int, page: int, limit: int
    ) -> "CustomerPage":
        pages = (total + limit - 1) // limit if limit else 0
        return cls(customers=customers, total=total, page=page, limit=limit, pages=pages)


class CustomerStatusUpdate(BaseModel):
    """Admin toggle for a customer's ability to sign in and order."""

    is_active: bool


__all__ = [
    "CustomerAddressOut",
    "CustomerOrderOut",
    "CustomerOut",
    "CustomerPage",
    "CustomerStatusUpdate",
]
