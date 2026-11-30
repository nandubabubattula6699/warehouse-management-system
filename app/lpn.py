"""
LPN box labels (Part 2 receiving, migration 0005). The WMS issues number ranges and prints the labels itself.

  LPN00000001 ... : "LPN" + 8 digits. QR and Code 128 hold the number only (no link).
  PRINTED = printed, not used yet. USED = linked to one box forever (set by receiving). VOID = burned.
The database (trigger lpns_guard) allows only PRINTED -> USED and PRINTED -> VOID and never a delete, so a number can
never be reused. Issuing is serialized (advisory lock): two people issuing at once get different ranges.
"""
import re

from fastapi import HTTPException
from sqlalchemy import func, text
from sqlalchemy.orm import Session

MAX_BATCH = 1000
LPN_RE = re.compile(r"^LPN[0-9]{8}$")
LPN_CODE_CHECK = "code ~ '^LPN[0-9]{8}$' AND code = 'LPN' || lpad(number::text, 8, '0')"
LPN_STATUS_CHECK = "status IN ('PRINTED', 'USED', 'VOID')"
LPN_VOID_CHECK = ("(status = 'VOID') = (voided_at IS NOT NULL) AND (voided_at IS NULL) = (voided_by IS NULL) "
                  "AND (voided_at IS NULL) = (coalesce(btrim(void_reason), '') = '')")
LPN_GUARD_FUNCTION = """
CREATE FUNCTION lpns_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
    RAISE EXCEPTION 'LPN numbers are never deleted (% refused)', TG_OP;
  END IF;
  IF NEW.code <> OLD.code OR NEW.number <> OLD.number OR NEW.batch_id <> OLD.batch_id THEN
    RAISE EXCEPTION 'LPN % : code, number and batch never change', OLD.code;
  END IF;
  IF OLD.status = 'USED' AND NEW.status = 'PRINTED' THEN
    -- only when its box was removed from an open receipt (that box stays recorded as removed)
    IF to_regclass('public.receipt_boxes') IS NULL
       OR EXISTS (SELECT 1 FROM receipt_boxes WHERE lpn_id = OLD.id AND removed_at IS NULL)
       OR NOT EXISTS (SELECT 1 FROM receipt_boxes WHERE lpn_id = OLD.id AND removed_at IS NOT NULL) THEN
      RAISE EXCEPTION 'LPN % can only go back to printed after its box was removed', OLD.code;
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status <> 'PRINTED' THEN
    RAISE EXCEPTION 'LPN % is % and can never change again', OLD.code, OLD.status;
  END IF;
  IF NEW.status NOT IN ('PRINTED', 'USED', 'VOID') THEN
    RAISE EXCEPTION 'LPN %: status % not allowed', OLD.code, NEW.status;
  END IF;
  RETURN NEW;
END $$
"""
ISSUE_LOCK = "lpn_issue"
REPRINTS_APPEND_ONLY = (
    "CREATE FUNCTION lpn_reprints_append_only() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "BEGIN RAISE EXCEPTION 'lpn_reprints is append-only (% refused)', TG_OP; END $$"
)
MAX_REPRINT = 100


def lpn_code(number: int) -> str:
    return f"LPN{number:08d}"


def normalize_lpn(raw: str) -> str:
    """Scanned (QR / Code 128 / camera) or typed value -> LPN code. Accepts a link or path ending with the code too."""
    return (raw or "").strip().rstrip("/").rsplit("/", 1)[-1].strip().upper()


def issue_range(db: Session, count: int, user_id: int):
    """Caller commits. Creates the next `count` numbers as PRINTED in one batch."""
    from app.models import Lpn, LpnLabelBatch
    if not 1 <= count <= MAX_BATCH:
        raise HTTPException(status_code=400, detail=f"Issue between 1 and {MAX_BATCH} labels at a time.")
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": ISSUE_LOCK})
    first = (db.query(func.max(Lpn.number)).scalar() or 0) + 1
    last = first + count - 1
    if last > 99_999_999:
        raise HTTPException(status_code=409, detail="The LPN number range is exhausted.")
    batch = LpnLabelBatch(first_no=first, last_no=last, created_by=user_id)
    db.add(batch)
    db.flush()
    db.add_all([Lpn(code=lpn_code(n), number=n, batch_id=batch.id) for n in range(first, last + 1)])
    db.flush()
    return batch


def get_usable_lpn(db: Session, raw: str, for_update: bool = False):
    """The LPN for a scan, if it can still be put on a box. Unknown, used or void numbers are refused (404 / 409)."""
    from app.models import Lpn
    code = normalize_lpn(raw)
    if not LPN_RE.match(code):
        raise HTTPException(status_code=400, detail=f"'{code}' is not an LPN number (LPN + 8 digits).")
    q = db.query(Lpn).filter(Lpn.code == code)
    lpn = q.with_for_update().first() if for_update else q.first()
    if not lpn:
        raise HTTPException(status_code=404, detail=f"{code} was never issued by the WMS. Use a label from a printed batch.")
    if lpn.status != "PRINTED":
        raise HTTPException(status_code=409, detail=f"{code} is already {lpn.status.lower()} and cannot be used again.")
    return lpn


def void_lpn(db: Session, raw: str, reason: str, user_id: int):
    """Caller commits. Burn a printed, never-used number (lost / damaged label). Reason, who and when are stored."""
    reason = (reason or "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="Write why the label is voided (e.g. damaged, lost).")
    lpn = get_usable_lpn(db, raw, for_update=True)   # unknown 404, used / void 409
    lpn.status = "VOID"
    lpn.void_reason = reason[:500]
    lpn.voided_at = func.now()
    lpn.voided_by = user_id
    db.flush()
    return lpn


def print_batch_once(db: Session, batch_id: int, user_id: int):
    """Caller commits. A batch PDF is handed out once (who / when recorded); a second request is refused (409)."""
    from app.models import Lpn, LpnLabelBatch, WarehouseUser
    batch = db.query(LpnLabelBatch).filter(LpnLabelBatch.id == batch_id).with_for_update().first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found.")
    if batch.printed_at is not None:
        who = db.get(WarehouseUser, batch.printed_by)
        raise HTTPException(status_code=409, detail=(
            f"This batch was already printed by {who.full_name if who else 'someone'} at {batch.printed_at:%Y-%m-%d %H:%M}. "
            "To replace a lost or damaged label, reprint that number (with a reason)."))
    codes = [c for (c,) in db.query(Lpn.code).filter(Lpn.batch_id == batch_id).order_by(Lpn.number)]
    batch.printed_at = func.now()
    batch.printed_by = user_id
    db.flush()
    return codes


def reprint(db: Session, raw_codes, reason: str, user_id: int) -> list:
    """Caller commits. Reprint specific numbers: each must be PRINTED (never used, not void) and from a batch that was
    already printed once. Every number gets a row in lpn_reprints (who, when, why). All or nothing."""
    from app.models import LpnLabelBatch, LpnReprint
    reason = (reason or "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="Write why the label is reprinted (e.g. label damaged).")
    codes = []
    for raw in raw_codes or []:
        code = normalize_lpn(raw)
        if code and code not in codes:
            codes.append(code)
    if not codes:
        raise HTTPException(status_code=400, detail="Enter the LPN number(s) to reprint.")
    if len(codes) > MAX_REPRINT:
        raise HTTPException(status_code=400, detail=f"Reprint at most {MAX_REPRINT} numbers at a time.")
    lpns = []
    for code in codes:
        lpn = get_usable_lpn(db, code, for_update=True)   # 400 not an LPN, 404 unknown, 409 used / void
        batch = db.get(LpnLabelBatch, lpn.batch_id)
        if batch.printed_at is None:
            raise HTTPException(status_code=409, detail=f"{code}: its batch was never printed. Print the batch first.")
        lpns.append(lpn)
    db.add_all([LpnReprint(lpn_id=lpn.id, reason=reason[:500], reprinted_by=user_id) for lpn in lpns])
    db.flush()
    return [lpn.code for lpn in lpns]
