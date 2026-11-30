"""LPN box labels (Part 2 receiving): `lpn_label_batches` and `lpns`.

The WMS issues the next range of numbers (LPN00000001, ...) and prints them itself (no BarTender). Every number is a
row in `lpns`, created as PRINTED ("printed, not used"). Receiving marks it USED (one box, forever); VOID burns it (reason, who and
when required).
A batch PDF can be downloaded once (printed_at / printed_by). After that only single printed, never-used numbers can be
reprinted, with a reason; every reprint is a row in the append-only `lpn_reprints` (who, when, why). A trigger allows PRINTED -> USED, PRINTED -> VOID, and USED -> PRINTED only after its box was removed
from an open receipt; VOID is final; code / number / batch never change and nothing is deleted. Changes no existing data.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.lpn import (LPN_CODE_CHECK, LPN_GUARD_FUNCTION, LPN_STATUS_CHECK, LPN_VOID_CHECK, MAX_BATCH,
                     REPRINTS_APPEND_ONLY)


revision: str = '0005'
down_revision: Union[str, None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "lpn_label_batches",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("first_no", sa.Integer(), nullable=False),
        sa.Column("last_no", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("printed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("printed_by", sa.Integer(), sa.ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=True),
        sa.CheckConstraint(f"first_no >= 1 AND last_no >= first_no AND last_no - first_no < {MAX_BATCH}",
                           name="ck_lpn_label_batches_range"),
        sa.CheckConstraint("(printed_at IS NULL) = (printed_by IS NULL)", name="ck_lpn_label_batches_printed"),
    )
    op.create_index("ix_lpn_label_batches_created_by", "lpn_label_batches", ["created_by"])
    op.create_index("ix_lpn_label_batches_printed_by", "lpn_label_batches", ["printed_by"])
    op.create_table(
        "lpns",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("code", sa.String(length=11), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("batch_id", sa.BigInteger(), sa.ForeignKey("lpn_label_batches.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("status", sa.String(length=10), server_default="PRINTED", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("used_by", sa.Integer(), sa.ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("void_reason", sa.Text(), nullable=True),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("voided_by", sa.Integer(), sa.ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=True),
        sa.UniqueConstraint("code", name="uq_lpns_code"),
        sa.UniqueConstraint("number", name="uq_lpns_number"),
        sa.CheckConstraint(LPN_CODE_CHECK, name="ck_lpns_code"),
        sa.CheckConstraint(LPN_STATUS_CHECK, name="ck_lpns_status"),
        sa.CheckConstraint(LPN_VOID_CHECK, name="ck_lpns_void"),
    )
    op.create_index("ix_lpns_batch_id", "lpns", ["batch_id"])
    op.create_index("ix_lpns_voided_by", "lpns", ["voided_by"])
    op.create_index("ix_lpns_used_by", "lpns", ["used_by"])
    op.create_index("ix_lpns_status", "lpns", ["status"])
    op.execute(LPN_GUARD_FUNCTION)
    op.execute("CREATE TRIGGER trg_lpns_guard BEFORE UPDATE OR DELETE ON lpns FOR EACH ROW EXECUTE FUNCTION lpns_guard()")
    op.execute("CREATE TRIGGER trg_lpns_no_truncate BEFORE TRUNCATE ON lpns FOR EACH STATEMENT EXECUTE FUNCTION lpns_guard()")

    op.create_table(
        "lpn_reprints",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("lpn_id", sa.BigInteger(), sa.ForeignKey("lpns.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("reprinted_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("reprinted_by", sa.Integer(), sa.ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=False),
        sa.CheckConstraint("btrim(reason) <> ''", name="ck_lpn_reprints_reason"),
    )
    op.create_index("ix_lpn_reprints_lpn_id", "lpn_reprints", ["lpn_id"])
    op.create_index("ix_lpn_reprints_reprinted_by", "lpn_reprints", ["reprinted_by"])
    op.execute(REPRINTS_APPEND_ONLY)
    op.execute("CREATE TRIGGER trg_lpn_reprints_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON lpn_reprints "
               "FOR EACH STATEMENT EXECUTE FUNCTION lpn_reprints_append_only()")


def downgrade() -> None:
    used = op.get_bind().execute(sa.text("SELECT count(*) FROM lpns WHERE status <> 'PRINTED'")).scalar()
    if used:
        raise RuntimeError(f"Downgrade 0005 refused: {used} LPN(s) are used or void. Nothing changed.")
    op.drop_table("lpn_reprints")  # drops its trigger
    op.execute("DROP FUNCTION lpn_reprints_append_only()")
    op.drop_table("lpns")  # drops its triggers
    op.execute("DROP FUNCTION lpns_guard()")
    op.drop_index("ix_lpn_label_batches_printed_by", table_name="lpn_label_batches")
    op.drop_index("ix_lpn_label_batches_created_by", table_name="lpn_label_batches")
    op.drop_table("lpn_label_batches")
