"""Testimonial endpoints.

Public routes return only approved testimonials, ordered with featured ones
first. Admin routes create, update, approve/unapprove, feature/unfeature and
delete testimonials.

Route order matters: ``/testimonials/admin`` is registered *before*
``/testimonials/{testimonial_id}`` so the literal admin path is not swallowed
by the parameterised route.
"""
from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status

from ...core.dependencies import AdminContext, DbSessionDep, OptionalUser, admin_context
from ...core.envelope import SuccessEnvelope
from ...core.exceptions import NotFoundError
from ...core.permissions import Permission, has_permission
from ...repositories.testimonial_repository import TestimonialFilter
from ...schemas.testimonial import (
    TestimonialCreate,
    TestimonialOut,
    TestimonialPage,
    TestimonialUpdate,
)
from ...services.testimonial_service import TestimonialService

router = APIRouter(prefix="/testimonials", tags=["testimonials"])
TestimonialReadDep = Annotated[
    AdminContext, Depends(admin_context(Permission.OFFERS_VIEW))
]
TestimonialWriteDep = Annotated[
    AdminContext, Depends(admin_context(Permission.OFFERS_MANAGE))
]


def get_testimonial_service(session: DbSessionDep) -> TestimonialService:
    return TestimonialService(session)


TestimonialServiceDep = Annotated[TestimonialService, Depends(get_testimonial_service)]


# ---------------------------------------------------------------- public
@router.get(
    "", response_model=SuccessEnvelope[TestimonialPage], summary="List testimonials"
)
async def list_testimonials(
    service: TestimonialServiceDep,
    viewer: OptionalUser = None,
    include_unapproved: Annotated[
        bool,
        Query(description="Include unapproved testimonials. Requires admin rights."),
    ] = False,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[TestimonialPage]:
    """Approved testimonials, featured ones first, then by display order.

    ``include_unapproved`` only takes effect for an authenticated admin.
    """
    can_manage = has_permission(viewer, Permission.OFFERS_MANAGE)
    testimonials, total = await service.list(
        filters=TestimonialFilter(
            is_approved=None if (include_unapproved and can_manage) else True,
            is_featured=None,
        ),
        limit=limit,
        offset=(page - 1) * limit,
    )
    return SuccessEnvelope(
        message="Testimonials retrieved successfully",
        data=TestimonialPage.build(
            [TestimonialOut.from_entity(t) for t in testimonials],
            total=total,
            page=page,
            limit=limit,
        ),
    )


@router.get(
    "/admin",
    response_model=SuccessEnvelope[TestimonialPage],
    summary="List testimonials (admin)",
)
async def admin_list_testimonials(
    service: TestimonialServiceDep,
    _: TestimonialReadDep,
    q: Annotated[str | None, Query(description="Match name or content.")] = None,
    is_approved: Annotated[
        bool | None, Query(description="Only approved or only unapproved.")
    ] = None,
    is_featured: Annotated[
        bool | None, Query(description="Only featured or only unfeatured.")
    ] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> SuccessEnvelope[TestimonialPage]:
    testimonials, total = await service.list(
        filters=TestimonialFilter(q=q, is_approved=is_approved, is_featured=is_featured),
        limit=limit,
        offset=(page - 1) * limit,
    )
    return SuccessEnvelope(
        message="Testimonials retrieved successfully",
        data=TestimonialPage.build(
            [TestimonialOut.from_entity(t) for t in testimonials],
            total=total,
            page=page,
            limit=limit,
        ),
    )


@router.get(
    "/admin/{testimonial_id}",
    response_model=SuccessEnvelope[TestimonialOut],
    summary="Get one testimonial (admin)",
)
async def admin_get_testimonial(
    testimonial_id: Annotated[uuid.UUID, Path(description="Testimonial id")],
    service: TestimonialServiceDep,
    _: TestimonialReadDep,
) -> SuccessEnvelope[TestimonialOut]:
    testimonial = await service.get(testimonial_id)
    return SuccessEnvelope(
        message="Testimonial retrieved",
        data=TestimonialOut.from_entity(testimonial),
    )


@router.get(
    "/{testimonial_id}",
    response_model=SuccessEnvelope[TestimonialOut],
    summary="Fetch one testimonial",
)
async def get_testimonial(
    testimonial_id: Annotated[uuid.UUID, Path(description="Testimonial id")],
    service: TestimonialServiceDep,
    viewer: OptionalUser = None,
) -> SuccessEnvelope[TestimonialOut]:
    """An unapproved testimonial is only visible to an admin."""
    testimonial = await service.get(testimonial_id)
    can_manage = has_permission(viewer, Permission.OFFERS_MANAGE)
    if not testimonial.is_approved and not can_manage:
        raise NotFoundError(
            "Testimonial not found", error_code="testimonial_not_found"
        )
    return SuccessEnvelope(
        message="Testimonial retrieved",
        data=TestimonialOut.from_entity(testimonial),
    )


# ------------------------------------------------------------------- admin
@router.post(
    "/admin",
    status_code=status.HTTP_201_CREATED,
    response_model=SuccessEnvelope[TestimonialOut],
    summary="Create a testimonial (admin)",
)
async def create_testimonial(
    payload: TestimonialCreate,
    service: TestimonialServiceDep,
    actor: TestimonialWriteDep,
) -> SuccessEnvelope[TestimonialOut]:
    testimonial = await service.create(
        name=payload.name,
        role=payload.role,
        content=payload.content,
        rating=payload.rating,
        is_approved=payload.is_approved,
        is_featured=payload.is_featured,
        display_order=payload.display_order,
        image_url=payload.image_url,
    )
    await actor.record(
        "testimonial.created",
        "testimonial",
        str(testimonial.id),
        {"name": testimonial.name, "rating": testimonial.rating},
    )
    return SuccessEnvelope(
        message="Testimonial created successfully",
        data=TestimonialOut.from_entity(testimonial),
    )


@router.patch(
    "/admin/{testimonial_id}",
    response_model=SuccessEnvelope[TestimonialOut],
    summary="Update a testimonial (admin)",
)
async def update_testimonial(
    testimonial_id: Annotated[uuid.UUID, Path(description="Testimonial id")],
    payload: TestimonialUpdate,
    service: TestimonialServiceDep,
    actor: TestimonialWriteDep,
) -> SuccessEnvelope[TestimonialOut]:
    changes: dict[str, object] = {}
    if payload.name is not None:
        changes["name"] = payload.name
    if payload.role is not None:
        changes["role"] = payload.role
    if payload.content is not None:
        changes["content"] = payload.content
    if payload.rating is not None:
        changes["rating"] = payload.rating
    if payload.is_approved is not None:
        changes["is_approved"] = payload.is_approved
    if payload.is_featured is not None:
        changes["is_featured"] = payload.is_featured
    if payload.display_order is not None:
        changes["display_order"] = payload.display_order
    if payload.image_url is not None:
        changes["image_url"] = payload.image_url

    testimonial = await service.update(testimonial_id, **changes)
    await actor.record(
        "testimonial.updated",
        "testimonial",
        str(testimonial.id),
        {"fields": sorted(changes)},
    )
    return SuccessEnvelope(
        message="Testimonial updated successfully",
        data=TestimonialOut.from_entity(testimonial),
    )


@router.patch(
    "/admin/{testimonial_id}/approve",
    response_model=SuccessEnvelope[TestimonialOut],
    summary="Approve a testimonial (admin)",
)
async def approve_testimonial(
    testimonial_id: Annotated[uuid.UUID, Path(description="Testimonial id")],
    service: TestimonialServiceDep,
    actor: TestimonialWriteDep,
) -> SuccessEnvelope[TestimonialOut]:
    testimonial = await service.approve(testimonial_id)
    await actor.record(
        "testimonial.approved", "testimonial", str(testimonial.id), {}
    )
    return SuccessEnvelope(
        message="Testimonial approved successfully",
        data=TestimonialOut.from_entity(testimonial),
    )


@router.patch(
    "/admin/{testimonial_id}/unapprove",
    response_model=SuccessEnvelope[TestimonialOut],
    summary="Unapprove a testimonial (admin)",
)
async def unapprove_testimonial(
    testimonial_id: Annotated[uuid.UUID, Path(description="Testimonial id")],
    service: TestimonialServiceDep,
    actor: TestimonialWriteDep,
) -> SuccessEnvelope[TestimonialOut]:
    testimonial = await service.unapprove(testimonial_id)
    await actor.record(
        "testimonial.unapproved", "testimonial", str(testimonial.id), {}
    )
    return SuccessEnvelope(
        message="Testimonial unapproved successfully",
        data=TestimonialOut.from_entity(testimonial),
    )


@router.patch(
    "/admin/{testimonial_id}/feature",
    response_model=SuccessEnvelope[TestimonialOut],
    summary="Feature a testimonial (admin)",
)
async def feature_testimonial(
    testimonial_id: Annotated[uuid.UUID, Path(description="Testimonial id")],
    service: TestimonialServiceDep,
    actor: TestimonialWriteDep,
) -> SuccessEnvelope[TestimonialOut]:
    testimonial = await service.feature(testimonial_id)
    await actor.record(
        "testimonial.featured", "testimonial", str(testimonial.id), {}
    )
    return SuccessEnvelope(
        message="Testimonial featured successfully",
        data=TestimonialOut.from_entity(testimonial),
    )


@router.patch(
    "/admin/{testimonial_id}/unfeature",
    response_model=SuccessEnvelope[TestimonialOut],
    summary="Unfeature a testimonial (admin)",
)
async def unfeature_testimonial(
    testimonial_id: Annotated[uuid.UUID, Path(description="Testimonial id")],
    service: TestimonialServiceDep,
    actor: TestimonialWriteDep,
) -> SuccessEnvelope[TestimonialOut]:
    testimonial = await service.unfeature(testimonial_id)
    await actor.record(
        "testimonial.unfeatured", "testimonial", str(testimonial.id), {}
    )
    return SuccessEnvelope(
        message="Testimonial unfeatured successfully",
        data=TestimonialOut.from_entity(testimonial),
    )


@router.delete(
    "/admin/{testimonial_id}",
    response_model=SuccessEnvelope[None],
    summary="Delete a testimonial (admin)",
)
async def delete_testimonial(
    testimonial_id: Annotated[uuid.UUID, Path(description="Testimonial id")],
    service: TestimonialServiceDep,
    actor: TestimonialWriteDep,
) -> SuccessEnvelope[None]:
    await service.delete(testimonial_id)
    await actor.record(
        "testimonial.deleted", "testimonial", str(testimonial_id)
    )
    return SuccessEnvelope(
        message="Testimonial deleted successfully", data=None
    )


__all__ = ["router"]
