"""product_reviews: verified-buyer ratings and moderated feedback

Revision ID: 0015_product_reviews
Revises: 0014_payment_refunds
Create Date: 2026-12-06

A review belongs to one product and one customer. The unique
``(product_id, user_id)`` constraint allows exactly one review per customer per
product. ``order_id`` records the delivered order that verified the purchase;
``is_verified_purchase`` keeps the badge if that order is later removed. Reviews
are moderated through ``is_approved``: only approved rows are public and counted
in the product's denormalised ``rating`` / ``review_count`` aggregates.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015_product_reviews"
down_revision = "0014_payment_refunds"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "product_reviews",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=150), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "is_verified_purchase",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
        sa.Column(
            "is_approved", sa.Boolean(), server_default="false", nullable=False
        ),
        sa.Column("moderated_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "moderated_at", sa.DateTime(timezone=True), nullable=True
        ),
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
        sa.CheckConstraint(
            "rating >= 1 AND rating <= 5",
            name="ck_product_reviews_rating_range",
        ),
        sa.CheckConstraint(
            "char_length(content) > 0",
            name="ck_product_reviews_content_not_empty",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_product_reviews_order_id_orders",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_product_reviews_product_id_products",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_product_reviews_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["moderated_by_id"],
            ["users.id"],
            name="fk_product_reviews_moderated_by_id_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_product_reviews"),
        sa.UniqueConstraint(
            "product_id",
            "user_id",
            name="uq_product_reviews_product_user",
        ),
    )
    op.create_index(
        "ix_product_reviews_product_id",
        "product_reviews",
        ["product_id"],
        unique=False,
    )
    op.create_index(
        "ix_product_reviews_user_id",
        "product_reviews",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_product_reviews_is_approved",
        "product_reviews",
        ["is_approved"],
        unique=False,
    )
    op.create_index(
        "ix_product_reviews_created_at",
        "product_reviews",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_product_reviews_product_approved",
        "product_reviews",
        ["product_id", "is_approved"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_product_reviews_product_approved", table_name="product_reviews"
    )
    op.drop_index("ix_product_reviews_created_at", table_name="product_reviews")
    op.drop_index("ix_product_reviews_is_approved", table_name="product_reviews")
    op.drop_index("ix_product_reviews_user_id", table_name="product_reviews")
    op.drop_index("ix_product_reviews_product_id", table_name="product_reviews")
    op.drop_table("product_reviews")
