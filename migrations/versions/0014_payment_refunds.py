"""payment_refunds: durable refund history

Revision ID: 0014_payment_refunds
Revises: 0013_testimonials
Create Date: 2026-12-05

A payment can be refunded more than once (partial refunds), so the latest
provider refund id on ``payments`` is not enough to reconstruct history. Each
refund attempt is recorded here. ``provider_refund_id`` is unique so a replayed
webhook cannot create a duplicate row, and ``(payment_id, idempotency_key)``
makes an administrator's retried request a no-op rather than a second transfer.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014_payment_refunds"
down_revision = "0013_testimonials"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    refund_status = postgresql.ENUM(
        "pending",
        "processed",
        "failed",
        name="refund_status",
        create_type=False,
    )
    refund_status.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "payment_refunds",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("payment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider_refund_id", sa.String(length=100), nullable=True),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "status", refund_status, server_default="pending", nullable=False
        ),
        sa.Column("reason", sa.String(length=50), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("idempotency_key", sa.String(length=100), nullable=True),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("failure_reason", sa.String(length=255), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint("amount > 0", name="ck_payment_refunds_amount_positive"),
        sa.ForeignKeyConstraint(
            ["payment_id"],
            ["payments.id"],
            name="fk_payment_refunds_payment_id_payments",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name="fk_payment_refunds_actor_id_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_payment_refunds"),
        sa.UniqueConstraint(
            "provider_refund_id",
            name="uq_payment_refunds_provider_refund_id",
        ),
        sa.UniqueConstraint(
            "payment_id",
            "idempotency_key",
            name="uq_payment_refunds_payment_idempotency_key",
        ),
    )
    op.create_index(
        "ix_payment_refunds_payment_id",
        "payment_refunds",
        ["payment_id"],
        unique=False,
    )
    op.create_index(
        "ix_payment_refunds_status",
        "payment_refunds",
        ["status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_payment_refunds_status", table_name="payment_refunds")
    op.drop_index("ix_payment_refunds_payment_id", table_name="payment_refunds")
    op.drop_table("payment_refunds")
    postgresql.ENUM(name="refund_status").drop(op.get_bind(), checkfirst=True)
