"""Testimonial request/response schemas."""
from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TestimonialCreate(BaseModel):
    """Create a testimonial (admin)."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=150)
    role: str | None = Field(default=None, max_length=150)
    content: str = Field(min_length=1)
    rating: int = Field(ge=1, le=5)
    is_approved: bool = False
    is_featured: bool = False
    display_order: int = Field(default=0, ge=0, le=100_000)
    image_url: str | None = Field(default=None, max_length=500)

    @field_validator("name", "content")
    @classmethod
    def _blank_is_invalid(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("role")
    @classmethod
    def _blank_role_is_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("image_url")
    @classmethod
    def _image_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if not value.startswith(("http://", "https://", "/")):
            raise ValueError(
                "image_url must be an http(s) URL or a root-relative path"
            )
        return value


class TestimonialUpdate(BaseModel):
    """Partial update; only fields present in the body are changed."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=150)
    role: str | None = Field(default=None, max_length=150)
    content: str | None = Field(default=None, min_length=1)
    rating: int | None = Field(default=None, ge=1, le=5)
    is_approved: bool | None = None
    is_featured: bool | None = None
    display_order: int | None = Field(default=None, ge=0, le=100_000)
    image_url: str | None = Field(default=None, max_length=500)

    @field_validator("name", "content")
    @classmethod
    def _blank_is_invalid(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("role")
    @classmethod
    def _blank_role_is_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("image_url")
    @classmethod
    def _image_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if not value.startswith(("http://", "https://", "/")):
            raise ValueError(
                "image_url must be an http(s) URL or a root-relative path"
            )
        return value


class TestimonialOut(BaseModel):
    """A testimonial as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    role: str | None = None
    content: str
    rating: int
    is_approved: bool
    is_featured: bool
    display_order: int
    image_url: str | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_entity(cls, testimonial) -> "TestimonialOut":
        return cls(
            id=testimonial.id,
            name=testimonial.name,
            role=testimonial.role,
            content=testimonial.content,
            rating=testimonial.rating,
            is_approved=testimonial.is_approved,
            is_featured=testimonial.is_featured,
            display_order=testimonial.display_order,
            image_url=testimonial.image_url,
            created_at=testimonial.created_at,
            updated_at=testimonial.updated_at,
        )


class TestimonialPage(BaseModel):
    testimonials: list[TestimonialOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    limit: int = 20
    pages: int = 0

    @classmethod
    def build(
        cls,
        testimonials: list[TestimonialOut],
        *,
        total: int,
        page: int,
        limit: int,
    ) -> "TestimonialPage":
        pages = (total + limit - 1) // limit if limit else 0
        return cls(
            testimonials=testimonials,
            total=total,
            page=page,
            limit=limit,
            pages=pages,
        )


__all__ = [
    "TestimonialCreate",
    "TestimonialOut",
    "TestimonialPage",
    "TestimonialUpdate",
]
