"""Record of user role / zone changes (`user_access_changes`), append-only.

The Give Access page can now change the role and assigned zone of an EXISTING user. Every change is
recorded here: whose access, old and new role, old and new zone, which admin, when. A DB trigger refuses
UPDATE, DELETE and TRUNCATE, so the record can never be rewritten. Check constraints accept only the
known roles / zones as NEW values (old values are kept exactly as they were).

Creates one empty table. Changes no existing row (users, inventory, history): Allbirds and Part 2 untouched.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.access import ACCESS_CHANGE_CHECKS, ACCESS_CHANGES_APPEND_ONLY_FUNCTION


revision: str = '0008'
down_revision: Union[str, None] = '0007'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_access_changes",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("old_role", sa.String(length=50), nullable=False),
        sa.Column("new_role", sa.String(length=50), nullable=False),
        sa.Column("old_zone", sa.String(length=80), nullable=False),
        sa.Column("new_zone", sa.String(length=80), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("changed_by", sa.Integer(), sa.ForeignKey("warehouse_users.id", ondelete="RESTRICT"),
                  nullable=False),
        *[sa.CheckConstraint(sql, name=name) for name, sql in ACCESS_CHANGE_CHECKS.items()],
    )
    op.create_index("ix_user_access_changes_user_id", "user_access_changes", ["user_id"])
    op.create_index("ix_user_access_changes_changed_by", "user_access_changes", ["changed_by"])
    op.execute(ACCESS_CHANGES_APPEND_ONLY_FUNCTION)
    op.execute("CREATE TRIGGER trg_user_access_changes_append_only BEFORE UPDATE OR DELETE OR TRUNCATE "
               "ON user_access_changes FOR EACH STATEMENT EXECUTE FUNCTION user_access_changes_append_only()")


def downgrade() -> None:
    # Refuse instead of silently dropping the record of access changes made in the app.
    n = op.get_bind().execute(sa.text("SELECT count(*) FROM user_access_changes")).scalar()
    if n:
        raise RuntimeError(f"Downgrade 0008 refused: {n} recorded user access change(s) would be lost. Nothing changed.")
    op.drop_table("user_access_changes")  # drops its indexes and trigger too
    op.execute("DROP FUNCTION user_access_changes_append_only()")
