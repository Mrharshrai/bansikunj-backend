"""Product review persistence.

Besides ordinary CRUD, this repository owns the two queries the review rules
depend on: proving a delivered purchase (verified-buyer enforcement) and
recomputing a product's denormalised ``rating`` / ``review_count`` from its
approved reviews.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models.order import Order, OrderItem, OrderStatus
from ..models.product import Product
from ..models.product_review import ProductReview
from ..models.user import User
from .product_repository import like_pattern

_LIKE_ESCAPE = "\\"


@dataclass(frozen=True, slots=True)
class ReviewFilter:
    """Everything that narrows a review listing."""

    q: str | None = None
    product_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    is_approved: bool | None = None
    rating: int | None = None


class ReviewRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------------ create
    async def create(self, **values: object) -> ProductReview:
        review = ProductReview(**values)
        self.session.add(review)
        await self.session.flush()
        return review

    # -------------------------------------------------------------------- read
    async def get_by_id(
        self, review_id: uuid.UUID | str, *, with_product: bool = True
    ) -> ProductReview | None:
        statement = select(ProductReview).where(
            ProductReview.id == self._as_uuid(review_id)
        )
        if with_product:
            statement = statement.options(selectinload(ProductReview.product))
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_product_user(
        self,
        product_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        with_product: bool = False,
    ) -> ProductReview | None:
        statement = select(ProductReview).where(
            ProductReview.product_id == product_id,
            ProductReview.user_id == user_id,
        )
        if with_product:
            statement = statement.options(selectinload(ProductReview.product))
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def list(
        self,
        *,
        filters: ReviewFilter | None = None,
        limit: int = 20,
        offset: int = 0,
        with_product: bool = False,
    ) -> tuple[list[ProductReview], int]:
        """Return one page of reviews plus the total number of matches."""
        filters = filters or ReviewFilter()
        conditions, join_user = self._conditions(filters)

        count_statement = select(func.count(ProductReview.id)).where(*conditions)
        statement = select(ProductReview).where(*conditions)
        if join_user:
            count_statement = count_statement.join(
                User, ProductReview.user_id == User.id
            )
            statement = statement.join(User, ProductReview.user_id == User.id)
        if with_product:
            statement = statement.options(selectinload(ProductReview.product))

        total = int((await self.session.execute(count_statement)).scalar_one())

        result = await self.session.execute(
            statement.order_by(
                ProductReview.created_at.desc(), ProductReview.id.desc()
            )
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().unique().all()), total

    async def rating_counts(self, product_id: uuid.UUID) -> dict[int, int]:
        """Approved-review counts grouped by star value."""
        result = await self.session.execute(
            select(ProductReview.rating, func.count(ProductReview.id))
            .where(
                ProductReview.product_id == product_id,
                ProductReview.is_approved.is_(True),
            )
            .group_by(ProductReview.rating)
        )
        return {int(rating): int(count) for rating, count in result.all()}

    async def delivered_order_id(
        self, user_id: uuid.UUID, product_id: uuid.UUID
    ) -> uuid.UUID | None:
        """The newest delivered order that included this product, if any.

        Only ``DELIVERED`` orders count: the customer has the item in hand and
        can speak to what it was like. Pending, cancelled, and in-transit orders
        do not confer verified-buyer status.
        """
        result = await self.session.execute(
            select(Order.id)
            .join(OrderItem, OrderItem.order_id == Order.id)
            .where(
                Order.user_id == user_id,
                Order.status == OrderStatus.DELIVERED,
                OrderItem.product_id == product_id,
            )
            .order_by(Order.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    # ------------------------------------------------------------------ write
    async def update(
        self, review: ProductReview, **values: object
    ) -> ProductReview:
        for key, value in values.items():
            setattr(review, key, value)
        await self.session.flush()
        return review

    async def delete(self, review: ProductReview) -> None:
        await self.session.delete(review)
        await self.session.flush()

    async def recompute_product_rating(self, product_id: uuid.UUID) -> None:
        """Rebuild ``products.rating`` and ``products.review_count``.

        Approved reviews are the only input: hiding or deleting a review must
        lower the public average immediately, and an empty product must go back
        to a null rating rather than a stale one.
        """
        result = await self.session.execute(
            select(
                func.count(ProductReview.id),
                func.avg(ProductReview.rating),
            ).where(
                ProductReview.product_id == product_id,
                ProductReview.is_approved.is_(True),
            )
        )
        count, average = result.one()
        rating = (
            Decimal(str(average)).quantize(
                Decimal("0.1"), rounding=ROUND_HALF_UP
            )
            if average is not None
            else None
        )

        await self.session.execute(
            update(Product)
            .where(Product.id == product_id)
            .values(rating=rating, review_count=int(count))
            .execution_options(synchronize_session=False)
        )
        await self.session.flush()

    # --------------------------------------------------------------- internal
    def _conditions(self, filters: ReviewFilter) -> tuple[list, bool]:
        conditions: list = []
        join_user = False
        if filters.product_id is not None:
            conditions.append(ProductReview.product_id == filters.product_id)
        if filters.user_id is not None:
            conditions.append(ProductReview.user_id == filters.user_id)
        if filters.is_approved is not None:
            conditions.append(
                ProductReview.is_approved.is_(filters.is_approved)
            )
        if filters.rating is not None:
            conditions.append(ProductReview.rating == filters.rating)
        if filters.q:
            pattern = like_pattern(filters.q.strip())
            join_user = True
            conditions.append(
                or_(
                    ProductReview.title.ilike(pattern, escape=_LIKE_ESCAPE),
                    ProductReview.content.ilike(pattern, escape=_LIKE_ESCAPE),
                    User.full_name.ilike(pattern, escape=_LIKE_ESCAPE),
                    User.email.ilike(pattern, escape=_LIKE_ESCAPE),
                )
            )
        return conditions, join_user

    @staticmethod
    def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


__all__ = ["ReviewFilter", "ReviewRepository"]
