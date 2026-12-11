"""payments: track cumulative refund amount

Revision ID: 0011_payments_refund_amount
Revises: 0010_coupons
Create Date: 2026-12-01

Adds ``refund_amount`` to ``payments`` so partial refunds can be tracked
cumulatively and a payment can never be refunded more than its captured
amount.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "0011_payments_refund_amount"
down_revision = "0010_coupons"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "payments",
        sa.Column(
            "refund_amount",
            sa.Numeric(precision=12, scale=2),
            nullable=False,
            server_default="0.00",
        ),
    )
    op.create_check_constraint(
        "ck_payments_refund_amount_non_negative",
        "payments",
        "refund_amount >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_payments_refund_amount_non_negative", "payments", type_="check"
    )
    op.drop_column("payments", "refund_amount")
