"""inventory: append-only movement ledger

Revision ID: 0009_inventory_movements
Revises: 0008_catalog_management
Create Date: 2026-12-01

Every change to ``products.stock_quantity`` writes a row here in the same
transaction. The ledger stores the before/after quantities as well as the signed
change, so it can be reconciled without trusting a running total.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_inventory_movements"
down_revision = "0008_catalog_management"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    movement_type = postgresql.ENUM(
        "initial",
        "restock",
        "reduction",
        "adjustment",
        "sale",
        "cancellation",
        name="inventory_movement_type",
        create_type=False,
    )
    movement_type.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "inventory_movements",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("movement_type", movement_type, nullable=False),
        sa.Column(
            "reason",
            sa.String(length=50),
            server_default="other",
            nullable=False,
        ),
        sa.Column("note", sa.String(length=255), nullable=True),
        sa.Column("quantity_change", sa.Integer(), nullable=False),
        sa.Column("previous_quantity", sa.Integer(), nullable=False),
        sa.Column("new_quantity", sa.Integer(), nullable=False),
        sa.Column("reference_type", sa.String(length=30), nullable=True),
        sa.Column("reference_id", sa.String(length=64), nullable=True),
        sa.Column("performed_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("performed_by_name", sa.String(length=150), nullable=True),
        sa.Column("performed_by_email", sa.String(length=320), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "quantity_change <> 0",
            name="ck_inventory_movements_quantity_change_non_zero",
        ),
        sa.CheckConstraint(
            "previous_quantity >= 0",
            name="ck_inventory_movements_previous_quantity_non_negative",
        ),
        sa.CheckConstraint(
            "new_quantity >= 0",
            name="ck_inventory_movements_new_quantity_non_negative",
        ),
        sa.CheckConstraint(
            "new_quantity = previous_quantity + quantity_change",
            name="ck_inventory_movements_quantity_consistent",
        ),
        sa.CheckConstraint(
            "char_length(reason) > 0",
            name="ck_inventory_movements_reason_not_empty",
        ),
        sa.ForeignKeyConstraint(
            ["performed_by_id"],
            ["users.id"],
            name="fk_inventory_movements_performed_by_id_users",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_inventory_movements_product_id_products",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_inventory_movements"),
    )
    op.create_index(
        "ix_inventory_movements_product_created_at",
        "inventory_movements",
        ["product_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_movements_created_at",
        "inventory_movements",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_movements_type",
        "inventory_movements",
        ["movement_type"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_movements_reason",
        "inventory_movements",
        ["reason"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_movements_reference",
        "inventory_movements",
        ["reference_type", "reference_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_inventory_movements_reference", table_name="inventory_movements"
    )
    op.drop_index("ix_inventory_movements_reason", table_name="inventory_movements")
    op.drop_index("ix_inventory_movements_type", table_name="inventory_movements")
    op.drop_index(
        "ix_inventory_movements_created_at", table_name="inventory_movements"
    )
    op.drop_index(
        "ix_inventory_movements_product_created_at",
        table_name="inventory_movements",
    )
    op.drop_table("inventory_movements")
    op.execute("DROP TYPE inventory_movement_type")
