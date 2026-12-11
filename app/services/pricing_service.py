"""Centralised pricing and discount engine.

Every amount a customer pays is computed here, never trusted from the frontend:

* product subtotal (line price x quantity, priced from the catalogue)
* eligible coupon discount
* delivery charge (free above the configured threshold)
* final payable total

``OrderTotals`` and :func:`compute_totals` live here so the discount engine and
order placement share one arithmetic implementation.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import Settings, get_settings
from ..core.exceptions import ConflictError, NotFoundError, ValidationError
from ..core.logging import get_logger
from ..models.coupon import Coupon, CouponDiscountType
from ..repositories.coupon_repository import CouponRepository

logger = get_logger(__name__)


@dataclass(frozen=True)
class OrderTotals:
    """The computed money on an order.

    A frozen dataclass rather than a dict so the arithmetic can be unit-tested
    without a database, and so nothing downstream can mutate a total that has
    already been checked against the database constraints.
    """

    subtotal: Decimal
    delivery_charge: Decimal
    discount: Decimal
    total: Decimal
    free_delivery_applied: bool


def compute_totals(
    subtotal: Decimal,
    *,
    delivery_charge: Decimal,
    free_delivery_threshold: Decimal,
    discount: Decimal = Decimal("0.00"),
) -> OrderTotals:
    """Turn a subtotal into the four numbers an order is stored with.

    Delivery is free at or above ``free_delivery_threshold``. A threshold of
    zero means "never free" (every order pays the charge), which is the escape
    hatch for turning the promotion off without a code change.

    The arithmetic is ``Decimal`` throughout. Prices are ``NUMERIC(12,2)`` in
    the database, and float money would eventually produce a total that differs
    from the sum of its own line totals.

    ``discount`` is capped at the subtotal so a coupon can never drive the
    total below the delivery charge, which keeps ``total >= 0`` and the
    database ``total_consistent`` check satisfied.
    """
    subtotal = subtotal.quantize(Decimal("0.01"))
    discount = min(max(discount, Decimal("0.00")), subtotal).quantize(Decimal("0.01"))
    qualifies = free_delivery_threshold > 0 and subtotal >= free_delivery_threshold
    charge = Decimal("0.00") if qualifies else delivery_charge.quantize(Decimal("0.01"))
    total = subtotal + charge - discount
    return OrderTotals(
        subtotal=subtotal,
        delivery_charge=charge,
        discount=discount,
        total=total.quantize(Decimal("0.01")),
        free_delivery_applied=qualifies,
    )


@dataclass(frozen=True)
class CouponEvaluation:
    """The result of validating a coupon for one order.

    ``discount_base`` is the portion of the order subtotal the coupon may be
    applied to, after the applicable-products / applicable-categories filter.
    """

    coupon: Coupon
    discount_base: Decimal


@dataclass(frozen=True)
class CouponDiscountResult:
    coupon: Coupon | None
    discount_amount: Decimal
    discount_base: Decimal
    applied: bool


class PricingService:
    def __init__(
        self,
        session: AsyncSession,
        coupon_repository: CouponRepository | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.session = session
        self.coupons = coupon_repository or CouponRepository(session)
        self.settings = settings or get_settings()

    # ------------------------------------------------------- discount engine
    def discount_base(
        self,
        coupon: Coupon,
        lines: list[tuple[uuid.UUID, uuid.UUID | None, Decimal]],
    ) -> Decimal:
        """Subtotal of the lines this coupon may discount.

        A line counts when:

        * the coupon has no applicable-products and no applicable-categories
          (applies to everything), or
        * the coupon lists applicable products and the line's product is one of
          them (product-level rule takes precedence), or
        * the coupon lists applicable categories and the line's product belongs
          to one of them.

        ``lines`` is ``(product_id, category_id, line_total)`` per cart line.
        """
        applicable_product_ids = {p.product_id for p in coupon.applicable_products}
        applicable_category_ids = {c.category_id for c in coupon.applicable_categories}

        if not applicable_product_ids and not applicable_category_ids:
            return sum((line_total for _p, _c, line_total in lines), Decimal("0.00"))

        base = Decimal("0.00")
        for product_id, category_id, line_total in lines:
            applicable = False
            if applicable_product_ids:
                applicable = product_id in applicable_product_ids
            elif applicable_category_ids:
                applicable = category_id in applicable_category_ids
            if applicable:
                base += line_total
        return base
    def compute_discount(self, coupon: Coupon, discount_base: Decimal) -> Decimal:
        """Turn a discount base into the discount amount for one coupon.

        Combining with sale prices: the base is what the customer is charged
        per line (already possibly a sale price vs ``mrp``), so coupons stack
        with product sale prices. The discount is capped at ``max_discount``
        (zero means no cap) and never exceeds the base, so totals stay
        non-negative.
        """
        discount_base = discount_base.quantize(Decimal("0.01"))
        if coupon.discount_type is CouponDiscountType.PERCENTAGE:
            discount = (discount_base * coupon.discount_value / Decimal(100)).quantize(
                Decimal("0.01")
            )
        else:
            discount = coupon.discount_value.quantize(Decimal("0.01"))

        if coupon.max_discount and coupon.max_discount > 0:
            discount = min(discount, coupon.max_discount)
        discount = min(discount, discount_base)
        return max(discount, Decimal("0.00"))

    # ------------------------------------------------------- coupon validation
    async def assert_eligible(
        self,
        user,
        code: str,
        subtotal: Decimal,
        lines: list[tuple[uuid, uuid | None, Decimal]],
        *,
        now: datetime | None = None,
    ) -> CouponEvaluation:
        """Validate every redemption rule and return the coupon plus base.

        Runs under a row lock on the coupon (see
        :meth:`CouponRepository.get_locked_by_code`) so concurrent redemptions
        of a limited coupon serialise and cannot both pass the usage limit.

        Raises:
            NotFoundError: the code does not exist.
            ConflictError: inactive, not-yet-valid, expired, limit reached,
                per-customer limit, first-order-only, not applicable, or
                below minimum order value.
            ValidationError: below the minimum order value.
        """
        now = now or datetime.now(timezone.utc)
        coupon = await self.coupons.get_locked_by_code(code)
        if coupon is None:
            raise NotFoundError(
                "Coupon code is invalid", error_code="coupon_not_found"
            )
        if not coupon.is_active:
            raise ConflictError(
                "This coupon is no longer active", error_code="coupon_inactive"
            )
        if now < coupon.start_date:
            raise ConflictError(
                "This coupon is not yet valid", error_code="coupon_not_yet_valid"
            )
        if now >= coupon.expiry_date:
            raise ConflictError(
                "This coupon has expired", error_code="coupon_expired"
            )
        if subtotal < coupon.min_order_value:
            raise ValidationError(
                f"Order subtotal must be at least {coupon.min_order_value} "
                f"for this coupon",
                error_code="coupon_min_order_value",
                details={
                    "min_order_value": str(coupon.min_order_value),
                    "subtotal": str(subtotal),
                },
            )

        total_used = await self.coupons.count_usages(coupon.id)
        if (
            coupon.usage_limit_total is not None
            and total_used >= coupon.usage_limit_total
        ):
            raise ConflictError(
                "This coupon has reached its usage limit",
                error_code="coupon_limit_reached",
                details={"limit": coupon.usage_limit_total, "used": total_used},
            )

        per_customer_used = await self.coupons.count_usages_by_user(
            coupon.id, user.id
        )
        if per_customer_used >= coupon.usage_limit_per_customer:
            raise ConflictError(
                "You have already used this coupon",
                error_code="coupon_per_customer_limit_reached",
                details={
                    "limit": coupon.usage_limit_per_customer,
                    "used": per_customer_used,
                },
            )

        if coupon.first_order_only and await self.coupons.has_any_order(user.id):
            raise ConflictError(
                "This coupon is for first orders only",
                error_code="coupon_first_order_only",
            )

        base = self.discount_base(coupon, lines)
        if base <= 0:
            raise ConflictError(
                "This coupon does not apply to anything in your order",
                error_code="coupon_not_applicable",
            )

        logger.info(
            "coupon.eligible",
            code=coupon.code,
            user_id=str(user.id),
            discount_type=coupon.discount_type.value,
            discount_value=str(coupon.discount_value),
            discount_base=str(base),
        )
        return CouponEvaluation(coupon=coupon, discount_base=base)

    # ------------------------------------------------------- order totals
    async def order_totals(
        self,
        *,
        subtotal: Decimal,
        lines: list[tuple[uuid.UUID, uuid.UUID | None, Decimal]] | None = None,
        coupon_code: str | None = None,
        user=None,
        now: datetime | None = None,
    ) -> CouponDiscountResult:
        """Compute the eligible discount for an order, validating any coupon.

        Returns the discount amount and whether a coupon was applied. The
        caller combines this with :func:`compute_totals` to get the final
        payable amount.
        """
        now = now or datetime.now(timezone.utc)
        if not coupon_code:
            return CouponDiscountResult(
                coupon=None,
                discount_amount=Decimal("0.00"),
                discount_base=Decimal("0.00"),
                applied=False,
            )

        evaluation = await self.assert_eligible(
            user, coupon_code, subtotal, lines or [], now=now
        )
        discount = self.compute_discount(evaluation.coupon, evaluation.discount_base)
        return CouponDiscountResult(
            coupon=evaluation.coupon,
            discount_amount=discount,
            discount_base=evaluation.discount_base,
            applied=True,
        )


__all__ = [
    "CouponDiscountResult",
    "CouponEvaluation",
    "OrderTotals",
    "PricingService",
    "compute_totals",
]
