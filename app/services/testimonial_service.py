"""Testimonial business logic.

Public callers only ever see approved testimonials. Admin callers can create,
update, approve/unapprove, feature/unfeature and delete testimonials.
``is_approved`` is the moderation gate; ``is_featured`` promotes an approved
testimonial into the homepage carousel.
"""
from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from ..core.exceptions import ConflictError, NotFoundError
from ..core.logging import get_logger
from ..models.testimonial import Testimonial
from ..repositories.testimonial_repository import TestimonialFilter, TestimonialRepository

logger = get_logger(__name__)


class TestimonialService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.testimonials = TestimonialRepository(session)

    # -------------------------------------------------------------------- read
    async def list(
        self,
        *,
        filters: TestimonialFilter | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Testimonial], int]:
        return await self.testimonials.list(
            filters=filters, limit=limit, offset=offset
        )

    async def get(self, testimonial_id: uuid.UUID) -> Testimonial:
        testimonial = await self.testimonials.get_by_id(testimonial_id)
        if testimonial is None:
            raise NotFoundError(
                "Testimonial not found", error_code="testimonial_not_found"
            )
        return testimonial

    # ------------------------------------------------------------------ write
    async def create(self, **values: object) -> Testimonial:
        testimonial = await self.testimonials.create(**values)
        logger.info(
            "testimonial.created",
            testimonial_id=str(testimonial.id),
            name=testimonial.name,
            rating=testimonial.rating,
        )
        return testimonial

    async def update(
        self, testimonial_id: uuid.UUID, **values: object
    ) -> Testimonial:
        testimonial = await self.get(testimonial_id)
        testimonial = await self.testimonials.update(testimonial, **values)
        logger.info(
            "testimonial.updated",
            testimonial_id=str(testimonial.id),
            fields=sorted(values),
        )
        return testimonial

    async def approve(self, testimonial_id: uuid.UUID) -> Testimonial:
        testimonial = await self.get(testimonial_id)
        testimonial.is_approved = True
        await self.session.flush()
        logger.info(
            "testimonial.approved", testimonial_id=str(testimonial.id)
        )
        return testimonial

    async def unapprove(self, testimonial_id: uuid.UUID) -> Testimonial:
        testimonial = await self.get(testimonial_id)
        testimonial.is_approved = False
        await self.session.flush()
        logger.info(
            "testimonial.unapproved", testimonial_id=str(testimonial.id)
        )
        return testimonial

    async def feature(self, testimonial_id: uuid.UUID) -> Testimonial:
        testimonial = await self.get(testimonial_id)
        if not testimonial.is_approved:
            raise ConflictError(
                "Only an approved testimonial can be featured",
                error_code="testimonial_not_approved",
            )
        testimonial.is_featured = True
        await self.session.flush()
        logger.info(
            "testimonial.featured", testimonial_id=str(testimonial.id)
        )
        return testimonial

    async def unfeature(self, testimonial_id: uuid.UUID) -> Testimonial:
        testimonial = await self.get(testimonial_id)
        testimonial.is_featured = False
        await self.session.flush()
        logger.info(
            "testimonial.unfeatured", testimonial_id=str(testimonial.id)
        )
        return testimonial

    async def delete(self, testimonial_id: uuid.UUID) -> None:
        testimonial = await self.get(testimonial_id)
        await self.testimonials.delete(testimonial)
        logger.info(
            "testimonial.deleted",
            testimonial_id=str(testimonial_id),
            name=testimonial.name,
        )


__all__ = ["TestimonialService"]
