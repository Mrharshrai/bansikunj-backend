"""Coupon request/response schemas.

Money is always a ``Decimal`` (serialised as a string) and datetimes are
ISO-8601. A coupon code is normalised to upper case on input and stored that
way, so lookups are a single indexed equality check.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..models.coupon import CouponDiscountType


class CouponCode(BaseModel):
    """A single coupon code, normalised to upper case."""

    model_config = ConfigDict(str_strip_whitespace=True)

    coupon_code: str = Field(min_length=1, max_length=50)

    @field_validator("coupon_code")
    @classmethod
    def _normalise(cls, value: str) -> str:
        return value.strip().upper()


class CouponCreate(BaseModel):
    """Create a promotion code."""

    model_config = ConfigDict(str_strip_whitespace=True)

    code: str = Field(min_length=1, max_length=50)
    description: str = Field(min_length=1, max_length=1000)
    discount_type: CouponDiscountType = CouponDiscountType.PERCENTAGE
    discount_value: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    min_order_value: Decimal = Field(default=Decimal("0.00"), ge=0, max_digits=12, decimal_places=2)
    max_discount: Decimal = Field(default=Decimal("0.00"), ge=0, max_digits=12, decimal_places=2)
    usage_limit_total: int | None = Field(default=None, ge=1)
    usage_limit_per_customer: int = Field(default=1, ge=1)
    start_date: datetime
    expiry_date: datetime
    is_active: bool = True
    first_order_only: bool = False
    applicable_product_ids: list[uuid.UUID] = Field(default_factory=list)
    applicable_category_ids: list[uuid.UUID] = Field(default_factory=list)

    @field_validator("code")
    @classmethod
    def _normalise_code(cls, value: str) -> str:
        return value.strip().upper()

    @model_validator(mode="after")
    def _dates_and_limits(self) -> "CouponCreate":
        if self.expiry_date <= self.start_date:
            raise ValueError("Expiry date must be after the start date")
        if self.max_discount > 0 and self.max_discount < self.discount_value:
            # A fixed coupon whose cap is below its value can never grant the
            # full value; reject rather than silently discount less.
            if self.discount_type is CouponDiscountType.FIXED:
                raise ValueError("max_discount cannot be below discount_value for a fixed coupon")
        return self


class CouponUpdate(BaseModel):
    """Partial update; only fields present in the body are changed."""

    model_config = ConfigDict(str_strip_whitespace=True)

    description: str | None = Field(default=None, min_length=1, max_length=1000)
    discount_type: CouponDiscountType | None = None
    discount_value: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    min_order_value: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    max_discount: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    usage_limit_total: int | None = Field(default=None, ge=1)
    usage_limit_per_customer: int | None = Field(default=None, ge=1)
    start_date: datetime | None = None
    expiry_date: datetime | None = None
    is_active: bool | None = None
    first_order_only: bool | None = None
    applicable_product_ids: list[uuid.UUID] | None = None
    applicable_category_ids: list[uuid.UUID] | None = None


class CouponOut(BaseModel):
    """A coupon as returned to the admin dashboard."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    description: str
    discount_type: CouponDiscountType
    discount_value: Decimal
    min_order_value: Decimal
    max_discount: Decimal
    usage_limit_total: int | None = None
    usage_limit_per_customer: int
    start_date: datetime
    expiry_date: datetime
    is_active: bool
    first_order_only: bool
    applicable_product_ids: list[uuid.UUID] = Field(default_factory=list)
    applicable_category_ids: list[uuid.UUID] = Field(default_factory=list)
    usage_count: int = 0
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_entity(cls, coupon, *, usage_count: int = 0) -> "CouponOut":
        return cls(
            id=coupon.id,
            code=coupon.code,
            description=coupon.description,
            discount_type=coupon.discount_type,
            discount_value=coupon.discount_value,
            min_order_value=coupon.min_order_value,
            max_discount=coupon.max_discount,
            usage_limit_total=coupon.usage_limit_total,
            usage_limit_per_customer=coupon.usage_limit_per_customer,
            start_date=coupon.start_date,
            expiry_date=coupon.expiry_date,
            is_active=coupon.is_active,
            first_order_only=coupon.first_order_only,
            applicable_product_ids=[p.product_id for p in coupon.applicable_products],
            applicable_category_ids=[c.category_id for c in coupon.applicable_categories],
            usage_count=usage_count,
            created_at=coupon.created_at,
            updated_at=coupon.updated_at,
        )


class CouponValidateOut(BaseModel):
    """Preview of what a coupon would discount on the current order."""

    eligible: bool
    coupon_code: str | None = None
    discount_type: CouponDiscountType | None = None
    discount_value: Decimal | None = None
    discount_amount: Decimal = Decimal("0.00")
    discount_base: Decimal = Decimal("0.00")
    message: str


class CouponUsageOut(BaseModel):
    """One redemption in a coupon's usage history."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    coupon_id: uuid.UUID
    coupon_code: str | None = None
    user_id: uuid.UUID
    order_id: uuid.UUID
    discount_amount: Decimal
    used_at: datetime

    @classmethod
    def from_entity(cls, usage, *, coupon_code: str | None = None) -> "CouponUsageOut":
        return cls(
            id=usage.id,
            coupon_id=usage.coupon_id,
            coupon_code=coupon_code,
            user_id=usage.user_id,
            order_id=usage.order_id,
            discount_amount=usage.discount_amount,
            used_at=usage.used_at,
        )


class CouponPage(BaseModel):
    coupons: list[CouponOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    limit: int = 20
    pages: int = 0

    @classmethod
    def build(
        cls, coupons: list[CouponOut], *, total: int, page: int, limit: int
    ) -> "CouponPage":
        pages = (total + limit - 1) // limit if limit else 0
        return cls(coupons=coupons, total=total, page=page, limit=limit, pages=pages)


class CouponUsagePage(BaseModel):
    usages: list[CouponUsageOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    limit: int = 20
    pages: int = 0

    @classmethod
    def build(
        cls, usages: list[CouponUsageOut], *, total: int, page: int, limit: int
    ) -> "CouponUsagePage":
        pages = (total + limit - 1) // limit if limit else 0
        return cls(usages=usages, total=total, page=page, limit=limit, pages=pages)


__all__ = [
    "CouponCode",
    "CouponCreate",
    "CouponDiscountType",
    "CouponOut",
    "CouponPage",
    "CouponUpdate",
    "CouponUsageOut",
    "CouponUsagePage",
    "CouponValidateOut",
]
