"""newsletter: subscription storage for marketing email

Revision ID: 0012_newsletter
Revises: 0011_payments_refund_amount
Create Date: 2026-12-03

A newsletter subscription is owned by an email address, not by a user account:
visitors may subscribe without registering, and a subscribed email does not
imply an account exists.

``email`` is unique and normalised to lowercase on write so that
``you@example.com`` and ``YOU@EXAMPLE.COM`` cannot both subscribe. Subscriptions
are never hard-deleted: unsubscribing flips ``is_subscribed`` to false and
stamps ``unsubscribed_at`` so the audit trail of who opted in and when is
preserved.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012_newsletter"
down_revision = "0011_payments_refund_amount"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

newsletter_source = postgresql.ENUM(
    "website",
    "checkout",
    "admin",
    name="newsletter_source",
    create_type=False,
)


def upgrade() -> None:
    newsletter_source.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "newsletter_subscriptions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("name", sa.String(length=150), nullable=True),
        sa.Column(
            "source",
            newsletter_source,
            nullable=False,
            server_default="website",
        ),
        sa.Column("is_subscribed", sa.Boolean(), server_default="true", nullable=False),
        sa.Column(
            "subscribed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("unsubscribed_at", sa.DateTime(timezone=True), nullable=True),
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
            "char_length(email) > 3", name="ck_newsletter_subscriptions_email_min_length"
        ),
        sa.CheckConstraint(
            "char_length(name) = 0 OR char_length(name) > 0",
            name="ck_newsletter_subscriptions_name_not_blank",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_newsletter_subscriptions"),
        sa.UniqueConstraint("email", name="uq_newsletter_subscriptions_email"),
    )
    op.create_index(
        "ix_newsletter_subscriptions_is_subscribed",
        "newsletter_subscriptions",
        ["is_subscribed"],
        unique=False,
    )
    op.create_index(
        "ix_newsletter_subscriptions_created_at",
        "newsletter_subscriptions",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_newsletter_subscriptions_created_at", table_name="newsletter_subscriptions"
    )
    op.drop_index(
        "ix_newsletter_subscriptions_is_subscribed",
        table_name="newsletter_subscriptions",
    )
    op.drop_table("newsletter_subscriptions")
    op.execute("DROP TYPE newsletter_source")
