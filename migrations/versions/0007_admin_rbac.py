"""Phase 1 admin foundation: expanded roles and the admin audit trail.

Fresh databases get the final enum labels and check constraint from 0001; this
revision upgrades databases created before the RBAC work. The enum type is
rebuilt because labels added with ``ALTER TYPE ... ADD VALUE`` cannot be used
by a check constraint in the same transaction.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007_admin_rbac"
down_revision = "0006_payments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_ROLES_SQL = (
    "'customer', 'super_admin', 'admin', 'manager', 'order_manager', "
    "'inventory_manager', 'product_manager', 'content_manager', 'staff', 'delivery_agent'"
)

LEGACY_ROLES_SQL = "role IN ('customer', 'admin', 'staff', 'delivery_agent')"

ALL_ROLES_SQL = f"role IN ({NEW_ROLES_SQL})"

CHECK_NAME = "ck_users_ck_users_valid_role"


def _drop_role_check() -> None:
    for name in ("ck_users_valid_role", CHECK_NAME):
        op.execute(f"ALTER TABLE users DROP CONSTRAINT IF EXISTS {name}")


def upgrade() -> None:
    _drop_role_check()
    op.execute("ALTER TABLE users ALTER COLUMN role DROP DEFAULT")
    op.execute(f"CREATE TYPE user_role_new AS ENUM ({NEW_ROLES_SQL})")
    op.execute(
        "ALTER TABLE users ALTER COLUMN role TYPE user_role_new "
        "USING role::text::user_role_new"
    )
    op.execute("DROP TYPE user_role")
    op.execute("ALTER TYPE user_role_new RENAME TO user_role")
    op.execute("ALTER TABLE users ALTER COLUMN role SET DEFAULT 'customer'")
    op.execute(
        f"ALTER TABLE users ADD CONSTRAINT {CHECK_NAME} CHECK ({ALL_ROLES_SQL})"
    )

    op.create_table(
        "admin_audit_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_email", sa.String(length=320), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("resource_type", sa.String(length=50), nullable=False),
        sa.Column("resource_id", sa.String(length=64), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("ip_address", sa.String(length=45), nullable=True),
        sa.Column("user_agent", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name="fk_admin_audit_log_actor_id_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_admin_audit_log"),
    )
    op.create_index("ix_admin_audit_log_actor_id", "admin_audit_log", ["actor_id"], unique=False)
    op.create_index(
        "ix_admin_audit_log_created_at", "admin_audit_log", ["created_at"], unique=False
    )
    op.create_index(
        "ix_admin_audit_log_resource",
        "admin_audit_log",
        ["resource_type", "resource_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_admin_audit_log_resource", table_name="admin_audit_log")
    op.drop_index("ix_admin_audit_log_created_at", table_name="admin_audit_log")
    op.drop_index("ix_admin_audit_log_actor_id", table_name="admin_audit_log")
    op.drop_table("admin_audit_log")

    _drop_role_check()
    op.execute(
        "UPDATE users SET role = 'admin' WHERE role::text IN "
        "('super_admin', 'manager', 'order_manager', 'inventory_manager', "
        "'product_manager', 'content_manager')"
    )
    op.execute("ALTER TABLE users ALTER COLUMN role DROP DEFAULT")
    op.execute(
        "CREATE TYPE user_role_old AS ENUM ('customer', 'admin', 'staff', 'delivery_agent')"
    )
    op.execute(
        "ALTER TABLE users ALTER COLUMN role TYPE user_role_old "
        "USING role::text::user_role_old"
    )
    op.execute("DROP TYPE user_role")
    op.execute("ALTER TYPE user_role_old RENAME TO user_role")
    op.execute("ALTER TABLE users ALTER COLUMN role SET DEFAULT 'customer'")
    op.execute(
        f"ALTER TABLE users ADD CONSTRAINT {CHECK_NAME} CHECK ({LEGACY_ROLES_SQL})"
    )
