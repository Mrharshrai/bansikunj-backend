"""Coupon and promotion endpoints.

Admin routes manage coupons; customer routes preview and redeem them. A coupon
is *redeemed* only inside the order-placement transaction (see
``OrderService.place``), where the coupon row is locked so concurrent
redemptions of a limited coupon cannot both pass the usage limit.

The validate endpoint is a preview only: it runs every eligibility rule but
writes no usage row, so a customer can see the discount before committing to
checkout.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy import text

from ...core.dependencies import AdminContext, CurrentUser, DbSessionDep, admin_context
from ...core.envelope import SuccessEnvelope
from ...core.exceptions import AppError, ConflictError, NotFoundError
from ...core.permissions import Permission
from ...models.product import Product
from ...repositories.cart_repository import CartRepository
from ...repositories.coupon_repository import CouponFilter, CouponRepository
from ...schemas.coupon import (
    CouponCode,
    CouponCreate,
    CouponOut,
    CouponPage,
    CouponUpdate,
    CouponUsageOut,
    CouponUsagePage,
    CouponValidateOut,
)
from ...services.pricing_service import PricingService

router = APIRouter(prefix="/coupons", tags=["coupons"])
AdminReadDep = Annotated[AdminContext, Depends(admin_context(Permission.OFFERS_VIEW))]
AdminWriteDep = Annotated[AdminContext, Depends(admin_context(Permission.OFFERS_MANAGE))]


def get_coupon_repository(session: DbSessionDep) -> CouponRepository:
    return CouponRepository(session)


CouponRepositoryDep = Annotated[CouponRepository, Depends(get_coupon_repository)]


def get_pricing_service(session: DbSessionDep) -> PricingService:
    return PricingService(session)


PricingServiceDep = Annotated[PricingService, Depends(get_pricing_service)]


# ------------------------------------------------------------------- admin
@router.get(
    "", response_model=SuccessEnvelope[CouponPage], summary="List coupons (admin)"
)
async def list_coupons(
    repo: CouponRepositoryDep,
    _: AdminReadDep,
    q: Annotated[str | None, Query(description="Match code or description.")] = None,
    is_active: Annotated[
        bool | None, Query(description="Only active or only inactive coupons.")
    ] = None,
    include_expired: Annotated[
        bool,
        Query(description="Include coupons past their expiry date."),
    ] = False,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[CouponPage]:
    coupons, total = await repo.list(
        filters=CouponFilter(q=q, is_active=is_active, include_expired=include_expired),
        limit=limit,
        offset=(page - 1) * limit,
    )
    return SuccessEnvelope(
        message="Coupons retrieved successfully",
        data=CouponPage.build(
            [CouponOut.from_entity(c) for c in coupons],
            total=total,
            page=page,
            limit=limit,
        ),
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=SuccessEnvelope[CouponOut],
    summary="Create a coupon (admin)",
)
async def create_coupon(
    payload: CouponCreate,
    repo: CouponRepositoryDep,
    actor: AdminWriteDep,
) -> SuccessEnvelope[CouponOut]:
    existing = await repo.get_by_code(payload.code)
    if existing is not None:
        raise ConflictError(
            "A coupon with this code already exists",
            error_code="coupon_code_exists",
        )
    coupon = await repo.create(
        code=payload.code,
        description=payload.description,
        discount_type=payload.discount_type,
        discount_value=payload.discount_value,
        min_order_value=payload.min_order_value,
        max_discount=payload.max_discount,
        usage_limit_total=payload.usage_limit_total,
        usage_limit_per_customer=payload.usage_limit_per_customer,
        start_date=payload.start_date,
        expiry_date=payload.expiry_date,
        is_active=payload.is_active,
        first_order_only=payload.first_order_only,
    )
    await repo.set_applicable_products(coupon.id, payload.applicable_product_ids)
    await repo.set_applicable_categories(
        coupon.id, payload.applicable_category_ids
    )
    await actor.record(
        "coupon.created",
        "coupon",
        str(coupon.id),
        {"code": coupon.code, "discount_type": coupon.discount_type.value},
    )
    return SuccessEnvelope(
        message="Coupon created successfully",
        data=CouponOut.from_entity(coupon),
    )


@router.get(
    "/{coupon_id}",
    response_model=SuccessEnvelope[CouponOut],
    summary="Get one coupon (admin)",
)
async def get_coupon(
    coupon_id: Annotated[uuid.UUID, Path(description="Coupon id")],
    repo: CouponRepositoryDep,
    _: AdminReadDep,
) -> SuccessEnvelope[CouponOut]:
    coupon = await repo.get_by_id(coupon_id)
    if coupon is None:
        raise NotFoundError("Coupon not found", error_code="coupon_not_found")
    return SuccessEnvelope(
        message="Coupon retrieved successfully",
        data=CouponOut.from_entity(coupon),
    )


@router.patch(
    "/{coupon_id}",
    response_model=SuccessEnvelope[CouponOut],
    summary="Update a coupon (admin)",
)
async def update_coupon(
    coupon_id: Annotated[uuid.UUID, Path(description="Coupon id")],
    payload: CouponUpdate,
    repo: CouponRepositoryDep,
    actor: AdminWriteDep,
) -> SuccessEnvelope[CouponOut]:
    coupon = await repo.get_by_id(coupon_id)
    if coupon is None:
        raise NotFoundError("Coupon not found", error_code="coupon_not_found")

    changes: dict[str, object] = {}
    if payload.description is not None:
        changes["description"] = payload.description
    if payload.discount_type is not None:
        changes["discount_type"] = payload.discount_type
    if payload.discount_value is not None:
        changes["discount_value"] = payload.discount_value
    if payload.min_order_value is not None:
        changes["min_order_value"] = payload.min_order_value
    if payload.max_discount is not None:
        changes["max_discount"] = payload.max_discount
    if payload.usage_limit_total is not None:
        changes["usage_limit_total"] = payload.usage_limit_total
    if payload.usage_limit_per_customer is not None:
        changes["usage_limit_per_customer"] = payload.usage_limit_per_customer
    if payload.start_date is not None:
        changes["start_date"] = payload.start_date
    if payload.expiry_date is not None:
        changes["expiry_date"] = payload.expiry_date
    if payload.is_active is not None:
        changes["is_active"] = payload.is_active
    if payload.first_order_only is not None:
        changes["first_order_only"] = payload.first_order_only

    if changes:
        coupon = await repo.update_coupon(coupon, **changes)

    if payload.applicable_product_ids is not None:
        await repo.set_applicable_products(coupon.id, payload.applicable_product_ids)
    if payload.applicable_category_ids is not None:
        await repo.set_applicable_categories(
            coupon.id, payload.applicable_category_ids
        )

    await actor.record(
        "coupon.updated",
        "coupon",
        str(coupon.id),
        {"fields": sorted(changes.keys())},
    )
    return SuccessEnvelope(
        message="Coupon updated successfully",
        data=CouponOut.from_entity(await repo.get_by_id(coupon_id)),
    )


@router.patch(
    "/{coupon_id}/activate",
    response_model=SuccessEnvelope[CouponOut],
    summary="Activate a coupon (admin)",
)
async def activate_coupon(
    coupon_id: Annotated[uuid.UUID, Path(description="Coupon id")],
    repo: CouponRepositoryDep,
    actor: AdminWriteDep,
) -> SuccessEnvelope[CouponOut]:
    coupon = await repo.get_by_id(coupon_id)
    if coupon is None:
        raise NotFoundError("Coupon not found", error_code="coupon_not_found")
    coupon = await repo.update_coupon(coupon, is_active=True)
    await actor.record("coupon.activated", "coupon", str(coupon.id), {})
    return SuccessEnvelope(
        message="Coupon activated successfully",
        data=CouponOut.from_entity(coupon),
    )


@router.patch(
    "/{coupon_id}/deactivate",
    response_model=SuccessEnvelope[CouponOut],
    summary="Deactivate a coupon (admin)",
)
async def deactivate_coupon(
    coupon_id: Annotated[uuid.UUID, Path(description="Coupon id")],
    repo: CouponRepositoryDep,
    actor: AdminWriteDep,
) -> SuccessEnvelope[CouponOut]:
    coupon = await repo.get_by_id(coupon_id)
    if coupon is None:
        raise NotFoundError("Coupon not found", error_code="coupon_not_found")
    coupon = await repo.update_coupon(coupon, is_active=False)
    await actor.record("coupon.deactivated", "coupon", str(coupon.id), {})
    return SuccessEnvelope(
        message="Coupon deactivated successfully",
        data=CouponOut.from_entity(coupon),
    )


@router.get(
    "/{coupon_id}/usages",
    response_model=SuccessEnvelope[CouponUsagePage],
    summary="Coupon usage history (admin)",
)
async def coupon_usages(
    coupon_id: Annotated[uuid.UUID, Path(description="Coupon id")],
    repo: CouponRepositoryDep,
    _: AdminReadDep,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[CouponUsagePage]:
    coupon = await repo.get_by_id(coupon_id)
    if coupon is None:
        raise NotFoundError("Coupon not found", error_code="coupon_not_found")
    usages, total = await repo.list_usages(
        coupon_id, limit=limit, offset=(page - 1) * limit
    )
    return SuccessEnvelope(
        message="Coupon usage history retrieved successfully",
        data=CouponUsagePage.build(
            [
                CouponUsageOut.from_entity(u, coupon_code=coupon.code) for u in usages
            ],
            total=total,
            page=page,
            limit=limit,
        ),
    )


@router.get(
    "/{coupon_id}/stats",
    response_model=SuccessEnvelope[dict],
    summary="Coupon usage statistics (admin)",
)
async def coupon_stats(
    coupon_id: Annotated[uuid.UUID, Path(description="Coupon id")],
    repo: CouponRepositoryDep,
    _: AdminReadDep,
) -> SuccessEnvelope[dict]:
    coupon = await repo.get_by_id(coupon_id)
    if coupon is None:
        raise NotFoundError("Coupon not found", error_code="coupon_not_found")
    total_used = await repo.count_usages(coupon.id)
    return SuccessEnvelope(
        message="Coupon statistics retrieved successfully",
        data={
            "coupon_id": str(coupon.id),
            "code": coupon.code,
            "is_active": coupon.is_active,
            "usage_limit_total": coupon.usage_limit_total,
            "usage_limit_per_customer": coupon.usage_limit_per_customer,
            "total_used": total_used,
            "remaining": (
                None
                if coupon.usage_limit_total is None
                else max(coupon.usage_limit_total - total_used, 0)
            ),
            "discount_type": coupon.discount_type.value,
            "discount_value": str(coupon.discount_value),
        },
    )


# ------------------------------------------------------------------- customer
@router.post(
    "/validate",
    response_model=SuccessEnvelope[CouponValidateOut],
    summary="Validate a coupon and preview its discount",
)
async def validate_coupon(
    payload: CouponCode,
    pricing: PricingServiceDep,
    user: CurrentUser,
) -> SuccessEnvelope[CouponValidateOut]:
    """Preview the discount a coupon would grant on the caller's current cart.

    Prices the caller's cart lines from the catalogue and applies every
    eligibility rule. No usage row is written -- this is advisory only. The
    binding check happens at order placement under a row lock.
    """
    cart_items = await CartRepository(pricing.session).list_for_user(user.id)

    lines = []
    subtotal = Decimal("0.00")
    for item in cart_items:
        product: Product = item.product
        line_total = product.price * item.quantity
        lines.append((item.product_id, product.category_id, line_total))
        subtotal += line_total

    try:
        evaluation = await pricing.assert_eligible(
            user,
            payload.coupon_code,
            subtotal,
            lines,
            now=datetime.now(timezone.utc),
        )
        discount = pricing.compute_discount(
            evaluation.coupon, evaluation.discount_base
        )
        return SuccessEnvelope(
            message="Coupon is valid",
            data=CouponValidateOut(
                eligible=True,
                coupon_code=evaluation.coupon.code,
                discount_type=evaluation.coupon.discount_type,
                discount_value=evaluation.coupon.discount_value,
                discount_amount=discount,
                discount_base=evaluation.discount_base,
                message="Coupon applies to your order",
            ),
        )
    except AppError as exc:
        return SuccessEnvelope(
            message=exc.message,
            data=CouponValidateOut(
                eligible=False,
                coupon_code=payload.coupon_code,
                message=exc.message,
            ),
        )


@router.get(
    "/me/usages",
    response_model=SuccessEnvelope[CouponUsagePage],
    summary="My coupon usage history",
)
async def my_coupon_usages(
    repo: CouponRepositoryDep,
    user: CurrentUser,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[CouponUsagePage]:
    usages, total = await repo.list_usages_by_user(
        user.id, limit=limit, offset=(page - 1) * limit
    )
    out = []
    for usage in usages:
        coupon = await repo.get_by_id(usage.coupon_id)
        out.append(
            CouponUsageOut.from_entity(
                usage, coupon_code=coupon.code if coupon else None
            )
        )
    return SuccessEnvelope(
        message="Your coupon usage history retrieved successfully",
        data=CouponUsagePage.build(out, total=total, page=page, limit=limit),
    )


__all__ = ["router"]
