"""Product review business logic.

The rules live here rather than in the router:

* A review may only be posted by a customer with a **delivered** order that
  contains the product.
* One customer may review a product once.
* Reviews are moderated. A new or edited review is unapproved until an
  administrator approves it, and only approved reviews affect the public
  product rating.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from ..core.exceptions import ConflictError, ForbiddenError, NotFoundError
from ..core.logging import get_logger
from ..models.product import Product
from ..models.product_review import ProductReview
from ..models.user import User
from ..repositories.product_repository import ProductRepository
from ..repositories.review_repository import ReviewFilter, ReviewRepository

logger = get_logger(__name__)


class ReviewService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.reviews = ReviewRepository(session)
        self.products = ProductRepository(session)

    # -------------------------------------------------------------------- read
    async def get(self, review_id: uuid.UUID) -> ProductReview:
        review = await self.reviews.get_by_id(review_id)
        if review is None:
            raise NotFoundError(
                "Review not found", error_code="review_not_found"
            )
        return review

    async def list_for_product(
        self,
        reference: str | uuid.UUID,
        *,
        viewer: User | None = None,
        rating: int | None = None,
        page: int = 1,
        limit: int = 10,
    ) -> tuple[
        Product,
        list[ProductReview],
        int,
        dict[int, int],
        ProductReview | None,
        bool,
    ]:
        """Public review listing plus everything the product page needs.

        ``can_review`` is only true for an authenticated customer who has a
        delivered order for the product and has not already reviewed it.
        """
        product = await self._get_active_product(reference)
        reviews, total = await self.reviews.list(
            filters=ReviewFilter(
                product_id=product.id, is_approved=True, rating=rating
            ),
            limit=limit,
            offset=(page - 1) * limit,
        )
        counts = await self.reviews.rating_counts(product.id)

        my_review: ProductReview | None = None
        can_review = False
        if viewer is not None:
            my_review = await self.reviews.get_by_product_user(
                product.id, viewer.id
            )
            if my_review is None:
                can_review = (
                    await self.reviews.delivered_order_id(
                        viewer.id, product.id
                    )
                    is not None
                )
        return product, reviews, total, counts, my_review, can_review

    async def list_for_user(
        self, user_id: uuid.UUID, *, page: int = 1, limit: int = 20
    ) -> tuple[list[ProductReview], int]:
        return await self.reviews.list(
            filters=ReviewFilter(user_id=user_id),
            limit=limit,
            offset=(page - 1) * limit,
            with_product=True,
        )

    async def list_admin(
        self,
        *,
        filters: ReviewFilter | None = None,
        page: int = 1,
        limit: int = 20,
    ) -> tuple[list[ProductReview], int]:
        return await self.reviews.list(
            filters=filters,
            limit=limit,
            offset=(page - 1) * limit,
            with_product=True,
        )

    # ------------------------------------------------------------------ write
    async def create(
        self,
        user: User,
        reference: str | uuid.UUID,
        *,
        rating: int,
        title: str | None,
        content: str,
    ) -> ProductReview:
        product = await self._get_active_product(reference)

        existing = await self.reviews.get_by_product_user(
            product.id, user.id
        )
        if existing is not None:
            raise ConflictError(
                "You have already reviewed this product",
                error_code="review_already_exists",
            )

        order_id = await self.reviews.delivered_order_id(
            user.id, product.id
        )
        if order_id is None:
            raise ForbiddenError(
                "Only customers who have received this product can review it",
                error_code="purchase_required",
            )

        review = await self.reviews.create(
            product_id=product.id,
            user_id=user.id,
            order_id=order_id,
            rating=rating,
            title=title,
            content=content,
            is_verified_purchase=True,
            is_approved=False,
        )
        logger.info(
            "review.created",
            review_id=str(review.id),
            product_id=str(product.id),
            user_id=str(user.id),
            rating=rating,
        )
        return await self.get(review.id)

    async def update(
        self,
        review_id: uuid.UUID,
        user: User,
        *,
        changes: dict[str, object],
    ) -> ProductReview:
        review = await self.get(review_id)
        if review.user_id != user.id:
            raise ForbiddenError(
                "You can only edit your own review",
                error_code="review_not_owned",
            )

        was_approved = review.is_approved
        # An edited review goes back into the moderation queue: the text the
        # administrator approved is not the text that would now be published.
        changes["is_approved"] = False
        changes["moderated_by_id"] = None
        changes["moderated_at"] = None
        review = await self.reviews.update(review, **changes)
        if was_approved:
            await self.reviews.recompute_product_rating(review.product_id)
        logger.info(
            "review.updated",
            review_id=str(review.id),
            product_id=str(review.product_id),
            fields=sorted(changes),
        )
        return review

    async def delete(
        self, review_id: uuid.UUID, user: User, *, is_admin: bool = False
    ) -> None:
        review = await self.get(review_id)
        if not is_admin and review.user_id != user.id:
            raise ForbiddenError(
                "You can only delete your own review",
                error_code="review_not_owned",
            )

        product_id = review.product_id
        was_approved = review.is_approved
        await self.reviews.delete(review)
        if was_approved:
            await self.reviews.recompute_product_rating(product_id)
        logger.info(
            "review.deleted",
            review_id=str(review_id),
            product_id=str(product_id),
            by_admin=is_admin,
        )

    # -------------------------------------------------------------- moderation
    async def approve(
        self, review_id: uuid.UUID, moderator: User
    ) -> ProductReview:
        review = await self.get(review_id)
        if not review.is_approved:
            review.is_approved = True
            review.moderated_by_id = moderator.id
            review.moderated_at = datetime.now(timezone.utc)
            await self.session.flush()
            await self.reviews.recompute_product_rating(review.product_id)
            logger.info(
                "review.approved",
                review_id=str(review.id),
                product_id=str(review.product_id),
                moderator_id=str(moderator.id),
            )
        return review

    async def unapprove(
        self, review_id: uuid.UUID, moderator: User
    ) -> ProductReview:
        review = await self.get(review_id)
        if review.is_approved:
            review.is_approved = False
            review.moderated_by_id = moderator.id
            review.moderated_at = datetime.now(timezone.utc)
            await self.session.flush()
            await self.reviews.recompute_product_rating(review.product_id)
            logger.info(
                "review.unapproved",
                review_id=str(review.id),
                product_id=str(review.product_id),
                moderator_id=str(moderator.id),
            )
        return review

    # --------------------------------------------------------------- internal
    async def _get_active_product(
        self, reference: str | uuid.UUID
    ) -> Product:
        product = await self.products.get_by_id_or_slug(reference)
        if product is None or not product.is_active:
            raise NotFoundError(
                "Product not found", error_code="product_not_found"
            )
        return product


__all__ = ["ReviewService"]
