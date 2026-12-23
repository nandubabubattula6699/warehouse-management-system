"""Blank box labels (floor app F1): states BLANK / WAITING / VOID, source PREPRINT, events BLANK_CREATED / FILLED /
VOIDED. Add-only: no existing row changes.

A blank label is printed before the box is filled. Its box row is created at print time:
  BLANK    printed, nothing recorded in it, no spot (source PREPRINT, and only PREPRINT boxes start BLANK)
  WAITING  filled (Add box, F3), not on a shelf yet: no spot, and NOT in stock (its pieces become stock with a STOCK_IN
           movement only when it is mapped). Must have at least one current line (checked at commit).
  VOID     a spoiled or lost blank label, with a reason (event VOIDED). Final, like EMPTY: the number is never reused.

Database guard (the only paths allowed):
  new box      -> BLANK (source PREPRINT) or IN_STOCK (labelled at a spot, as before)
  BLANK        -> WAITING (filled) or VOID
  WAITING      -> IN_STOCK (mapped)
  IN_STOCK / MISSING / EMPTY: unchanged rules from 0010. EMPTY and VOID are final. Nothing goes back to BLANK.
  Lines can be added only to an IN_STOCK, MISSING or WAITING box (never to BLANK, VOID or EMPTY).

Constraints and functions are replaced in place; every statement is written out here (not imported from app code), so
this file never changes once released. Downgrade refuses while anything uses the new states, source or events, and then
puts back 0010's rules exactly.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-22
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0011'
down_revision: Union[str, None] = '0010'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EVENTS_0010 = ("LABELLED", "LABEL_PRINTED", "REPRINTED", "MAPPED", "MOVED", "COUNTED", "FOUND", "MISSING",
               "CONTENTS_CHANGED", "EMPTIED")
EVENTS_0011 = EVENTS_0010 + ("BLANK_CREATED", "FILLED", "VOIDED")


def _in(values):
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


BOXES_GUARD_0011 = """
CREATE OR REPLACE FUNCTION boxes_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'boxes are never deleted (% refused)', TG_OP;
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.state NOT IN ('BLANK', 'IN_STOCK') THEN
      RAISE EXCEPTION 'box % : a new box starts BLANK (pre-printed label) or IN_STOCK (labelled at a spot), not %',
        NEW.code, NEW.state;
    END IF;
    IF (NEW.state = 'BLANK') <> (NEW.source = 'PREPRINT') THEN
      RAISE EXCEPTION 'box % : a blank label box has source PREPRINT, and only a blank label box has it', NEW.code;
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.code IS DISTINCT FROM OLD.code OR NEW.number IS DISTINCT FROM OLD.number
     OR NEW.source IS DISTINCT FROM OLD.source OR NEW.created_at IS DISTINCT FROM OLD.created_at
     OR NEW.created_by IS DISTINCT FROM OLD.created_by THEN
    RAISE EXCEPTION 'box % : code, number, source and creator never change', OLD.code;
  END IF;
  IF OLD.state = 'EMPTY' THEN
    RAISE EXCEPTION 'box % is EMPTY: an empty box is final (its number is never reused)', OLD.code;
  END IF;
  IF OLD.state = 'VOID' THEN
    RAISE EXCEPTION 'box % is VOID: a voided label is final (its number is never reused)', OLD.code;
  END IF;
  IF NEW.state IS DISTINCT FROM OLD.state THEN
    IF OLD.state = 'BLANK' AND NEW.state NOT IN ('WAITING', 'VOID') THEN
      RAISE EXCEPTION 'box % is BLANK: it can only be filled (WAITING) or voided, not %', OLD.code, NEW.state;
    END IF;
    IF OLD.state = 'WAITING' AND NEW.state <> 'IN_STOCK' THEN
      RAISE EXCEPTION 'box % is WAITING: it can only be mapped to a spot (IN_STOCK), not %', OLD.code, NEW.state;
    END IF;
    IF NEW.state IN ('BLANK', 'WAITING', 'VOID') AND OLD.state <> 'BLANK' THEN
      RAISE EXCEPTION 'box % : only a BLANK box can become %', OLD.code, NEW.state;
    END IF;
  END IF;
  RETURN NEW;
END $$
"""

BOXES_GUARD_0010 = """
CREATE OR REPLACE FUNCTION boxes_guard() RETURNS trigger LANGUAGE plpgsql AS $$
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

BOX_LINES_INSERT_GUARD = """
CREATE FUNCTION box_lines_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE s text;
BEGIN
  SELECT state INTO s FROM boxes WHERE id = NEW.box_id;
  IF s IS NULL OR s NOT IN ('IN_STOCK', 'MISSING', 'WAITING') THEN
    RAISE EXCEPTION 'box lines can only be added to a box that is IN_STOCK, MISSING or WAITING (this box is %)', s;
  END IF;
  RETURN NEW;
END $$
"""

BOXES_WAITING_HAS_LINES = """
CREATE FUNCTION boxes_waiting_has_lines() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (SELECT state FROM boxes WHERE id = NEW.id) = 'WAITING'
     AND NOT EXISTS (SELECT 1 FROM box_lines WHERE box_id = NEW.id AND replaced_at IS NULL) THEN
    RAISE EXCEPTION 'box % is WAITING but has no lines: a filled box must say what is in it', NEW.code;
  END IF;
  RETURN NULL;
END $$
"""

LOCATION_0010 = "state = 'EMPTY' OR location_id IS NOT NULL"
LOCATION_0011 = ("(state IN ('IN_STOCK', 'MISSING') AND location_id IS NOT NULL) OR state = 'EMPTY' "
                 "OR (state IN ('BLANK', 'WAITING', 'VOID') AND location_id IS NULL)")


def _replace_check(table, name, sql):
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, sql)


def upgrade() -> None:
    _replace_check("boxes", "ck_boxes_state", "state IN ('IN_STOCK', 'MISSING', 'EMPTY', 'BLANK', 'WAITING', 'VOID')")
    _replace_check("boxes", "ck_boxes_source", "source IN ('SHELF', 'RECEIPT', 'PREPRINT')")
    _replace_check("boxes", "ck_boxes_location", LOCATION_0011)
    _replace_check("box_events", "ck_box_events_event", "event IN " + _in(EVENTS_0011))
    op.create_check_constraint("ck_box_events_void_reason", "box_events",
                               "event <> 'VOIDED' OR coalesce(btrim(note), '') <> ''")

    op.execute(BOXES_GUARD_0011)
    op.execute("CREATE TRIGGER trg_boxes_insert_guard BEFORE INSERT ON boxes FOR EACH ROW "
               "EXECUTE FUNCTION boxes_guard()")
    op.execute(BOX_LINES_INSERT_GUARD)
    op.execute("CREATE TRIGGER trg_box_lines_insert_guard BEFORE INSERT ON box_lines FOR EACH ROW "
               "EXECUTE FUNCTION box_lines_insert_guard()")
    op.execute(BOXES_WAITING_HAS_LINES)
    op.execute("CREATE CONSTRAINT TRIGGER trg_boxes_waiting_has_lines AFTER INSERT OR UPDATE ON boxes "
               "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION boxes_waiting_has_lines()")


def downgrade() -> None:
    conn = op.get_bind()
    boxes = conn.execute(sa.text("SELECT count(*) FROM boxes WHERE state IN ('BLANK', 'WAITING', 'VOID') "
                                 "OR source = 'PREPRINT'")).scalar()
    events = conn.execute(sa.text("SELECT count(*) FROM box_events WHERE event IN ('BLANK_CREATED', 'FILLED', "
                                  "'VOIDED')")).scalar()
    if boxes or events:
        raise RuntimeError(f"Downgrade 0011 refused: {boxes} blank-label box(es) and {events} blank-label event(s) "
                           "are recorded and would break 0010's rules. Nothing changed.")
    op.execute("DROP TRIGGER trg_boxes_waiting_has_lines ON boxes")
    op.execute("DROP FUNCTION boxes_waiting_has_lines()")
    op.execute("DROP TRIGGER trg_box_lines_insert_guard ON box_lines")
    op.execute("DROP FUNCTION box_lines_insert_guard()")
    op.execute("DROP TRIGGER trg_boxes_insert_guard ON boxes")
    op.execute(BOXES_GUARD_0010)

    op.drop_constraint("ck_box_events_void_reason", "box_events", type_="check")
    _replace_check("box_events", "ck_box_events_event", "event IN " + _in(EVENTS_0010))
    _replace_check("boxes", "ck_boxes_location", LOCATION_0010)
    _replace_check("boxes", "ck_boxes_source", "source IN ('SHELF', 'RECEIPT')")
    _replace_check("boxes", "ck_boxes_state", "state IN ('IN_STOCK', 'MISSING', 'EMPTY')")
