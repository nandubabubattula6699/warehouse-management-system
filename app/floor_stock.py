"""
Floor app F4 (floor workers: STAFF, MANAGER, ADMIN). Plan: docs/plans/floor-app.md.

Take out (no limit): IN_STOCK boxes, whole or "some pcs" of one or more lines. Reason required: Picked for order
  (order # required) / Damaged / Return to vendor / Correction. Each piece leaves its stock row with a STOCK_OUT
  movement (never below 0: refused if the row has fewer pieces than the box says); a row left at 0 pcs is hidden with
  a DEACTIVATE movement (history kept). A whole box becomes EMPTY (event EMPTIED); some pcs: the box lines are replaced
  by what is left (event CONTENTS_CHANGED). Lines are never deleted (marked replaced). One transaction, all or nothing.
  More than REVIEW_LIMIT pcs for Damaged / Return to vendor / Correction -> a TAKE_OUT review flag per spot (never blocks).
Recount (blind): app/box_stock.py Count, applied by the worker whatever the difference; when the line differences at the
  spot add up to more than REVIEW_LIMIT pcs (either way) a RECOUNT review flag is recorded.
Move: app/box_stock.py plan_move / apply_move, unchanged rules.
Review flags (migration 0012): shown on the office Dashboard until a manager or admin marks them "Reviewed". Never
  deleted; the database lets only "reviewed" (who, when, note) be set, once.

Locks, in the same order as Map / Count / Move (spot, then boxes, then rows) so they never deadlock each other.
Allbirds (Part 1) stock is refused everywhere.
"""
import hashlib
import json
from collections import defaultdict

from fastapi import HTTPException
from sqlalchemy import func

from app.boxes import BOX_CODE_RE, _user_names, current_lines, normalize_box_code
from app.location_engine import classify_brand_and_part
from app.models import Box, BoxEvent, BoxLine, InventoryItem, Location, ReviewFlag, StockMovement

REVIEW_LIMIT = 10
MAX_TAKE_BOXES = 200
TAKE_OUT_REASONS = {"PICKED": "Picked for order", "DAMAGED": "Damaged", "RTV": "Return to vendor",
                    "CORRECTION": "Correction"}
FLAGGED_REASONS = ("DAMAGED", "RTV", "CORRECTION")
NOT_IN_STOCK = {
    "WAITING": "waiting to be mapped (not in stock yet). Map it first.",
    "BLANK": "a blank label: nothing is recorded in it.",
    "MISSING": "MISSING (not found at the last count). Recount the spot where it is first.",
    "EMPTY": "already EMPTY.",
    "VOID": "a voided label.",
}


def _name(ln) -> str:
    return f"{ln.style} {ln.color} {ln.size}"


# ================================================================================================= take out
def _reason_parts(reason, order):
    key = str(reason or "").strip().upper()
    if key not in TAKE_OUT_REASONS:
        raise HTTPException(status_code=400, detail="Choose a reason: " + " / ".join(TAKE_OUT_REASONS.values()) +
                            ". Nothing was changed.")
    order = " ".join(str(order or "").split())
    if len(order) > 50:
        raise HTTPException(status_code=400, detail="The order # is too long (50 characters at most). Nothing was "
                                                    "changed.")
    if key == "PICKED" and not order:
        raise HTTPException(status_code=400, detail="Picked for order needs the order #. Nothing was changed.")
    return key, order


def _parse_items(items):
    """[{code, lines: None | [{line_no, qty}]}] -> [(code, partial or None, errors)]."""
    out = []
    for raw in items:
        raw = raw if isinstance(raw, dict) else {}
        code = normalize_box_code(str(raw.get("code") or ""))
        partial, errors = None, []
        if raw.get("lines") is not None:
            partial = {}
            for p in raw.get("lines") or []:
                try:
                    line_no, qty = int(p.get("line_no")), p.get("qty")
                    if isinstance(qty, bool) or isinstance(qty, float) and qty != int(qty):
                        raise ValueError
                    qty = int(qty)
                except (TypeError, ValueError, AttributeError):
                    errors.append("Some pcs: each line needs a whole number of pcs.")
                    continue
                if line_no in partial:
                    errors.append("Some pcs: a line is listed twice.")
                elif qty < 0:
                    errors.append("Some pcs: pcs cannot be below 0.")
                elif qty:
                    partial[line_no] = qty
            if not partial and not errors:
                errors.append("Some pcs: enter the pcs to take out of at least one line.")
        out.append((code, partial, errors))
    return out


def _plan_take_out(db, items, reason, order, for_update=False) -> dict:
    key, order = _reason_parts(reason, order)
    items = list(items or [])
    if not items:
        raise HTTPException(status_code=400, detail="Scan at least one box. Nothing was changed.")
    if len(items) > MAX_TAKE_BOXES:
        raise HTTPException(status_code=400, detail=f"At most {MAX_TAKE_BOXES} boxes at a time. Nothing was changed.")
    parsed = _parse_items(items)
    codes = [c for c, _, _ in parsed if BOX_CODE_RE.match(c)]
    if for_update:   # the spots first (as Map / Count / Move do), then the boxes, then the rows
        spot_ids = sorted({b.location_id for b in db.query(Box).filter(Box.code.in_(codes)) if b.location_id})
        if spot_ids:
            db.query(Location).filter(Location.id.in_(spot_ids)).order_by(Location.id).with_for_update().all()
    q = db.query(Box).filter(Box.code.in_(codes)).order_by(Box.id)
    boxes = {b.code: b for b in (q.with_for_update() if for_update else q)}
    lines = current_lines(db, [b.id for b in boxes.values()])
    item_ids = {ln.item_id for ls in lines.values() for ln in ls if ln.item_id}
    rq = db.query(InventoryItem).filter(InventoryItem.id.in_(item_ids)).order_by(InventoryItem.id)
    rows = {r.id: r for r in (rq.with_for_update() if for_update else rq)} if item_ids else {}
    spots = {x.id: x.code for x in db.query(Location).filter(
        Location.id.in_({b.location_id for b in boxes.values() if b.location_id}))}

    entries, seen, taken = [], set(), defaultdict(int)
    for code, partial, errors in parsed:
        box = boxes.get(code)
        e = {"code": code, "box": box, "spot": None, "takes": [], "whole": False, "errors": list(errors)}
        entries.append(e)
        if not BOX_CODE_RE.match(code):
            e["errors"].append(f"'{code[:40]}' is not a box number (LPN + 8 digits).")
            continue
        if code in seen:
            e["errors"].append("Scanned twice: each box once.")
            continue
        seen.add(code)
        if box is None:
            e["errors"].append("Unknown box number.")
            continue
        if box.state != "IN_STOCK":
            e["errors"].append(f"This box is {NOT_IN_STOCK.get(box.state, box.state)}")
            continue
        e["spot"] = spots.get(box.location_id)
        ls = lines.get(box.id, [])
        if not ls:
            e["errors"].append("No contents are recorded in this box.")
            continue
        if e["errors"]:
            continue
        by_no = {ln.line_no: ln for ln in ls}
        if partial is None:
            e["takes"] = [(ln, ln.qty) for ln in ls]
        else:
            for line_no, qty in partial.items():
                ln = by_no.get(line_no)
                if ln is None:
                    e["errors"].append("Some pcs: a line is not in this box any more. Scan it again.")
                elif qty > ln.qty:
                    e["errors"].append(f"{_name(ln)}: only {ln.qty} pcs are in this box (asked {qty}).")
                else:
                    e["takes"].append((ln, qty))
        e["whole"] = not e["errors"] and sum(q for _, q in e["takes"]) == sum(ln.qty for ln in ls)
        for ln, qty in e["takes"]:
            row = rows.get(ln.item_id)
            if row is None or not row.is_active:
                e["errors"].append(f"{_name(ln)}: its stock row is no longer active. Recount {e['spot']} first.")
            elif row.warehouse_part != "PART_2" or classify_brand_and_part(row.style, row_pos="1")[1] == "ALLBIRDS":
                e["errors"].append(f"{_name(ln)}: Allbirds stock (Part 1) is not changed here.")
            else:
                taken[row.id] += qty
    for e in entries:
        for ln, _ in e["takes"]:
            row = rows.get(ln.item_id)
            if row is not None and taken[row.id] > row.quantity and not e["errors"]:
                e["errors"].append(f"{_name(ln)}: the stock row at {e['spot']} has only {row.quantity} pcs but the "
                                   f"box(es) say {taken[row.id]}. Recount {e['spot']} first.")
    ok = [e for e in entries if not e["errors"]]
    total = sum(q for e in ok for _, q in e["takes"])
    errors = sum(1 for e in entries if e["errors"])
    pub = [{"code": e["code"], "spot": e["spot"], "whole": e["whole"], "pieces": sum(q for _, q in e["takes"]),
            "lines": [{"line_no": ln.line_no, "style": ln.style, "color": ln.color, "size": ln.size, "qty": q,
                       "in_box": ln.qty} for ln, q in e["takes"]],
            "errors": e["errors"]} for e in entries]
    snap = [[[b.id, b.state, b.location_id] for b in sorted(boxes.values(), key=lambda b: b.id)],
            [[b, [[ln.id, ln.item_id, ln.qty] for ln in ls]] for b, ls in sorted(lines.items())],
            [[r.id, r.quantity, r.is_active] for _, r in sorted(rows.items())], pub, key, order]
    plan_hash = hashlib.sha256(json.dumps(snap, sort_keys=True, default=str).encode()).hexdigest()
    return {"boxes": pub, "box_count": len(ok), "pieces": total, "errors": errors, "reason": key,
            "reason_text": TAKE_OUT_REASONS[key], "order": order or None,
            "needs_review": key in FLAGGED_REASONS and total > REVIEW_LIMIT,
            "can_apply": bool(entries) and not errors and total > 0, "plan_hash": plan_hash,
            "_entries": ok, "_rows": rows}


def plan_take_out(db, items, reason, order) -> dict:
    return {k: v for k, v in _plan_take_out(db, items, reason, order).items() if not k.startswith("_")}


def apply_take_out(db, items, reason, order, plan_hash, actor, user_id) -> dict:
    """Caller commits. Exactly the previewed take out, all or nothing."""
    plan = _plan_take_out(db, items, reason, order, for_update=True)
    if plan["plan_hash"] != plan_hash:
        raise HTTPException(status_code=409, detail="These boxes or their stock changed since your preview. Check "
                                                    "again. Nothing was changed.")
    if not plan["can_apply"]:
        raise HTTPException(status_code=409, detail="The take out has boxes to fix. Nothing was changed.")
    label = plan["reason_text"] + (f", order {plan['order']}" if plan["order"] else "")
    rows = plan["_rows"]
    before = {r.id: r.quantity for r in rows.values()}
    now = func.now()
    for e in plan["_entries"]:
        box = e["box"]
        for ln, qty in e["takes"]:
            row = rows[ln.item_id]
            row.quantity = row.quantity - qty
            db.add(StockMovement(item_id=row.id, style=row.style, change_amount=-qty, quantity_after=row.quantity,
                                 movement_type="STOCK_OUT", reason=f"Take out {e['spot']}: {label}, box {box.code}"[:255],
                                 staff_name=actor))
        current = current_lines(db, [box.id])[box.id]
        took = {ln.id: q for ln, q in e["takes"]}
        for ln in current:                                   # never edited or deleted: marked replaced
            ln.replaced_at, ln.replaced_by = now, user_id
        db.flush()
        pcs = sum(took.values())
        what = ", ".join(f"{ln.style} {ln.color} {ln.size} {q}" for ln, q in e["takes"])
        if e["whole"]:
            box.state = "EMPTY"
            event, note = "EMPTIED", f"Taken out ({pcs} pcs): {label}. {what}"
        else:
            last = db.query(func.max(BoxLine.line_no)).filter(BoxLine.box_id == box.id).scalar() or 0
            n = last
            for ln in current:
                left = ln.qty - took.get(ln.id, 0)
                if left > 0:
                    n += 1
                    db.add(BoxLine(box_id=box.id, line_no=n, item_id=ln.item_id, style=ln.style, color=ln.color,
                                   size=ln.size, qty=left, created_by=user_id))
            event, note = "CONTENTS_CHANGED", f"Some pcs taken out ({pcs} pcs): {label}. {what}"
        box.updated_at, box.updated_by = now, user_id
        db.add(BoxEvent(box_id=box.id, event=event, from_location_id=box.location_id, created_by=user_id,
                        note=note[:500]))
    for row in rows.values():
        if row.is_active and row.quantity == 0 and row.quantity != before[row.id]:
            row.is_active = False
            db.add(StockMovement(item_id=row.id, style=row.style, change_amount=0, quantity_after=0,
                                 movement_type="DEACTIVATE", staff_name=actor,
                                 reason=f"Take out: 0 pcs left (row hidden, history kept), {label}"[:255]))
    db.flush()
    flags = []
    if plan["needs_review"]:
        per_spot = defaultdict(list)
        for e in plan["_entries"]:
            for ln, qty in e["takes"]:
                per_spot[e["box"].location_id].append((e["box"].code, ln, qty))
        for loc_id, takes in sorted(per_spot.items()):
            row_ids = sorted({ln.item_id for _, ln, _ in takes})
            flag = ReviewFlag(kind="TAKE_OUT", location_id=loc_id, created_by=user_id,
                              expected_pcs=sum(before[i] for i in row_ids),
                              counted_pcs=sum(rows[i].quantity for i in row_ids),
                              lines=[{"box": code, "style": ln.style, "color": ln.color, "size": ln.size, "qty": qty,
                                      "reason": plan["reason_text"], "order": plan["order"]}
                                     for code, ln, qty in takes])
            db.add(flag)
            flags.append(flag)
        db.flush()
    return {"boxes": plan["box_count"], "pieces": plan["pieces"], "reason": plan["reason_text"],
            "order": plan["order"], "emptied": [e["code"] for e in plan["_entries"] if e["whole"]],
            "changed": [e["code"] for e in plan["_entries"] if not e["whole"]], "review_flags": len(flags)}


# ================================================================================================= recount
def recount_difference(plan) -> int:
    """The sum of the line differences at the spot, either way (a +15 and a -15 make 30)."""
    return sum(abs(x["diff"]) for x in plan["lines"] if x["diff"] is not None and not x["errors"])


def blind_preview(plan) -> dict:
    """What the floor sees before "Spot done": only what to fix. No expected numbers (the count stays blind)."""
    return {"plan_hash": plan["plan_hash"], "ok": plan["ok"], "problems": plan["problems"],
            "changes": plan["changes"], "confirm_only": plan["confirm_only"], "errors": plan["errors"],
            "lines": [{"item_id": x["item_id"], "style": x["style"], "color": x["color"], "size": x["size"],
                       "errors": x["errors"]} for x in plan["lines"] if x["errors"]],
            "boxes": [{"code": b["code"], "action": b["action"], "errors": b["errors"]} for b in plan["boxes"]],
            "not_scanned": len(plan["not_scanned"])}


def recount_flag(db, user_id):
    """after-hook for apply_count: a RECOUNT review flag when the differences add up to more than REVIEW_LIMIT."""
    def after(loc, plan):
        diff = recount_difference(plan)
        out = {"difference": diff, "review_flag": False}
        if diff > REVIEW_LIMIT:
            lines = [{"style": x["style"], "color": x["color"], "size": x["size"],
                      "expected": x["before"] + x["boxes_in"], "counted": x["counted"], "diff": x["diff"]}
                     for x in plan["lines"] if x["diff"]]
            lines += [{"box": b["code"], "missing": True, "pieces": b["pieces"]} for b in plan["not_scanned"]]
            db.add(ReviewFlag(kind="RECOUNT", location_id=loc.id, created_by=user_id,
                              expected_pcs=sum(x["before"] + x["boxes_in"] for x in plan["lines"]),
                              counted_pcs=sum(x["counted"] or 0 for x in plan["lines"]), lines=lines))
            db.flush()
            out["review_flag"] = True
        return out
    return after


# ================================================================================================= review flags
def flag_view(f: ReviewFlag, names: dict, spots: dict) -> dict:
    if f.kind == "RECOUNT":
        diff = sum(abs(x.get("diff") or 0) for x in f.lines)
    else:
        diff = f.expected_pcs - f.counted_pcs
    return {"id": f.id, "kind": f.kind, "spot": spots.get(f.location_id),
            "by": names.get(f.created_by), "at": f.created_at.isoformat() if f.created_at else None,
            "expected": f.expected_pcs, "counted": f.counted_pcs, "difference": diff, "lines": f.lines,
            "reviewed_by": names.get(f.reviewed_by), "reviewed_at": f.reviewed_at.isoformat() if f.reviewed_at else None,
            "review_note": f.review_note}


def open_flags(db, limit: int = 200) -> dict:
    q = db.query(ReviewFlag).filter(ReviewFlag.reviewed_at.is_(None))
    total = q.count()
    flags = q.order_by(ReviewFlag.created_at.desc(), ReviewFlag.id.desc()).limit(limit).all()
    names = _user_names(db, [f.created_by for f in flags])
    spots = {x.id: x.code for x in db.query(Location).filter(Location.id.in_({f.location_id for f in flags}))}
    return {"count": total, "flags": [flag_view(f, names, spots) for f in flags]}


def mark_reviewed(db, flag_id: int, note: str, user_id: int) -> dict:
    """Caller commits. Once only (the database refuses a second time too)."""
    f = db.query(ReviewFlag).filter(ReviewFlag.id == flag_id).with_for_update().first()
    if not f:
        raise HTTPException(status_code=404, detail="Review flag not found.")
    if f.reviewed_at is not None:
        raise HTTPException(status_code=409, detail="This flag was already marked reviewed.")
    f.reviewed_at, f.reviewed_by = func.now(), user_id
    f.review_note = " ".join(str(note or "").split())[:500] or None
    db.flush()
    db.refresh(f)
    names = _user_names(db, [f.created_by, f.reviewed_by])
    return flag_view(f, names, {f.location_id: db.get(Location, f.location_id).code})

