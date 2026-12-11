"""Testimonial persistence.

Testimonials are moderated: ``is_approved`` gates public visibility and
``is_featured`` promotes an approved testimonial into the homepage carousel.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.testimonial import Testimonial


@dataclass(frozen=True, slots=True)
class TestimonialFilter:
    """Everything that narrows a testimonial listing."""

    q: str | None = None
    is_approved: bool | None = None
    is_featured: bool | None = None


class TestimonialRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------------ create
    async def create(self, **values: object) -> Testimonial:
        testimonial = Testimonial(**values)
        self.session.add(testimonial)
        await self.session.flush()
        return testimonial

    # -------------------------------------------------------------------- read
    async def get_by_id(
        self, testimonial_id: uuid.UUID | str
    ) -> Testimonial | None:
        result = await self.session.execute(
            select(Testimonial).where(
                Testimonial.id == self._as_uuid(testimonial_id)
            )
        )
        return result.scalar_one_or_none()

    async def list(
        self,
        *,
        filters: TestimonialFilter | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Testimonial], int]:
        """Return one page of testimonials plus the total number of matches."""
        filters = filters or TestimonialFilter()
        conditions = self._conditions(filters)

        total_result = await self.session.execute(
            select(func.count()).select_from(Testimonial).where(*conditions)
        )
        total = int(total_result.scalar_one())

        result = await self.session.execute(
            select(Testimonial)
            .where(*conditions)
            .order_by(
                Testimonial.is_featured.desc(),
                Testimonial.display_order.asc(),
                Testimonial.created_at.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all()), total

    # ------------------------------------------------------------------ write
    async def update(
        self, testimonial: Testimonial, **values: object
    ) -> Testimonial:
        for key, value in values.items():
            setattr(testimonial, key, value)
        await self.session.flush()
        return testimonial

    async def delete(self, testimonial: Testimonial) -> None:
        await self.session.delete(testimonial)
        await self.session.flush()

    # --------------------------------------------------------------- internal
    def _conditions(self, filters: TestimonialFilter) -> list:
        conditions: list = []
        if filters.q:
            pattern = f"%{filters.q.strip()}%"
            conditions.append(
                or_(
                    Testimonial.name.ilike(pattern),
                    Testimonial.content.ilike(pattern),
                    Testimonial.role.ilike(pattern),
                )
            )
        if filters.is_approved is not None:
            conditions.append(Testimonial.is_approved.is_(filters.is_approved))
        if filters.is_featured is not None:
            conditions.append(Testimonial.is_featured.is_(filters.is_featured))
        return conditions

    @staticmethod
    def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


__all__ = ["TestimonialFilter", "TestimonialRepository"]
