"""Coupon and promotion models.

A coupon is the single source of truth for a discount. Every discount granted
on an order is backed by a coupon row plus an append-only ``coupon_usages``
ledger row, written in the same transaction as the order.

Redemption rules live in :class:`app.services.pricing_service.PricingService`;
the model only enforces what the database can (code uniqueness, non-negative
money, expiry after start, positive limits).
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..core.database import Base


class CouponDiscountType(StrEnum):
    """How ``discount_value`` is interpreted.

    ``percentage``: ``discount = min(subtotal * value / 100, max_discount)``.
    ``fixed``:      ``discount = min(value, subtotal, max_discount)``.

    Combining with sale prices: the discount base is the line subtotal at the
    price actually charged (``order_items.unit_price``), which may already
    reflect a product sale price relative to ``mrp``. Coupons therefore *stack*
    with product sale prices -- they discount what the customer pays, not
    ``mrp``.
    """

    PERCENTAGE = "percentage"
    FIXED = "fixed"


coupon_discount_type_enum = SAEnum(
    CouponDiscountType,
    name="coupon_discount_type",
    values_callable=lambda enum_cls: [member.value for member in enum_cls],
    native_enum=True,
)


class Coupon(Base):
    """One promotion code and the rules governing when it may be redeemed.

    ``is_active`` is a soft switch: deactivating a coupon rejects new
    redemptions immediately while preserving the usage history of orders that
    already redeemed it. Coupons are never hard-deleted because orders snapshot
    their code.
    """

    __mapper_args__ = {"eager_defaults": True}
    __tablename__ = "coupons"
    __table_args__ = (
        CheckConstraint("discount_value > 0", name="discount_value_positive"),
        CheckConstraint("min_order_value >= 0", name="min_order_value_non_negative"),
        CheckConstraint("max_discount >= 0", name="max_discount_non_negative"),
        CheckConstraint(
            "usage_limit_per_customer > 0",
            name="usage_limit_per_customer_positive",
        ),
        CheckConstraint("expiry_date > start_date", name="expiry_after_start"),
        CheckConstraint("char_length(code) > 0", name="code_not_empty"),
        UniqueConstraint("code", name="uq_coupons_code"),
        Index("ix_coupons_code", "code"),
        Index("ix_coupons_is_active", "is_active"),
        Index("ix_coupons_expiry_date", "expiry_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    #: Stored upper-case, trimmed. Lookups are case-insensitive by folding input
    #: to upper case before this indexed equality check.
    code: Mapped[str] = mapped_column(String(50), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    discount_type: Mapped[CouponDiscountType] = mapped_column(
        coupon_discount_type_enum, nullable=False
    )
    #: Percent value (e.g. ``10`` means 10%) when ``percentage``, else a fixed
    #: currency amount (e.g. ``50.00``) when ``fixed``.
    discount_value: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    #: Order subtotal must reach this before the coupon applies. Zero means no
    #: minimum.
    min_order_value: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    #: Ceiling on the discount granted. Zero means no cap.
    max_discount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    #: NULL = unlimited total redemptions.
    usage_limit_total: Mapped[int | None] = mapped_column(nullable=True)
    #: Maximum redemptions per customer.
    usage_limit_per_customer: Mapped[int] = mapped_column(
        nullable=False, default=1, server_default="1"
    )
    start_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expiry_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(
        nullable=False, default=True, server_default="true"
    )
    first_order_only: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    applicable_products: Mapped[list["CouponApplicableProduct"]] = relationship(  # noqa: F821
        back_populates="coupon",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    applicable_categories: Mapped[list["CouponApplicableCategory"]] = relationship(  # noqa: F821
        back_populates="coupon",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    usages: Mapped[list["CouponUsage"]] = relationship(  # noqa: F821
        back_populates="coupon",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="CouponUsage.used_at.desc()",
    )
    orders: Mapped[list["Order"]] = relationship(  # noqa: F821
        back_populates="coupon", lazy="selectin"
    )

    def __repr__(self) -> str:
        return (
            f"<Coupon id={self.id} code={self.code!r} "
            f"type={self.discount_type.value} value={self.discount_value}>"
        )


class CouponApplicableProduct(Base):
    """A product a coupon applies to. Empty set means all products."""

    __tablename__ = "coupon_applicable_products"
    __table_args__ = (
        Index("ix_coupon_applicable_products_coupon_id", "coupon_id"),
    )

    coupon_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("coupons.id", ondelete="CASCADE"),
        nullable=False,
        primary_key=True,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
        primary_key=True,
    )

    coupon: Mapped["Coupon"] = relationship(back_populates="applicable_products")  # noqa: F821


class CouponApplicableCategory(Base):
    """A category a coupon applies to. Empty set means all categories."""

    __tablename__ = "coupon_applicable_categories"
    __table_args__ = (
        Index("ix_coupon_applicable_categories_coupon_id", "coupon_id"),
    )

    coupon_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("coupons.id", ondelete="CASCADE"),
        nullable=False,
        primary_key=True,
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("categories.id", ondelete="CASCADE"),
        nullable=False,
        primary_key=True,
    )

    coupon: Mapped["Coupon"] = relationship(back_populates="applicable_categories")  # noqa: F821


class CouponUsage(Base):
    """Append-only ledger of one coupon redemption on one order by one user."""

    __tablename__ = "coupon_usages"
    __table_args__ = (
        CheckConstraint("discount_amount >= 0", name="discount_amount_non_negative"),
        Index("ix_coupon_usages_coupon_id", "coupon_id"),
        Index("ix_coupon_usages_user_id", "user_id"),
        Index("ix_coupon_usages_order_id", "order_id"),
        Index("ix_coupon_usages_used_at", "used_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    coupon_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("coupons.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )

    coupon: Mapped["Coupon"] = relationship(back_populates="usages")  # noqa: F821

    def __repr__(self) -> str:
        return (
            f"<CouponUsage id={self.id} coupon_id={self.coupon_id} "
            f"user_id={self.user_id} order_id={self.order_id}>"
        )


__all__ = [
    "Coupon",
    "CouponApplicableCategory",
    "CouponApplicableProduct",
    "CouponDiscountType",
    "CouponUsage",
    "coupon_discount_type_enum",
]
