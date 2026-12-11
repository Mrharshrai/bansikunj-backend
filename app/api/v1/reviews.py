"""Product review endpoints.

Route order matters: the literal ``/reviews/admin`` paths are registered
*before* ``/reviews/{review_id}`` so they are not swallowed by the parameterised
route. Product-scoped routes live under ``/products/{reference}/reviews`` and do
not collide with the product router's own ``/products/{reference}/...`` routes.
"""
from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status

from ...core.dependencies import (
    AdminContext,
    CurrentUser,
    DbSessionDep,
    OptionalUser,
    admin_context,
)
from ...core.envelope import SuccessEnvelope
from ...core.exceptions import ValidationError
from ...core.permissions import Permission
from ...repositories.review_repository import ReviewFilter
from ...schemas.review import (
    AdminReviewOut,
    AdminReviewPage,
    RatingSummary,
    ReviewCreate,
    ReviewOut,
    ReviewPage,
    ReviewUpdate,
    UserReviewPage,
)
from ...services.review_service import ReviewService

router = APIRouter(tags=["reviews"])

ReviewReadDep = Annotated[
    AdminContext, Depends(admin_context(Permission.PRODUCTS_VIEW))
]
ReviewWriteDep = Annotated[
    AdminContext, Depends(admin_context(Permission.PRODUCTS_MANAGE))
]


def get_review_service(session: DbSessionDep) -> ReviewService:
    return ReviewService(session)


ReviewServiceDep = Annotated[ReviewService, Depends(get_review_service)]


# ------------------------------------------------------------- product-facing
@router.get(
    "/products/{reference}/reviews",
    response_model=SuccessEnvelope[ReviewPage],
    summary="List a product's reviews",
)
async def list_product_reviews(
    reference: Annotated[
        str, Path(description="Product UUID or slug, e.g. 'belgian-dark-chunk'.")
    ],
    service: ReviewServiceDep,
    viewer: OptionalUser = None,
    rating: Annotated[
        int | None, Query(ge=1, le=5, description="Only this star rating.")
    ] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> SuccessEnvelope[ReviewPage]:
    """Approved reviews for one product, newest first, plus the rating summary.

    An authenticated caller also receives their own review (approved or not)
    and a ``can_review`` flag, so the page can show the right action.
    """
    _, reviews, total, counts, my_review, can_review = (
        await service.list_for_product(
            reference,
            viewer=viewer,
            rating=rating,
            page=page,
            limit=limit,
        )
    )
    return SuccessEnvelope(
        message="Reviews retrieved successfully",
        data=ReviewPage.build(
            [ReviewOut.from_entity(review) for review in reviews],
            total=total,
            page=page,
            limit=limit,
            summary=RatingSummary.build(counts),
            my_review=(
                ReviewOut.from_entity(my_review) if my_review else None
            ),
            can_review=can_review,
        ),
    )


@router.post(
    "/products/{reference}/reviews",
    status_code=status.HTTP_201_CREATED,
    response_model=SuccessEnvelope[ReviewOut],
    summary="Review a product",
)
async def create_product_review(
    reference: Annotated[
        str, Path(description="Product UUID or slug, e.g. 'belgian-dark-chunk'.")
    ],
    payload: ReviewCreate,
    user: CurrentUser,
    service: ReviewServiceDep,
) -> SuccessEnvelope[ReviewOut]:
    """Submit a review. Only a customer with a delivered order can review.

    The review enters the moderation queue; it becomes public and counts toward
    the product rating once an administrator approves it.
    """
    review = await service.create(
        user,
        reference,
        rating=payload.rating,
        title=payload.title,
        content=payload.content,
    )
    return SuccessEnvelope(
        message="Review submitted for moderation",
        data=ReviewOut.from_entity(review),
    )


# ---------------------------------------------------------------- own reviews
@router.get(
    "/users/me/reviews",
    response_model=SuccessEnvelope[UserReviewPage],
    summary="List the current user's reviews",
)
async def list_my_reviews(
    user: CurrentUser,
    service: ReviewServiceDep,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> SuccessEnvelope[UserReviewPage]:
    reviews, total = await service.list_for_user(
        user.id, page=page, limit=limit
    )
    return SuccessEnvelope(
        message="Reviews retrieved successfully",
        data=UserReviewPage.build(
            [ReviewOut.from_entity(review) for review in reviews],
            total=total,
            page=page,
            limit=limit,
        ),
    )


# --------------------------------------------------------------------- admin
@router.get(
    "/reviews/admin",
    response_model=SuccessEnvelope[AdminReviewPage],
    summary="List reviews (admin)",
)
async def admin_list_reviews(
    service: ReviewServiceDep,
    _: ReviewReadDep,
    q: Annotated[
        str | None, Query(description="Match title, content, reviewer name or email.")
    ] = None,
    product_id: Annotated[
        uuid.UUID | None, Query(description="Only reviews for this product.")
    ] = None,
    is_approved: Annotated[
        bool | None, Query(description="Only approved or only pending reviews.")
    ] = None,
    rating: Annotated[
        int | None, Query(ge=1, le=5, description="Only this star rating.")
    ] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[AdminReviewPage]:
    reviews, total = await service.list_admin(
        filters=ReviewFilter(
            q=q,
            product_id=product_id,
            is_approved=is_approved,
            rating=rating,
        ),
        page=page,
        limit=limit,
    )
    return SuccessEnvelope(
        message="Reviews retrieved successfully",
        data=AdminReviewPage.build(
            [AdminReviewOut.from_entity(review) for review in reviews],
            total=total,
            page=page,
            limit=limit,
        ),
    )


@router.get(
    "/reviews/admin/{review_id}",
    response_model=SuccessEnvelope[AdminReviewOut],
    summary="Get one review (admin)",
)
async def admin_get_review(
    review_id: Annotated[uuid.UUID, Path(description="Review id")],
    service: ReviewServiceDep,
    _: ReviewReadDep,
) -> SuccessEnvelope[AdminReviewOut]:
    review = await service.get(review_id)
    return SuccessEnvelope(
        message="Review retrieved",
        data=AdminReviewOut.from_entity(review),
    )


@router.patch(
    "/reviews/admin/{review_id}/approve",
    response_model=SuccessEnvelope[AdminReviewOut],
    summary="Approve a review (admin)",
)
async def approve_review(
    review_id: Annotated[uuid.UUID, Path(description="Review id")],
    service: ReviewServiceDep,
    actor: ReviewWriteDep,
) -> SuccessEnvelope[AdminReviewOut]:
    review = await service.approve(review_id, actor.user)
    await actor.record(
        "review.approved",
        "product_review",
        str(review.id),
        {"product_id": str(review.product_id)},
    )
    return SuccessEnvelope(
        message="Review approved successfully",
        data=AdminReviewOut.from_entity(review),
    )


@router.patch(
    "/reviews/admin/{review_id}/unapprove",
    response_model=SuccessEnvelope[AdminReviewOut],
    summary="Hide a review (admin)",
)
async def unapprove_review(
    review_id: Annotated[uuid.UUID, Path(description="Review id")],
    service: ReviewServiceDep,
    actor: ReviewWriteDep,
) -> SuccessEnvelope[AdminReviewOut]:
    review = await service.unapprove(review_id, actor.user)
    await actor.record(
        "review.unapproved",
        "product_review",
        str(review.id),
        {"product_id": str(review.product_id)},
    )
    return SuccessEnvelope(
        message="Review hidden successfully",
        data=AdminReviewOut.from_entity(review),
    )


@router.delete(
    "/reviews/admin/{review_id}",
    response_model=SuccessEnvelope[None],
    summary="Delete a review (admin)",
)
async def admin_delete_review(
    review_id: Annotated[uuid.UUID, Path(description="Review id")],
    service: ReviewServiceDep,
    actor: ReviewWriteDep,
) -> SuccessEnvelope[None]:
    existing = await service.get(review_id)
    product_id = existing.product_id
    await service.delete(review_id, actor.user, is_admin=True)
    await actor.record(
        "review.deleted",
        "product_review",
        str(review_id),
        {"product_id": str(product_id)},
    )
    return SuccessEnvelope(
        message="Review deleted successfully", data=None
    )


# -------------------------------------------------------------- author edits
@router.patch(
    "/reviews/{review_id}",
    response_model=SuccessEnvelope[ReviewOut],
    summary="Edit your review",
)
async def update_my_review(
    review_id: Annotated[uuid.UUID, Path(description="Review id")],
    payload: ReviewUpdate,
    user: CurrentUser,
    service: ReviewServiceDep,
) -> SuccessEnvelope[ReviewOut]:
    """Edit your own review. An approved review returns to moderation."""
    supplied = payload.model_fields_set
    changes: dict[str, object] = {}
    if "rating" in supplied:
        if payload.rating is None:
            raise ValidationError(
                "rating cannot be null", error_code="validation_error"
            )
        changes["rating"] = payload.rating
    if "title" in supplied:
        changes["title"] = payload.title
    if "content" in supplied:
        if payload.content is None:
            raise ValidationError(
                "content cannot be null", error_code="validation_error"
            )
        changes["content"] = payload.content
    if not changes:
        raise ValidationError(
            "No review fields were supplied", error_code="validation_error"
        )

    review = await service.update(review_id, user, changes=changes)
    return SuccessEnvelope(
        message="Review updated and submitted for moderation",
        data=ReviewOut.from_entity(review),
    )


@router.delete(
    "/reviews/{review_id}",
    response_model=SuccessEnvelope[None],
    summary="Delete your review",
)
async def delete_my_review(
    review_id: Annotated[uuid.UUID, Path(description="Review id")],
    user: CurrentUser,
    service: ReviewServiceDep,
) -> SuccessEnvelope[None]:
    await service.delete(review_id, user)
    return SuccessEnvelope(
        message="Review deleted successfully", data=None
    )


__all__ = ["router"]
