"""coupons: offer and coupon management

Revision ID: 0010_coupons
Revises: 0009_inventory_movements
Create Date: 2026-12-01

Every discount applied to an order is backed by a coupon row and an append-only
coupon_usage ledger row, both written in the same transaction as the order so a
discount can never be granted without a durable record of who redeemed it.

``coupons.code`` is normalised to upper case and unique, so coupon lookup is a
single indexed equality check and code guessing cannot collide.

``applicable_products`` / ``applicable_categories`` are join tables: an empty
set means "all products / all categories". When both are empty the coupon
applies to every line; when either is populated only lines whose product is
applicable contribute to the discount base.

Coupon redemption is serialised with ``SELECT ... FOR UPDATE`` on the coupon
row, so two concurrent checkouts using the same limited coupon cannot both
succeed past the usage limit.

Combining with sale prices: a coupon applies to the line subtotal at the price
charged (``order_items.unit_price``), which is the catalogue price at checkout
and may already reflect a product sale price relative to ``mrp``. Coupons
*stack* with product sale prices -- the discount base is what the customer is
actually charged per line, not ``mrp``.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010_coupons"
down_revision = "0009_inventory_movements"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

discount_type_enum = postgresql.ENUM(
    "percentage",
    "fixed",
    name="coupon_discount_type",
    create_type=False,
)


def upgrade() -> None:
    discount_type_enum.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "coupons",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column("code", sa.String(length=50), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column(
            "discount_type",
            discount_type_enum,
            nullable=False,
        ),
        sa.Column(
            "discount_value",
            sa.Numeric(precision=12, scale=2),
            nullable=False,
        ),
        sa.Column(
            "min_order_value",
            sa.Numeric(precision=12, scale=2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "max_discount",
            sa.Numeric(precision=12, scale=2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column("usage_limit_total", sa.Integer(), nullable=True),
        sa.Column(
            "usage_limit_per_customer",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
        sa.Column(
            "start_date",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expiry_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default="true",
        ),
        sa.Column(
            "first_order_only",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "discount_value > 0",
            name="ck_coupons_discount_value_positive",
        ),
        sa.CheckConstraint(
            "min_order_value >= 0",
            name="ck_coupons_min_order_value_non_negative",
        ),
        sa.CheckConstraint(
            "max_discount >= 0",
            name="ck_coupons_max_discount_non_negative",
        ),
        sa.CheckConstraint(
            "usage_limit_per_customer > 0",
            name="ck_coupons_usage_limit_per_customer_positive",
        ),
        sa.CheckConstraint(
            "expiry_date > start_date",
            name="ck_coupons_expiry_after_start",
        ),
        sa.CheckConstraint(
            "char_length(code) > 0",
            name="ck_coupons_code_not_empty",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_coupons"),
        sa.UniqueConstraint("code", name="uq_coupons_code"),
    )
    op.create_index("ix_coupons_code", "coupons", ["code"], unique=False)
    op.create_index("ix_coupons_is_active", "coupons", ["is_active"], unique=False)
    op.create_index("ix_coupons_expiry_date", "coupons", ["expiry_date"], unique=False)

    op.create_table(
        "coupon_applicable_products",
        sa.Column(
            "coupon_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column(
            "product_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["coupon_id"],
            ["coupons.id"],
            name="fk_coupon_applicable_products_coupon_id_coupons",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_coupon_applicable_products_product_id_products",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "coupon_id", "product_id", name="pk_coupon_applicable_products"
        ),
    )
    op.create_index(
        "ix_coupon_applicable_products_coupon_id",
        "coupon_applicable_products",
        ["coupon_id"],
        unique=False,
    )

    op.create_table(
        "coupon_applicable_categories",
        sa.Column(
            "coupon_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column(
            "category_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["coupon_id"],
            ["coupons.id"],
            name="fk_coupon_applicable_categories_coupon_id_coupons",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name="fk_coupon_applicable_categories_category_id_categories",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "coupon_id", "category_id", name="pk_coupon_applicable_categories"
        ),
    )
    op.create_index(
        "ix_coupon_applicable_categories_coupon_id",
        "coupon_applicable_categories",
        ["coupon_id"],
        unique=False,
    )

    op.create_table(
        "coupon_usages",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column(
            "coupon_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column(
            "user_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column(
            "order_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column(
            "discount_amount",
            sa.Numeric(precision=12, scale=2),
            nullable=False,
        ),
        sa.Column(
            "used_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint(
            "discount_amount >= 0",
            name="ck_coupon_usages_discount_amount_non_negative",
        ),
        sa.ForeignKeyConstraint(
            ["coupon_id"],
            ["coupons.id"],
            name="fk_coupon_usages_coupon_id_coupons",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_coupon_usages_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_coupon_usages_order_id_orders",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_coupon_usages"),
    )
    op.create_index(
        "ix_coupon_usages_coupon_id", "coupon_usages", ["coupon_id"], unique=False
    )
    op.create_index(
        "ix_coupon_usages_user_id", "coupon_usages", ["user_id"], unique=False
    )
    op.create_index(
        "ix_coupon_usages_order_id", "coupon_usages", ["order_id"], unique=False
    )
    op.create_index(
        "ix_coupon_usages_used_at", "coupon_usages", ["used_at"], unique=False
    )

    # --- orders: snapshot the coupon used on an order -----------------------
    op.add_column(
        "orders",
        sa.Column(
            "coupon_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )
    op.add_column(
        "orders",
        sa.Column("coupon_code", sa.String(length=50), nullable=True),
    )
    op.create_foreign_key(
        "fk_orders_coupon_id_coupons",
        "orders",
        "coupons",
        ["coupon_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_orders_coupon_id", "orders", ["coupon_id"], unique=False)


def downgrade() -> None:
    op.drop_constraint(
        "fk_orders_coupon_id_coupons", "orders", type_="foreignkey"
    )
    op.drop_index("ix_orders_coupon_id", table_name="orders")
    op.drop_column("orders", "coupon_code")
    op.drop_column("orders", "coupon_id")

    op.drop_index("ix_coupon_usages_used_at", table_name="coupon_usages")
    op.drop_index("ix_coupon_usages_order_id", table_name="coupon_usages")
    op.drop_index("ix_coupon_usages_user_id", table_name="coupon_usages")
    op.drop_index("ix_coupon_usages_coupon_id", table_name="coupon_usages")
    op.drop_table("coupon_usages")

    op.drop_index(
        "ix_coupon_applicable_categories_coupon_id",
        table_name="coupon_applicable_categories",
    )
    op.drop_table("coupon_applicable_categories")

    op.drop_index(
        "ix_coupon_applicable_products_coupon_id",
        table_name="coupon_applicable_products",
    )
    op.drop_table("coupon_applicable_products")

    op.drop_index("ix_coupons_expiry_date", table_name="coupons")
    op.drop_index("ix_coupons_is_active", table_name="coupons")
    op.drop_index("ix_coupons_code", table_name="coupons")
    op.drop_table("coupons")
    op.execute("DROP TYPE coupon_discount_type")
