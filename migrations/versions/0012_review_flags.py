"""Review flags (floor app F4): `review_flags`, one row per thing a manager or admin should look at. Add-only.

  kind RECOUNT   a floor Recount whose line differences add up to more than 10 pcs (applied at once; flagged after)
  kind TAKE_OUT  a floor Take out of more than 10 pcs for Damaged / Return to vendor / Correction (never blocked)

Columns: the spot, expected and counted (or before / after) pieces, the lines (JSON: style, color, size, expected,
counted, ...), who and when; reviewed_at / reviewed_by / review_note stay empty until a manager or admin marks it
"Reviewed".
DB guard: never deleted or truncated; the only change allowed is setting reviewed_at + reviewed_by (+ review_note) once,
from empty. Every other column is frozen. No existing table or row changes (Allbirds data untouched).
Every statement is written out here (not imported from app code), so this file never changes once released.
Downgrade refuses while any flag exists.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = '0012'
down_revision: Union[str, None] = '0011'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

REVIEW_FLAGS_GUARD = """
CREATE FUNCTION review_flags_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'review flags are never deleted (% refused)', TG_OP;
  END IF;
  IF OLD.reviewed_at IS NOT NULL THEN
    RAISE EXCEPTION 'review flag % was already reviewed: it never changes again', OLD.id;
  END IF;
  IF NEW.reviewed_at IS NULL
     OR NEW.id IS DISTINCT FROM OLD.id OR NEW.kind IS DISTINCT FROM OLD.kind
     OR NEW.location_id IS DISTINCT FROM OLD.location_id OR NEW.expected_pcs IS DISTINCT FROM OLD.expected_pcs
     OR NEW.counted_pcs IS DISTINCT FROM OLD.counted_pcs OR NEW.lines IS DISTINCT FROM OLD.lines
     OR NEW.created_at IS DISTINCT FROM OLD.created_at OR NEW.created_by IS DISTINCT FROM OLD.created_by THEN
    RAISE EXCEPTION 'review flag %: only "reviewed" (who, when, note) can be set, once', OLD.id;
  END IF;
  RETURN NEW;
END $$
"""


def _user_fk(name, nullable):
    return sa.Column(name, sa.Integer(), sa.ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "review_flags",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("location_id", sa.BigInteger(), sa.ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("expected_pcs", sa.Integer(), nullable=False),
        sa.Column("counted_pcs", sa.Integer(), nullable=False),
        sa.Column("lines", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        _user_fk("created_by", nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        _user_fk("reviewed_by", nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.CheckConstraint("kind IN ('RECOUNT', 'TAKE_OUT')", name="ck_review_flags_kind"),
        sa.CheckConstraint("expected_pcs >= 0 AND counted_pcs >= 0", name="ck_review_flags_pcs"),
        sa.CheckConstraint("jsonb_typeof(lines) = 'array'", name="ck_review_flags_lines"),
        sa.CheckConstraint("(reviewed_at IS NULL) = (reviewed_by IS NULL)", name="ck_review_flags_reviewed"),
        sa.CheckConstraint("reviewed_at IS NOT NULL OR review_note IS NULL", name="ck_review_flags_note"),
    )
    op.create_index("ix_review_flags_open", "review_flags", ["created_at"],
                    postgresql_where=sa.text("reviewed_at IS NULL"))
    op.create_index("ix_review_flags_location_id", "review_flags", ["location_id"])
    op.create_index("ix_review_flags_created_by", "review_flags", ["created_by"])
    op.create_index("ix_review_flags_reviewed_by", "review_flags", ["reviewed_by"])
    op.execute(REVIEW_FLAGS_GUARD)
    op.execute("CREATE TRIGGER trg_review_flags_guard BEFORE UPDATE OR DELETE ON review_flags FOR EACH ROW "
               "EXECUTE FUNCTION review_flags_guard()")
    op.execute("CREATE TRIGGER trg_review_flags_no_truncate BEFORE TRUNCATE ON review_flags FOR EACH STATEMENT "
               "EXECUTE FUNCTION review_flags_guard()")


def downgrade() -> None:
    n = op.get_bind().execute(sa.text("SELECT count(*) FROM review_flags")).scalar()
    if n:
        raise RuntimeError(f"Downgrade 0012 refused: {n} review flag(s) are recorded. Nothing changed.")
    op.execute("DROP TRIGGER trg_review_flags_no_truncate ON review_flags")
    op.execute("DROP TRIGGER trg_review_flags_guard ON review_flags")
    op.drop_table("review_flags")
    op.execute("DROP FUNCTION review_flags_guard()")
