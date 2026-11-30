"""LPN labels: a batch is printed once (printed_at / printed_by) and every reprint is recorded (`lpn_reprints`).

  lpn_label_batches.printed_at / printed_by  set when the batch PDF is handed out (both or neither); a second
                                             batch print is refused by the app, single numbers are reprinted instead
  lpn_reprints                               one row per reprinted LPN label: who, when, why. Append-only (trigger).
Existing batches start as "not printed yet". Changes no existing data.
All SQL is written out here (not imported from app code), so this migration never changes once released.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0007'
down_revision: Union[str, None] = '0006'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

REPRINTS_APPEND_ONLY = (
    "CREATE FUNCTION lpn_reprints_append_only() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "BEGIN RAISE EXCEPTION 'lpn_reprints is append-only (% refused)', TG_OP; END $$"
)


def upgrade() -> None:
    op.add_column("lpn_label_batches", sa.Column("printed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("lpn_label_batches", sa.Column("printed_by", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_lpn_label_batches_printed_by", "lpn_label_batches", "warehouse_users",
                          ["printed_by"], ["id"], ondelete="RESTRICT")
    op.create_index("ix_lpn_label_batches_printed_by", "lpn_label_batches", ["printed_by"])
    op.create_check_constraint("ck_lpn_label_batches_printed", "lpn_label_batches",
                               "(printed_at IS NULL) = (printed_by IS NULL)")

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
    bind = op.get_bind()
    printed = bind.execute(sa.text("SELECT count(*) FROM lpn_label_batches WHERE printed_at IS NOT NULL")).scalar()
    reprints = bind.execute(sa.text("SELECT count(*) FROM lpn_reprints")).scalar()
    if printed or reprints:
        raise RuntimeError(f"Downgrade 0007 refused: {printed} printed batch(es) and {reprints} reprint record(s) "
                           "would be lost. Nothing changed.")
    op.drop_table("lpn_reprints")  # drops its trigger
    op.execute("DROP FUNCTION lpn_reprints_append_only()")
    op.drop_constraint("ck_lpn_label_batches_printed", "lpn_label_batches", type_="check")
    op.drop_index("ix_lpn_label_batches_printed_by", table_name="lpn_label_batches")
    op.drop_constraint("fk_lpn_label_batches_printed_by", "lpn_label_batches", type_="foreignkey")
    op.drop_column("lpn_label_batches", "printed_by")
    op.drop_column("lpn_label_batches", "printed_at")
