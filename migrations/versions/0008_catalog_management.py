"""catalog management: SKU, featured flags, manual ordering, gallery images

Revision ID: 0008_catalog_management
Revises: 0007_admin_rbac
Create Date: 2026-11-30

Adds the fields the product/category management screens need without touching
the existing catalogue contract: ``products.image_url`` stays the cover the
storefront already reads, while ``product_images`` now holds the gallery.
Existing products are backfilled with a primary gallery row so an admin can see
and reorder what was previously only a single URL.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008_catalog_management"
down_revision = "0007_admin_rbac"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ------------------------------------------------------------ categories
    op.add_column(
        "categories",
        sa.Column("is_featured", sa.Boolean(), server_default="false", nullable=False),
    )
    op.create_index(
        "ix_categories_is_featured", "categories", ["is_featured"], unique=False
    )

    # -------------------------------------------------------------- products
    op.add_column(
        "products", sa.Column("sku", sa.String(length=64), nullable=True)
    )
    op.add_column(
        "products",
        sa.Column("is_featured", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column(
        "products",
        sa.Column("display_order", sa.Integer(), server_default="0", nullable=False),
    )
    # A unique *index* rather than a UNIQUE constraint: Postgres treats NULLs as
    # distinct, so the legacy rows without a SKU do not collide with each other.
    op.create_index("uq_products_sku", "products", ["sku"], unique=True)
    op.create_index(
        "ix_products_is_featured", "products", ["is_featured"], unique=False
    )
    op.create_index(
        "ix_products_display_order", "products", ["display_order"], unique=False
    )

    # -------------------------------------------------------- product images
    op.create_table(
        "product_images",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("url", sa.String(length=500), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=True),
        sa.Column("alt_text", sa.String(length=255), nullable=True),
        sa.Column("is_primary", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("display_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "display_order >= 0", name="ck_product_images_display_order_non_negative"
        ),
        sa.CheckConstraint(
            "char_length(url) > 0", name="ck_product_images_url_not_empty"
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_product_images_product_id_products",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_product_images"),
    )
    op.create_index(
        "ix_product_images_product_id",
        "product_images",
        ["product_id"],
        unique=False,
    )
    op.create_index(
        "uq_product_images_primary",
        "product_images",
        ["product_id"],
        unique=True,
        postgresql_where=sa.text("is_primary"),
    )

    # Give every existing product a primary gallery row mirroring its cover, so
    # the admin gallery is never mysteriously empty for pre-existing items.
    op.execute(
        """
        INSERT INTO product_images (id, product_id, url, is_primary, display_order, created_at)
        SELECT gen_random_uuid(), id, image_url, true, 0, now()
        FROM products
        """
    )


def downgrade() -> None:
    op.drop_index("uq_product_images_primary", table_name="product_images")
    op.drop_index("ix_product_images_product_id", table_name="product_images")
    op.drop_table("product_images")

    op.drop_index("ix_products_display_order", table_name="products")
    op.drop_index("ix_products_is_featured", table_name="products")
    op.drop_index("uq_products_sku", table_name="products")
    op.drop_column("products", "display_order")
    op.drop_column("products", "is_featured")
    op.drop_column("products", "sku")

    op.drop_index("ix_categories_is_featured", table_name="categories")
    op.drop_column("categories", "is_featured")
