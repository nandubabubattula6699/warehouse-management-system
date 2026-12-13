"""Boxes (LPN): `boxes`, `box_lines`, `box_events` and the number sequence `box_number_seq`. Add-only.

A box is one physical carton with a unique number printed as Code 128: "LPN" + 8 digits, starting at LPN10000001
(so it can never match a test label LPN00000001... printed on the parked receiving branch).
  boxes       the box: number, where it is (location_id), state IN_STOCK / MISSING / EMPTY, who made it.
              source SHELF = labelled from stock already on a shelf; RECEIPT is reserved for receiving later.
              DB guard: never deleted or truncated; code, number, source and creator never change; EMPTY is final
              (a box number is never reused); IN_STOCK / MISSING always have a location.
  box_lines   what is in it: style / color / size / qty, and the Part 2 stock row (item_id) the pieces belong to.
              Mixed boxes are allowed. A line is never deleted or edited: a change marks it replaced
              (replaced_at / replaced_by) and adds a new line.
  box_events  append-only (DB trigger): every box action with who, when, from / to spot and a note.
              A reprint must have a reason.
Boxes are a layer over the stock rows: labelling a box moves no stock and writes no stock movement.

Creates new tables only. Changes no existing row (inventory, history, users, locations): Allbirds and Part 2
untouched. Every SQL statement is written out here (not imported from app code), so this file never changes once
released. Named so nothing clashes with the parked receiving branch (lpns, lpn_*, receipt_*, revisions 0005-0008).

Revision ID: 0010
Revises: 0004a
Create Date: 2026-12-13
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0010'
down_revision: Union[str, None] = '0004a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BOX_EVENTS = ("LABELLED", "LABEL_PRINTED", "REPRINTED", "MAPPED", "MOVED", "COUNTED", "FOUND", "MISSING",
              "CONTENTS_CHANGED", "EMPTIED")

BOXES_GUARD = """
CREATE FUNCTION boxes_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'boxes are never deleted (% refused)', TG_OP;
  END IF;
  IF NEW.code IS DISTINCT FROM OLD.code OR NEW.number IS DISTINCT FROM OLD.number
     OR NEW.source IS DISTINCT FROM OLD.source OR NEW.created_at IS DISTINCT FROM OLD.created_at
     OR NEW.created_by IS DISTINCT FROM OLD.created_by THEN
    RAISE EXCEPTION 'box % : code, number, source and creator never change', OLD.code;
  END IF;
  IF OLD.state = 'EMPTY' THEN
    RAISE EXCEPTION 'box % is EMPTY: an empty box is final (its number is never reused)', OLD.code;
  END IF;
  RETURN NEW;
END $$
"""

BOX_LINES_GUARD = """
CREATE FUNCTION box_lines_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'box lines are never deleted (% refused)', TG_OP;
  END IF;
  IF OLD.replaced_at IS NOT NULL
     OR NEW.box_id IS DISTINCT FROM OLD.box_id OR NEW.line_no IS DISTINCT FROM OLD.line_no
     OR NEW.item_id IS DISTINCT FROM OLD.item_id OR NEW.style IS DISTINCT FROM OLD.style
     OR NEW.color IS DISTINCT FROM OLD.color OR NEW.size IS DISTINCT FROM OLD.size OR NEW.qty IS DISTINCT FROM OLD.qty
     OR NEW.created_at IS DISTINCT FROM OLD.created_at OR NEW.created_by IS DISTINCT FROM OLD.created_by THEN
    RAISE EXCEPTION 'box lines are never edited: only marked replaced, once';
  END IF;
  RETURN NEW;
END $$
"""

BOX_EVENTS_APPEND_ONLY = """
CREATE FUNCTION box_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'box_events is append-only (% refused)', TG_OP; END $$
"""


def _user_fk(name, nullable):
    return sa.Column(name, sa.Integer(), sa.ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "boxes",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("code", sa.String(length=11), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=10), server_default="SHELF", nullable=False),
        sa.Column("state", sa.String(length=10), server_default="IN_STOCK", nullable=False),
        sa.Column("location_id", sa.BigInteger(), sa.ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        _user_fk("created_by", False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        _user_fk("updated_by", True),
        sa.UniqueConstraint("code", name="uq_boxes_code"),
        sa.UniqueConstraint("number", name="uq_boxes_number"),
        sa.CheckConstraint("number BETWEEN 10000001 AND 99999999", name="ck_boxes_number"),
        sa.CheckConstraint("code = 'LPN' || lpad(number::text, 8, '0')", name="ck_boxes_code"),
        sa.CheckConstraint("source IN ('SHELF', 'RECEIPT')", name="ck_boxes_source"),
        sa.CheckConstraint("state IN ('IN_STOCK', 'MISSING', 'EMPTY')", name="ck_boxes_state"),
        sa.CheckConstraint("state = 'EMPTY' OR location_id IS NOT NULL", name="ck_boxes_location"),
        sa.CheckConstraint("(updated_at IS NULL) = (updated_by IS NULL)", name="ck_boxes_updated"),
    )
    op.create_index("ix_boxes_location_id", "boxes", ["location_id"])
    op.create_index("ix_boxes_state", "boxes", ["state"])
    op.create_index("ix_boxes_created_by", "boxes", ["created_by"])
    op.create_index("ix_boxes_updated_by", "boxes", ["updated_by"])
    # Numbers come only from this sequence (the app calls nextval). OWNED BY: dropped with the column.
    op.execute("CREATE SEQUENCE box_number_seq AS integer START WITH 10000001 MINVALUE 10000001 MAXVALUE 99999999 "
               "NO CYCLE OWNED BY boxes.number")

    op.create_table(
        "box_lines",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("box_id", sa.BigInteger(), sa.ForeignKey("boxes.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.Integer(), sa.ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("style", sa.String(length=100), nullable=False),
        sa.Column("color", sa.String(length=100), nullable=False),
        sa.Column("size", sa.String(length=50), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        _user_fk("created_by", False),
        sa.Column("replaced_at", sa.DateTime(timezone=True), nullable=True),
        _user_fk("replaced_by", True),
        sa.UniqueConstraint("box_id", "line_no", name="uq_box_lines_box_line"),
        sa.CheckConstraint("qty > 0", name="ck_box_lines_qty"),
        sa.CheckConstraint("line_no >= 1", name="ck_box_lines_line_no"),
        sa.CheckConstraint("(replaced_at IS NULL) = (replaced_by IS NULL)", name="ck_box_lines_replaced"),
        *[sa.CheckConstraint(f"{c} = upper(btrim({c})) AND {c} <> ''", name=f"ck_box_lines_{c}")
          for c in ("style", "color", "size")],
    )
    op.create_index("ix_box_lines_box_id", "box_lines", ["box_id"])
    op.create_index("ix_box_lines_item_id", "box_lines", ["item_id"])
    op.create_index("ix_box_lines_created_by", "box_lines", ["created_by"])
    op.create_index("ix_box_lines_replaced_by", "box_lines", ["replaced_by"])

    op.create_table(
        "box_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("box_id", sa.BigInteger(), sa.ForeignKey("boxes.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("event", sa.String(length=20), nullable=False),
        sa.Column("from_location_id", sa.BigInteger(), sa.ForeignKey("locations.id", ondelete="RESTRICT"),
                  nullable=True),
        sa.Column("to_location_id", sa.BigInteger(), sa.ForeignKey("locations.id", ondelete="RESTRICT"),
                  nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        _user_fk("created_by", False),
        sa.CheckConstraint("event IN (" + ", ".join(f"'{e}'" for e in BOX_EVENTS) + ")", name="ck_box_events_event"),
        sa.CheckConstraint("event <> 'REPRINTED' OR coalesce(btrim(note), '') <> ''", name="ck_box_events_reprint_reason"),
    )
    op.create_index("ix_box_events_box_id", "box_events", ["box_id"])
    op.create_index("ix_box_events_created_by", "box_events", ["created_by"])
    op.create_index("ix_box_events_from_location_id", "box_events", ["from_location_id"])
    op.create_index("ix_box_events_to_location_id", "box_events", ["to_location_id"])

    op.execute(BOXES_GUARD)
    op.execute("CREATE TRIGGER trg_boxes_guard BEFORE UPDATE OR DELETE ON boxes FOR EACH ROW "
               "EXECUTE FUNCTION boxes_guard()")
    op.execute("CREATE TRIGGER trg_boxes_no_truncate BEFORE TRUNCATE ON boxes FOR EACH STATEMENT "
               "EXECUTE FUNCTION boxes_guard()")
    op.execute(BOX_LINES_GUARD)
    op.execute("CREATE TRIGGER trg_box_lines_guard BEFORE UPDATE OR DELETE ON box_lines FOR EACH ROW "
               "EXECUTE FUNCTION box_lines_guard()")
    op.execute("CREATE TRIGGER trg_box_lines_no_truncate BEFORE TRUNCATE ON box_lines FOR EACH STATEMENT "
               "EXECUTE FUNCTION box_lines_guard()")
    op.execute(BOX_EVENTS_APPEND_ONLY)
    op.execute("CREATE TRIGGER trg_box_events_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON box_events "
               "FOR EACH STATEMENT EXECUTE FUNCTION box_events_append_only()")


def downgrade() -> None:
    # Refuse instead of silently dropping boxes that were made in the app.
    n = op.get_bind().execute(sa.text("SELECT count(*) FROM boxes")).scalar()
    if n:
        raise RuntimeError(f"Downgrade 0010 refused: {n} box(es) are recorded and would be lost. Nothing changed.")
    op.drop_table("box_events")   # drops its indexes and trigger too
    op.drop_table("box_lines")
    op.drop_table("boxes")        # drops box_number_seq (OWNED BY boxes.number)
    op.execute("DROP FUNCTION box_events_append_only()")
    op.execute("DROP FUNCTION box_lines_guard()")
    op.execute("DROP FUNCTION boxes_guard()")
