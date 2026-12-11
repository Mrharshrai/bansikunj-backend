"""testimonials: customer social proof for the homepage

Revision ID: 0013_testimonials
Revises: 0012_newsletter
Create Date: 2026-12-03

A testimonial is moderated: ``is_approved`` gates public visibility and
``is_featured`` promotes an approved testimonial into the homepage carousel.
``rating`` is a whole number 1-5 and ``display_order`` decides where an
approved testimonial sits in the listing.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0013_testimonials"
down_revision = "0012_newsletter"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "testimonials",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("role", sa.String(length=150), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("is_approved", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("is_featured", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("display_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("image_url", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("char_length(name) > 0", name="ck_testimonials_name_not_empty"),
        sa.CheckConstraint(
            "char_length(content) > 0", name="ck_testimonials_content_not_empty"
        ),
        sa.CheckConstraint(
            "rating >= 1 AND rating <= 5", name="ck_testimonials_rating_range"
        ),
        sa.CheckConstraint(
            "display_order >= 0", name="ck_testimonials_display_order_non_negative"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_testimonials"),
    )
    op.create_index("ix_testimonials_is_approved", "testimonials", ["is_approved"], unique=False)
    op.create_index(
        "ix_testimonials_is_featured", "testimonials", ["is_featured"], unique=False
    )
    op.create_index(
        "ix_testimonials_display_order",
        "testimonials",
        ["display_order"],
        unique=False,
    )
    op.create_index(
        "ix_testimonials_created_at", "testimonials", ["created_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_testimonials_created_at", table_name="testimonials")
    op.drop_index("ix_testimonials_display_order", table_name="testimonials")
    op.drop_index("ix_testimonials_is_featured", table_name="testimonials")
    op.drop_index("ix_testimonials_is_approved", table_name="testimonials")
    op.drop_table("testimonials")
