"""
Boxes (LPN), migration 0010: one physical carton = one number "LPN" + 8 digits (LPN10000001 ...), printed as Code 128.

This file (PR C) covers:
  - Label boxes (ADMIN or MANAGER): scan a Part 2 storage spot, build boxes from the stock rows already there
    ("whole row = one box", "split by pcs/box", or a mixed box), preview, apply. Labelling moves NO stock and writes
    no stock movement: the pieces are already on the shelf. Each box gets a LABELLED event with the user.
  - Print labels: the first print is LABEL_PRINTED; any later print is a REPRINT and needs a reason.
  - Lookup by box number (any logged-in user, read only).
  - Blank labels (floor app F1, migration 0011, ADMIN or MANAGER): create 1-1000 BLANK boxes (no spot, nothing in them,
    source PREPRINT) with a BLANK_CREATED event each, then print them like any box label. Spoiled or lost blank labels
    are VOIDED with a reason (final).
  - Add box (floor app F3, any floor worker): scan 1 or many BLANK boxes, type what is in them (the same contents for
    every box) -> each WAITING with identical lines and its own FILLED event (who / when / what), one transaction. No stock movement: a WAITING box has no spot and is not stock yet; its pieces
    become stock (STOCK_IN) when it is mapped (app/box_stock.py, Floor Map).

Rules: Part 2 storage spots only (no special spots, no deactivated spots), Allbirds styles refused, nothing deleted.
The stock rows stay the true quantities. At a spot, the pieces in IN_STOCK boxes can never be more than the row has:
labelling refuses that. If another screen later lowers a row below what its boxes hold, Lookup shows the box as
"check" (nothing is guessed or changed automatically).
"""
import re

from fastapi import HTTPException
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.location_engine import classify_brand_and_part
from app.location_labels import describe, normalize_scan
from app.models import Box, BoxEvent, BoxLine, InventoryItem, Location, WarehouseUser
from app.stock_scan import MAX_QTY, _int, _plan_hash, find_location, location_coords, rows_at

BOX_CODE_RE = re.compile(r"^LPN[0-9]{8}$")
MAX_BOXES = 100            # boxes per apply
MAX_BOX_LINES = 50         # lines per box
MAX_PRINT = 1000           # labels per print
MAX_BLANK = 1000           # blank labels per batch
EVENTS_SHOWN = 10


def normalize_box_code(raw: str) -> str:
    """Scanned or typed text -> box code (a link ending with the code works too)."""
    return normalize_scan(raw)


def is_box_code(raw: str) -> bool:
    return bool(BOX_CODE_RE.match(normalize_box_code(raw)))


def _clean(v, default):
    return ((v or "").strip() or default).upper()


def _line_key(row: InventoryItem):
    """Box line text from a stock row: upper case, trimmed, empty color = STANDARD, empty size = OS."""
    return _clean(row.style, ""), _clean(row.color, "STANDARD"), _clean(row.size, "OS")


def current_lines(db: Session, box_ids) -> dict:
    """box_id -> its current (not replaced) lines, in line order."""
    out = {b: [] for b in box_ids}
    if not out:
        return out
    for ln in (db.query(BoxLine).filter(BoxLine.box_id.in_(list(out)), BoxLine.replaced_at.is_(None))
               .order_by(BoxLine.box_id, BoxLine.line_no)):
        out[ln.box_id].append(ln)
    return out


def boxed_by_item(db: Session, item_ids) -> dict:
    """item_id -> pieces held by IN_STOCK boxes (current lines)."""
    ids = list(item_ids)
    if not ids:
        return {}
    q = (db.query(BoxLine.item_id, func.sum(BoxLine.qty))
         .join(Box, Box.id == BoxLine.box_id)
         .filter(BoxLine.item_id.in_(ids), BoxLine.replaced_at.is_(None), Box.state == "IN_STOCK")
         .group_by(BoxLine.item_id))
    return {item_id: int(n) for item_id, n in q}


# ------------------------------------------------------------------------------------------------- views
def _size_rank(size: str):
    order = ["XXXS", "XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "XXXL", "3XL", "4XL", "5XL"]
    s = (size or "").upper()
    if s in order:
        return (0, order.index(s), s)
    try:
        return (1, float(s), s)
    except ValueError:
        return (2, 0, s)


def contents_summary(lines) -> dict:
    """What the label and lookups show: one style + color -> that; otherwise MIXED. Sizes in size order."""
    styles = sorted({ln["style"] for ln in lines})
    colors = sorted({ln["color"] for ln in lines})
    mixed = len(styles) > 1 or len(colors) > 1
    total = sum(ln["qty"] for ln in lines)
    if mixed:
        parts = [f"{ln['style']} {ln['color']} {ln['size']} {ln['qty']}" for ln in lines]
    else:
        per = {}
        for ln in lines:
            per[ln["size"]] = per.get(ln["size"], 0) + ln["qty"]
        parts = [f"{s} {per[s]}" for s in sorted(per, key=_size_rank)]
    return {"mixed": mixed, "style": None if mixed else (styles[0] if styles else None),
            "color": None if mixed else (colors[0] if colors else None), "line_count": len(lines),
            "styles": styles, "colors": colors, "size_parts": parts, "total": total}


def _line_dict(ln: BoxLine) -> dict:
    return {"line_no": ln.line_no, "item_id": ln.item_id, "style": ln.style, "color": ln.color, "size": ln.size,
            "qty": ln.qty}


def _user_names(db: Session, ids) -> dict:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {u.id: (u.full_name or u.username) for u in db.query(WarehouseUser).filter(WarehouseUser.id.in_(ids))}


def _loc_codes(db: Session, ids) -> dict:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {loc.id: loc.code for loc in db.query(Location).filter(Location.id.in_(ids))}


def _row_at_box_spot(row: InventoryItem, loc: Location) -> bool:
    if row.location_id is not None:
        return row.location_id == loc.id
    coords = location_coords(loc)
    return bool(coords) and (_clean(row.row_pos, ""), _clean(row.section, ""), (row.level or "").strip()) == coords


def check_flags(db: Session, box: Box, lines) -> list:
    """Reasons an IN_STOCK box and the stock rows disagree. Shown, never fixed automatically."""
    if box.state != "IN_STOCK":
        return []
    flags = []
    loc = db.get(Location, box.location_id)
    item_ids = [ln.item_id for ln in lines if ln.item_id]
    rows = {i.id: i for i in db.query(InventoryItem).filter(InventoryItem.id.in_(item_ids))} if item_ids else {}
    boxed = boxed_by_item(db, item_ids)
    for ln in lines:
        row = rows.get(ln.item_id)
        name = f"{ln.style} {ln.color} {ln.size}"
        if row is None:
            flags.append(f"{name}: no stock row is linked to this line.")
        elif not row.is_active:
            flags.append(f"{name}: its stock row is no longer active.")
        elif not _row_at_box_spot(row, loc):
            flags.append(f"{name}: its stock row is recorded at another spot ({row.location}).")
        elif boxed.get(row.id, 0) > row.quantity:
            flags.append(f"{name}: boxes hold {boxed[row.id]} pcs but the row has {row.quantity}. Count this spot.")
    return flags


def _filled(db: Session, box: Box):
    """(who, when) of the box's FILLED event (Add box), or (None, None)."""
    ev = (db.query(BoxEvent).filter(BoxEvent.box_id == box.id, BoxEvent.event == "FILLED")
          .order_by(BoxEvent.id.desc()).first())
    if not ev:
        return None, None
    return _user_names(db, [ev.created_by]).get(ev.created_by), ev.created_at.isoformat() if ev.created_at else None


def box_view(db: Session, box: Box, with_events: bool = True) -> dict:
    lines = current_lines(db, [box.id])[box.id]
    loc = db.get(Location, box.location_id) if box.location_id else None
    d = {"code": box.code, "state": box.state, "source": box.source,
         "location": loc.code if loc else None, "location_description": describe(loc) if loc else None,
         "lines": [_line_dict(ln) for ln in lines], "summary": contents_summary([_line_dict(ln) for ln in lines]),
         "created_at": box.created_at.isoformat() if box.created_at else None,
         "check": check_flags(db, box, lines), "printed": _printed(db, [box.id]).get(box.id, False)}
    if box.source == "PREPRINT" and box.state != "BLANK":
        d["filled_by"], d["filled_at"] = _filled(db, box)
    if with_events:
        evs = (db.query(BoxEvent).filter(BoxEvent.box_id == box.id)
               .order_by(BoxEvent.id.desc()).limit(EVENTS_SHOWN).all())
        names = _user_names(db, [e.created_by for e in evs] + [box.created_by])
        codes = _loc_codes(db, [e.from_location_id for e in evs] + [e.to_location_id for e in evs])
        d["created_by"] = names.get(box.created_by)
        d["events"] = [{"event": e.event, "at": e.created_at.isoformat() if e.created_at else None,
                        "by": names.get(e.created_by), "from": codes.get(e.from_location_id),
                        "to": codes.get(e.to_location_id), "note": e.note} for e in evs]
        from app.activity import STORY_SHOWN, box_story, used_up   # read only; here to avoid an import loop
        d.update(box_story(db, box.id), story_shown=STORY_SHOWN)
        if box.state == "EMPTY":
            d["used_up"] = used_up(d["story"])
    return d


def _printed(db: Session, box_ids) -> dict:
    ids = list(box_ids)
    if not ids:
        return {}
    done = (db.query(BoxEvent.box_id).filter(BoxEvent.box_id.in_(ids), BoxEvent.event == "LABEL_PRINTED")
            .distinct().all())
    return {b: True for (b,) in done}


def blank_view(box: Box) -> dict:
    """A BLANK box for printing: no lines, no spot, so no queries (1000 labels print fast)."""
    return {"code": box.code, "state": box.state, "source": box.source, "location": None,
            "location_description": None, "lines": [], "summary": contents_summary([]), "check": []}


def find_box(db: Session, raw: str, for_update: bool = False) -> Box:
    code = normalize_box_code(raw)
    if not BOX_CODE_RE.match(code):
        raise HTTPException(status_code=400, detail=f"'{code}' is not a box number (LPN + 8 digits).")
    q = db.query(Box).filter(Box.code == code)
    box = (q.with_for_update() if for_update else q).first()
    if not box:
        raise HTTPException(status_code=404, detail=f"Box {code} not found.")
    return box


def boxes_at(db: Session, loc: Location) -> list:
    """IN_STOCK and MISSING boxes recorded at a spot (missing ones are shown so a person can look for them)."""
    boxes = (db.query(Box).filter(Box.location_id == loc.id, Box.state.in_(("IN_STOCK", "MISSING")))
             .order_by(Box.number).all())
    lines = current_lines(db, [b.id for b in boxes])
    printed = _printed(db, [b.id for b in boxes])
    out = []
    for b in boxes:
        ls = [_line_dict(ln) for ln in lines[b.id]]
        out.append({"code": b.code, "state": b.state, "lines": ls, "summary": contents_summary(ls),
                    "printed": printed.get(b.id, False)})
    return out


def spot_view(db: Session, code: str) -> dict:
    """Label boxes: a spot, its active rows with how many pieces are already in boxes (and free), and its boxes."""
    loc = find_location(db, code)
    items = rows_at(db, loc)
    boxed = boxed_by_item(db, [i.id for i in items])
    rows = []
    for i in items:
        b = boxed.get(i.id, 0)
        rows.append({"id": i.id, "style": i.style, "color": i.color, "size": i.size, "pcs_per_box": i.pcs_per_box,
                     "quantity": i.quantity, "boxed": b, "free": max(i.quantity - b, 0)})
    return {"code": loc.code, "description": describe(loc), "rows": rows, "boxes": boxes_at(db, loc),
            "pieces": sum(i.quantity for i in items), "boxed": sum(boxed.values())}


# ------------------------------------------------------------------------------------------------- label boxes
def plan_label(db: Session, loc: Location, specs: list, for_update: bool = False) -> dict:
    """specs = [{"lines": [{"item_id": .., "qty": ..}, ...]}, ...] -> plan. Never guesses: problems are listed."""
    if not specs:
        raise HTTPException(status_code=400, detail="Add at least one box. Nothing was changed.")
    if len(specs) > MAX_BOXES:
        raise HTTPException(status_code=400, detail=f"At most {MAX_BOXES} boxes at a time. Nothing was changed.")
    items = rows_at(db, loc, for_update)
    by_id = {i.id: i for i in items}
    boxed = boxed_by_item(db, list(by_id))
    coords = location_coords(loc)
    wanted, boxes = {}, []
    for n, spec in enumerate(specs, start=1):
        errors, lines, seen = [], [], set()
        raw_lines = (spec or {}).get("lines") or []
        if not raw_lines:
            errors.append("This box has no lines.")
        if len(raw_lines) > MAX_BOX_LINES:
            errors.append(f"At most {MAX_BOX_LINES} lines in one box.")
        for raw in raw_lines[:MAX_BOX_LINES]:
            try:
                item_id = int(raw.get("item_id"))
            except (TypeError, ValueError, AttributeError):
                errors.append("A line has no stock row. Reload the spot.")
                continue
            row = by_id.get(item_id)
            if row is None:
                errors.append("A line's stock row is no longer active at this spot. Reload the spot.")
                continue
            style, color, size = _line_key(row)
            name = f"{style} {color} {size}"
            try:
                qty = _int(raw.get("qty"), 1, MAX_QTY)
                if qty is None:
                    raise ValueError
            except (TypeError, ValueError):
                errors.append(f"{name}: pieces must be a whole number from 1 to {MAX_QTY}.")
                continue
            if item_id in seen:
                errors.append(f"{name} is listed twice in this box. Put the pieces on one line.")
                continue
            seen.add(item_id)
            _, brand, _ = classify_brand_and_part(style, row_pos=coords[0], section=coords[1])
            if brand == "ALLBIRDS" or row.warehouse_part != "PART_2":
                errors.append(f"{style} is an Allbirds style (Part 1). Allbirds stock is not boxed here.")
                continue
            wanted[item_id] = wanted.get(item_id, 0) + qty
            lines.append({"item_id": item_id, "style": style, "color": color, "size": size, "qty": qty})
        boxes.append({"box": n, "lines": lines, "summary": contents_summary(lines), "errors": errors})
    problems = []
    for item_id, qty in wanted.items():
        row = by_id[item_id]
        free = row.quantity - boxed.get(item_id, 0)
        if qty > free:
            style, color, size = _line_key(row)
            problems.append(f"{style} {color} {size}: the boxes want {qty} pcs but only {max(free, 0)} of the row's "
                            f"{row.quantity} pcs are not in a box yet.")
    ok = not problems and not any(b["errors"] for b in boxes)
    snapshot = [[b["box"], [[x["item_id"], x["qty"]] for x in b["lines"]]] for b in boxes]
    rows_snap = [[i.id, boxed.get(i.id, 0)] for i in items]
    return {"code": loc.code, "description": describe(loc), "boxes": boxes, "problems": problems,
            "errors": sum(1 for b in boxes if b["errors"]), "box_count": len(boxes),
            "pieces": sum(wanted.values()), "can_apply": ok,
            "plan_hash": _plan_hash(loc, items, [snapshot, rows_snap])}


def _next_number(db: Session) -> int:
    return int(db.execute(text("SELECT nextval('box_number_seq')")).scalar())


def apply_label(db: Session, code: str, specs: list, note: str, plan_hash: str, user_id: int) -> dict:
    """Caller commits. Creates exactly the previewed boxes (state IN_STOCK at the spot) with a LABELLED event each.
    No stock row changes and no stock movement: the pieces were already on the shelf."""
    loc = find_location(db, code, for_update=True)   # one labelling / box change per spot at a time
    plan = plan_label(db, loc, specs, for_update=True)
    if plan["plan_hash"] != plan_hash:
        raise HTTPException(status_code=409, detail="Stock or boxes at this spot changed since your preview. "
                                                    "Preview again. Nothing was changed.")
    if not plan["can_apply"]:
        raise HTTPException(status_code=409, detail="The preview has problems to fix. Nothing was changed.")
    note = (note or "").strip()[:200]
    codes = []
    for b in plan["boxes"]:
        number = _next_number(db)
        box = Box(code=f"LPN{number:08d}", number=number, source="SHELF", state="IN_STOCK", location_id=loc.id,
                  created_by=user_id)
        db.add(box)
        db.flush()
        for n, ln in enumerate(b["lines"], start=1):
            db.add(BoxLine(box_id=box.id, line_no=n, item_id=ln["item_id"], style=ln["style"], color=ln["color"],
                           size=ln["size"], qty=ln["qty"], created_by=user_id))
        db.add(BoxEvent(box_id=box.id, event="LABELLED", to_location_id=loc.id, created_by=user_id,
                        note=(f"Labelled at {loc.code}" + (f": {note}" if note else ""))))
        codes.append(box.code)
    db.flush()
    return {"code": loc.code, "boxes": codes, "pieces": plan["pieces"]}


# ------------------------------------------------------------------------------------------------- printing
def boxes_for_print(db: Session, raw_codes: list, reason: str, user_id: int) -> tuple:
    """Caller commits. Records LABEL_PRINTED (first print) or REPRINTED (needs a reason) per box, then returns
    (box views, reprint flags) for the PDF. EMPTY boxes are refused. All or nothing."""
    codes = []
    for raw in raw_codes or []:
        c = normalize_box_code(raw)
        if c and c not in codes:
            codes.append(c)
    if not codes:
        raise HTTPException(status_code=400, detail="No box numbers given.")
    if len(codes) > MAX_PRINT:
        raise HTTPException(status_code=400, detail=f"At most {MAX_PRINT} labels per print.")
    bad = [c for c in codes if not BOX_CODE_RE.match(c)]
    if bad:
        raise HTTPException(status_code=400, detail=f"Not box numbers: {', '.join(bad[:10])}. Nothing was printed.")
    boxes = {b.code: b for b in db.query(Box).filter(Box.code.in_(codes)).with_for_update()}
    missing = [c for c in codes if c not in boxes]
    if missing:
        raise HTTPException(status_code=404, detail=f"Unknown box(es): {', '.join(missing[:10])}. Nothing was printed.")
    empty = [c for c in codes if boxes[c].state == "EMPTY"]
    if empty:
        raise HTTPException(status_code=409, detail=f"Empty box(es) are never relabelled: {', '.join(empty[:10])}. "
                                                    "Nothing was printed.")
    void = [c for c in codes if boxes[c].state == "VOID"]
    if void:
        raise HTTPException(status_code=409, detail=f"Voided label(s) are never printed again: {', '.join(void[:10])}. "
                                                    "Nothing was printed.")
    printed = _printed(db, [b.id for b in boxes.values()])
    reprints = [c for c in codes if printed.get(boxes[c].id)]
    reason = (reason or "").strip()[:200]
    if reprints and not reason:
        raise HTTPException(status_code=409, detail=(
            f"Already printed: {', '.join(reprints[:10])}. A reprint needs a reason (e.g. label damaged). "
            "Nothing was printed."))
    views, flags = [], []
    for c in codes:
        b = boxes[c]
        again = c in reprints
        db.add(BoxEvent(box_id=b.id, event="REPRINTED" if again else "LABEL_PRINTED", created_by=user_id,
                        note=reason if again else None))
        views.append(blank_view(b) if b.state == "BLANK" else box_view(db, b, with_events=False))
        flags.append(again)
    db.flush()
    return views, flags


# ------------------------------------------------------------------------------------------------- add box (fill)
STATE_WORDS = {
    "WAITING": "already filled (waiting to be mapped)",
    "IN_STOCK": "already in stock",
    "MISSING": "a box marked MISSING",
    "EMPTY": "an empty box (final)",
    "VOID": "a voided label (spoiled or lost)",
}


def _fill_lines(raw_lines) -> list:
    """Typed lines of a box -> clean lines; HTTP 400 listing every problem (nothing is guessed)."""
    raw_lines = list(raw_lines or [])
    if not raw_lines:
        raise HTTPException(status_code=400, detail="Add at least one line (style, color, size, pcs). Nothing was saved.")
    if len(raw_lines) > MAX_BOX_LINES:
        raise HTTPException(status_code=400, detail=f"At most {MAX_BOX_LINES} lines in one box. Nothing was saved.")
    errors, lines, seen = [], [], set()
    for n, raw in enumerate(raw_lines, start=1):
        raw = raw if isinstance(raw, dict) else {}
        style, color, size = (" ".join(str(raw.get(k) or "").split()).upper() for k in ("style", "color", "size"))
        problems = [f"{label} is empty" for label, v in (("Style", style), ("Color", color), ("Size", size)) if not v]
        if len(style) > 100 or len(color) > 100 or len(size) > 50:
            problems.append("style, color or size is too long")
        try:
            qty = _int(raw.get("qty"), 1, MAX_QTY)
            if qty is None:
                raise ValueError
        except (TypeError, ValueError):
            qty = None
            problems.append(f"pcs must be a whole number from 1 to {MAX_QTY}")
        if style and classify_brand_and_part(style, row_pos="1")[1] == "ALLBIRDS":
            problems.append(f"{style} is an Allbirds style (Part 1, Lines); Allbirds stock is not boxed here")
        if not problems and (style, color, size) in seen:
            problems.append(f"{style} {color} {size} is listed twice; put the pcs on one line")
        seen.add((style, color, size))
        if problems:
            errors.append(f"Line {n}: " + "; ".join(problems) + ".")
        else:
            lines.append({"style": style, "color": color, "size": size, "qty": qty})
    if errors:
        raise HTTPException(status_code=400, detail=" ".join(errors) + " Nothing was saved.")
    return lines


MAX_FILL = 100               # blank boxes filled in one save


def fill_blank_boxes(db: Session, raw_codes, raw_lines, user_id: int) -> dict:
    """Caller commits. Add box: 1-MAX_FILL BLANK boxes -> each WAITING with the SAME lines and its own FILLED event. All
    or nothing: if any label is bad (not a box number, twice, unknown, not BLANK) nothing is saved and the bad label is
    named. The box rows are locked (in id order), so two workers can never fill the same label: the second one waits,
    then sees WAITING and is refused. No stock movement (the boxes are not on a shelf yet)."""
    lines = _fill_lines(raw_lines)
    raw_codes = list(raw_codes or [])
    if not raw_codes:
        raise HTTPException(status_code=400, detail="Scan at least one blank box label. Nothing was saved.")
    if len(raw_codes) > MAX_FILL:
        raise HTTPException(status_code=400, detail=f"At most {MAX_FILL} boxes in one save. Nothing was saved.")
    codes = [normalize_box_code(str(c or "")) for c in raw_codes]
    bad = [c[:40] or "(empty)" for c in codes if not BOX_CODE_RE.match(c)]
    if bad:
        raise HTTPException(status_code=400, detail=f"Not an Alexander box label (LPN + 8 digits): {', '.join(bad[:10])}. "
                                                    f"Nothing was saved.")
    twice = sorted({c for c in codes if codes.count(c) > 1})
    if twice:
        raise HTTPException(status_code=400, detail=f"Scanned twice: {', '.join(twice[:10])}. Each box once. "
                                                    f"Nothing was saved.")
    boxes = {b.code: b for b in db.query(Box).filter(Box.code.in_(codes)).order_by(Box.id).with_for_update()}
    unknown = [c for c in codes if c not in boxes]
    if unknown:
        raise HTTPException(status_code=404, detail=f"Not in the system: {', '.join(unknown[:10])}. Nothing was saved.")
    refused = []
    for c in codes:
        b = boxes[c]
        if b.state != "BLANK":
            where = f" at {db.get(Location, b.location_id).code}" if b.location_id else ""
            refused.append(f"{c} is not a blank label: it is {STATE_WORDS.get(b.state, b.state)}{where}.")
    if refused:
        raise HTTPException(status_code=409, detail=" ".join(refused[:10]) + " Nothing was saved.")
    summary = contents_summary(lines)
    what = (f"{summary['style']} {summary['color']} " + " ".join(summary["size_parts"]) if not summary["mixed"]
            else "MIXED: " + ", ".join(summary["size_parts"]))
    batch = f", 1 of {len(codes)} filled together" if len(codes) > 1 else ""
    for c in codes:
        b = boxes[c]
        b.state, b.updated_at, b.updated_by = "WAITING", func.now(), user_id
    db.flush()                       # lines can only be added to a WAITING box (DB guard)
    for c in codes:
        b = boxes[c]
        for n, ln in enumerate(lines, start=1):
            db.add(BoxLine(box_id=b.id, line_no=n, item_id=None, created_by=user_id, **ln))
        db.add(BoxEvent(box_id=b.id, event="FILLED", created_by=user_id,
                        note=f"Filled ({summary['total']} pcs{batch}): {what}"[:500]))
    db.flush()
    per_box = summary["total"]
    return {"codes": codes, "count": len(codes), "pieces_per_box": per_box, "total": per_box * len(codes),
            "lines": lines, "summary": summary,
            "code": codes[0], "pieces": per_box}          # one box: same answer as before


def fill_blank_box(db: Session, raw_code: str, raw_lines, user_id: int) -> dict:
    """Caller commits. One box (see fill_blank_boxes)."""
    return fill_blank_boxes(db, [raw_code], raw_lines, user_id)


def waiting_totals(db: Session) -> dict:
    """WAITING boxes (filled, not mapped): how many, and the pieces in them. Not stock yet."""
    boxes = db.query(func.count(Box.id)).filter(Box.state == "WAITING").scalar() or 0
    pcs = (db.query(func.coalesce(func.sum(BoxLine.qty), 0)).join(Box, Box.id == BoxLine.box_id)
           .filter(Box.state == "WAITING", BoxLine.replaced_at.is_(None)).scalar() or 0)
    return {"boxes": int(boxes), "pieces": int(pcs)}


# ------------------------------------------------------------------------------------------------- blank labels
def _count(value) -> int:
    s = str(value if value is not None else "").strip()
    if not s.isdigit() or not 1 <= int(s) <= MAX_BLANK:
        raise HTTPException(status_code=400, detail=f"Number of blank labels must be a whole number from 1 to "
                                                    f"{MAX_BLANK}. Nothing was created.")
    return int(s)


def create_blank_boxes(db: Session, count, note: str, user_id: int) -> dict:
    """Caller commits. count BLANK boxes (source PREPRINT, no spot, no lines) with a BLANK_CREATED event each. Numbers
    come from box_number_seq like every box: never reused, but not always consecutive (another screen may take a number
    at the same moment), so the exact numbers are returned."""
    n = _count(count)
    note = (note or "").strip()[:150]
    numbers = sorted(int(x) for (x,) in db.execute(
        text("SELECT nextval('box_number_seq') FROM generate_series(1, :n)"), {"n": n}))
    boxes = [Box(code=f"LPN{x:08d}", number=x, source="PREPRINT", state="BLANK", location_id=None, created_by=user_id)
             for x in numbers]
    db.add_all(boxes)
    db.flush()
    text_note = "Blank label" + (f": {note}" if note else "")
    db.add_all([BoxEvent(box_id=b.id, event="BLANK_CREATED", created_by=user_id, note=text_note) for b in boxes])
    db.flush()
    codes = [b.code for b in boxes]
    return {"count": len(codes), "codes": codes, "first": codes[0], "last": codes[-1],
            "consecutive": numbers[-1] - numbers[0] + 1 == len(numbers)}


def unprinted_blanks(db: Session) -> dict:
    """BLANK boxes whose label was never printed (e.g. the print tab was closed), oldest first, at most MAX_PRINT."""
    printed = db.query(BoxEvent.box_id).filter(BoxEvent.event == "LABEL_PRINTED")
    q = db.query(Box.code).filter(Box.state == "BLANK", ~Box.id.in_(printed)).order_by(Box.number)
    total = q.count()
    return {"count": total, "codes": [c for (c,) in q.limit(MAX_PRINT)]}


def void_blank_boxes(db: Session, raw_codes: list, reason: str, user_id: int) -> dict:
    """Caller commits. Spoiled or lost blank labels -> VOID (final) with a VOIDED event and the reason. Only BLANK boxes;
    all or nothing."""
    reason = (reason or "").strip()[:200]
    if not reason:
        raise HTTPException(status_code=400, detail="Voiding needs a reason (e.g. label printed crooked, sheet lost). "
                                                    "Nothing was changed.")
    codes = []
    for raw in raw_codes or []:
        c = normalize_box_code(raw)
        if c and c not in codes:
            codes.append(c)
    if not codes:
        raise HTTPException(status_code=400, detail="No box numbers given. Nothing was changed.")
    if len(codes) > MAX_BLANK:
        raise HTTPException(status_code=400, detail=f"At most {MAX_BLANK} labels at a time. Nothing was changed.")
    bad = [c for c in codes if not BOX_CODE_RE.match(c)]
    if bad:
        raise HTTPException(status_code=400, detail=f"Not box numbers: {', '.join(bad[:10])}. Nothing was changed.")
    boxes = {b.code: b for b in db.query(Box).filter(Box.code.in_(codes)).order_by(Box.id).with_for_update()}
    missing = [c for c in codes if c not in boxes]
    if missing:
        raise HTTPException(status_code=404, detail=f"Unknown box(es): {', '.join(missing[:10])}. Nothing was changed.")
    not_blank = [f"{c} ({boxes[c].state})" for c in codes if boxes[c].state != "BLANK"]
    if not_blank:
        raise HTTPException(status_code=409, detail=(
            f"Only blank labels can be voided: {', '.join(not_blank[:10])}. Nothing was changed."))
    for c in codes:
        b = boxes[c]
        b.state, b.updated_at, b.updated_by = "VOID", func.now(), user_id
        db.add(BoxEvent(box_id=b.id, event="VOIDED", created_by=user_id, note=reason))
    db.flush()
    return {"count": len(codes), "codes": codes}
