"""Coupon persistence.

Coupons are never hard-deleted: an order snapshots its code, so a coupon row
must outlive every order that redeemed it. Deactivation flips ``is_active`` and
rejects new redemptions while preserving usage history.

Redemption is serialised with ``SELECT ... FOR UPDATE`` on the coupon row, so
two concurrent checkouts using the same limited coupon cannot both pass the
usage-limit check.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models.coupon import (
    Coupon,
    CouponApplicableCategory,
    CouponApplicableProduct,
    CouponUsage,
)
from ..models.order import Order


@dataclass(frozen=True, slots=True)
class CouponFilter:
    """Everything that narrows a coupon listing."""

    q: str | None = None
    is_active: bool | None = None
    include_expired: bool = False
    now: datetime | None = None


class CouponRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------------ create
    async def create(self, **values: object) -> Coupon:
        coupon = Coupon(**values)
        self.session.add(coupon)
        await self.session.flush()
        return coupon

    # -------------------------------------------------------------------- read
    async def get_by_id(self, coupon_id: uuid.UUID | str) -> Coupon | None:
        result = await self.session.execute(
            select(Coupon)
            .options(
                selectinload(Coupon.applicable_products),
                selectinload(Coupon.applicable_categories),
            )
            .where(Coupon.id == self._as_uuid(coupon_id))
        )
        return result.scalar_one_or_none()

    async def get_by_code(self, code: str) -> Coupon | None:
        """Resolve a code, case-insensitively, without a row lock."""
        normalised = code.strip().upper()
        result = await self.session.execute(
            select(Coupon)
            .options(
                selectinload(Coupon.applicable_products),
                selectinload(Coupon.applicable_categories),
            )
            .where(Coupon.code == normalised)
        )
        return result.scalar_one_or_none()

    async def get_locked_by_code(
        self, code: str
    ) -> Coupon | None:
        """Resolve a code and hold the row lock until the transaction ends.

        Used during redemption so the usage-limit check and the usage record
        cannot be interleaved with another checkout redeeming the same coupon.
        """
        normalised = code.strip().upper()
        result = await self.session.execute(
            select(Coupon)
            .options(
                selectinload(Coupon.applicable_products),
                selectinload(Coupon.applicable_categories),
            )
            .where(Coupon.code == normalised)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def list(
        self,
        *,
        filters: CouponFilter | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Coupon], int]:
        """Return one page of coupons plus the total number of matches."""
        filters = filters or CouponFilter()
        conditions = self._conditions(filters)

        total_result = await self.session.execute(
            select(func.count()).select_from(Coupon).where(*conditions)
        )
        total = int(total_result.scalar_one())

        result = await self.session.execute(
            select(Coupon)
            .options(
                selectinload(Coupon.applicable_products),
                selectinload(Coupon.applicable_categories),
            )
            .where(*conditions)
            .order_by(Coupon.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().unique().all()), total

    async def count_usages(self, coupon_id: uuid.UUID) -> int:
        """How many times this coupon has been redeemed."""
        result = await self.session.execute(
            select(func.count()).select_from(CouponUsage).where(
                CouponUsage.coupon_id == coupon_id
            )
        )
        return int(result.scalar_one())

    async def count_usages_by_user(
        self, coupon_id: uuid.UUID, user_id: uuid.UUID
    ) -> int:
        """How many times this customer has redeemed this coupon."""
        result = await self.session.execute(
            select(func.count()).select_from(CouponUsage).where(
                CouponUsage.coupon_id == coupon_id,
                CouponUsage.user_id == user_id,
            )
        )
        return int(result.scalar_one())

    async def list_usages(
        self,
        coupon_id: uuid.UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[CouponUsage], int]:
        """Paginated redemption history for one coupon."""
        conditions = [CouponUsage.coupon_id == coupon_id]
        total_result = await self.session.execute(
            select(func.count()).select_from(CouponUsage).where(*conditions)
        )
        total = int(total_result.scalar_one())
        result = await self.session.execute(
            select(CouponUsage)
            .where(*conditions)
            .order_by(CouponUsage.used_at.desc(), CouponUsage.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all()), total

    async def list_usages_by_user(
        self,
        user_id: uuid.UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[CouponUsage], int]:
        """Paginated redemption history for one customer."""
        conditions = [CouponUsage.user_id == user_id]
        total_result = await self.session.execute(
            select(func.count()).select_from(CouponUsage).where(*conditions)
        )
        total = int(total_result.scalar_one())
        result = await self.session.execute(
            select(CouponUsage)
            .options(selectinload(CouponUsage.coupon))
            .where(*conditions)
            .order_by(CouponUsage.used_at.desc(), CouponUsage.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all()), total

    async def has_any_order(self, user_id: uuid.UUID) -> bool:
        """Whether a customer has ever placed an order (for first-order-only)."""
        result = await self.session.execute(
            select(func.count()).select_from(Order).where(Order.user_id == user_id)
        )
        return int(result.scalar_one()) > 0

    async def record_usage(
        self,
        *,
        coupon_id: uuid.UUID,
        user_id: uuid.UUID,
        order_id: uuid.UUID,
        discount_amount: Decimal,
    ) -> CouponUsage:
        usage = CouponUsage(
            coupon_id=coupon_id,
            user_id=user_id,
            order_id=order_id,
            discount_amount=discount_amount,
        )
        self.session.add(usage)
        await self.session.flush()
        return usage

    async def applicable_product_ids(self, coupon_id: uuid.UUID) -> list[uuid.UUID]:
        result = await self.session.execute(
            select(CouponApplicableProduct.product_id).where(
                CouponApplicableProduct.coupon_id == coupon_id
            )
        )
        return [row[0] for row in result.all()]

    async def applicable_category_ids(self, coupon_id: uuid.UUID) -> list[uuid.UUID]:
        result = await self.session.execute(
            select(CouponApplicableCategory.category_id).where(
                CouponApplicableCategory.coupon_id == coupon_id
            )
        )
        return [row[0] for row in result.all()]

    async def update_coupon(self, coupon: Coupon, **values: object) -> Coupon:
        for key, value in values.items():
            setattr(coupon, key, value)
        await self.session.flush()
        return coupon

    async def set_applicable_products(
        self, coupon_id: uuid.UUID, product_ids: list[uuid.UUID]
    ) -> None:
        """Replace the applicable-products set for a coupon."""
        await self.session.execute(
            delete(CouponApplicableProduct).where(
                CouponApplicableProduct.coupon_id == coupon_id
            )
        )
        self.session.add_all(
            [
                CouponApplicableProduct(coupon_id=coupon_id, product_id=product_id)
                for product_id in product_ids
            ]
        )
        await self.session.flush()

    async def set_applicable_categories(
        self, coupon_id: uuid.UUID, category_ids: list[uuid.UUID]
    ) -> None:
        """Replace the applicable-categories set for a coupon."""
        await self.session.execute(
            delete(CouponApplicableCategory).where(
                CouponApplicableCategory.coupon_id == coupon_id
            )
        )
        self.session.add_all(
            [
                CouponApplicableCategory(coupon_id=coupon_id, category_id=category_id)
                for category_id in category_ids
            ]
        )
        await self.session.flush()

    # --------------------------------------------------------------- internal
    def _conditions(self, filters: CouponFilter) -> list:
        conditions: list = []
        if filters.q:
            pattern = f"%{filters.q.strip().upper()}%"
            conditions.append(Coupon.code.ilike(filters.q.strip()))
        if filters.is_active is not None:
            conditions.append(Coupon.is_active.is_(filters.is_active))
        if not filters.include_expired:
            now = filters.now or datetime.now()
            # A coupon is current once started and not yet past expiry.
            conditions.append(Coupon.start_date <= now)
            conditions.append(Coupon.expiry_date > now)
        return conditions

    @staticmethod
    def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
