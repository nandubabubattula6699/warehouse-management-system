"""
Map location / Count location with boxes (PR D). Used by /stock-scan (ADMIN or MANAGER); app/stock_scan.py has the
shared helpers (spot lookup, typed-line checks, plan hash).

Map: scan a Part 2 storage spot, then
  - type lines (as before). A line with Boxes + Pcs/box also makes that many NEW boxes of Pcs/box each (labels can
    be printed right after Apply); Qty above Boxes x Pcs/box is loose pieces. Typed lines are the only new stock.
  - scan boxes:
      IN_STOCK here          -> "already here", nothing changes.
      IN_STOCK at another spot -> MOVE: each line MOVE_OUT from its stock row there, MOVE_IN to the row here (found or
                                created). Refused if that row holds less than the box says. Event MOVED.
      MISSING                -> FOUND: a count had taken its pieces off the stock, so they come back (STOCK_IN,
                                "box found"). Event FOUND.
      EMPTY / unknown / twice -> refused.
Count: scan the spot, scan every box there, type the LOOSE pieces of every row (blind). Per row, counted = loose +
  the pieces of the scanned boxes. Scanned boxes recorded elsewhere are first moved here (MOVE_OUT / MOVE_IN), missing
  boxes that turned up come back (STOCK_IN); then every changed row is SET to the count (SET_EXACT). The manager
  limit (COUNT_MANAGER_LIMIT pcs per line) applies to that set-to-count difference only. IN_STOCK boxes recorded here
  but not scanned become MISSING (event MISSING): their pieces are not counted, so the rows go down.

Rules: Part 2 only, Allbirds refused, nothing deleted, every stock change is a stock movement with the logged-in
user, every box change a box event with the user. Preview first; apply recomputes the plan under locks (the spot,
its rows, the boxes involved and the rows they come from) and refuses if anything changed (plan hash).
A source row that drops to 0 pcs by a move is hidden (DEACTIVATE movement, history kept), as Count does.
"Confirm count": a count where nothing changes can still be applied when boxes were scanned; it writes a COUNTED
event on every scanned box (no stock movement), so the spot has a "last counted" record.
Floor Map (floor app F3, any floor worker): scan a spot, then WAITING boxes only (filled with Add box, not in stock).
  Each line of each box goes into the spot's stock rows like a typed Map line (same style/color/size -> that row,
  STOCK_IN; otherwise a new row, NEW_ENTRY); the box becomes IN_STOCK at the spot (event MAPPED) and its lines are
  linked to those rows. Any other box state is refused with the reason. All boxes or nothing.
"""
from collections import defaultdict

from fastapi import HTTPException
from sqlalchemy import func

from app.boxes import BOX_CODE_RE, MAX_BOXES, _next_number, contents_summary, current_lines, normalize_box_code
from app.location_engine import build_location_info, classify_brand_and_part
from app.location_labels import describe
from app.models import Box, BoxEvent, BoxLine, InventoryItem, Location, StockMovement
from app.stock_scan import (COUNT_MANAGER_LIMIT, MAX_QTY, _check_count, _clean_line, _int, _key, _plan_hash,
                            _reason, find_location, location_coords, rows_at)

MAX_SCANNED_BOXES = 200


def _name(key) -> str:
    return " ".join(key)


def _resolve(items, key, pack):
    """The active row here a line goes to: (row, None), (None, error) or (None, None) = a new row."""
    same = [i for i in items if _key(i.style, i.color, i.size) == key]
    hit = [i for i in same if i.pcs_per_box == pack] if pack is not None else same
    if len(hit) == 1:
        return hit[0], None
    if len(hit) > 1:
        return None, "This item is here with several pack sizes. Enter the pcs/box of the row to add to."
    if same:
        packs = ", ".join(str(i.pcs_per_box) if i.pcs_per_box else "none" for i in same)
        return None, (f"This item is already here with pcs/box {packs}. Use that pack size, or fix the row on the "
                      f"Manage page first.")
    return None, None


class _NewRows:
    """New rows a plan creates at the spot, one per style/color/size/pcs-per-box. Never two pack sizes of a new item
    in one plan (a person decides that)."""

    def __init__(self, coords):
        self.coords = coords
        self.rows = {}

    def target(self, key, pack):
        """-> (target key, error)."""
        _, brand, _ = classify_brand_and_part(key[0], row_pos=self.coords[0], section=self.coords[1])
        if brand == "ALLBIRDS":
            return None, f"{key[0]} is an Allbirds style (Part 1, Lines). Allbirds stock is not changed here."
        other = [k for k in self.rows if k[0] == key and k[1] != pack]
        if other:
            return None, (f"{_name(key)} would become new rows with two pack sizes here "
                          f"({', '.join(str(k[1] or 'none') for k in [*other, (key, pack)])}). Map them one at a time.")
        self.rows.setdefault((key, pack), {"style": key[0], "color": key[1], "size": key[2], "pcs_per_box": pack})
        return ("NEW", key, pack), None


def _target_of(items, newrows, key, pack):
    row, err = _resolve(items, key, pack)
    if err:
        return None, err
    if row:
        return row.id, None
    return newrows.target(key, pack)


# Box states Map / Count / Move refuse (only IN_STOCK and MISSING boxes are scanned into a stock change).
NOT_SCANNABLE = {
    "BLANK": "This is a blank label: nothing is recorded in this box yet. Fill it first (Add box, floor app).",
    "WAITING": "This box is waiting to be mapped (filled, not in stock yet). Map it first with the floor app "
               "(Map), then it can be moved or counted.",
    "VOID": "This label was voided (spoiled or lost). Its number is never used. Put a new label on the box.",
}


def _scan_boxes(db, loc, raw_codes, for_update, allow_waiting=False):
    """Scanned box codes -> entries in scan order: {code, box, status HERE / ELSEWHERE / MISSING, from, errors}.
    allow_waiting (Floor Map): a WAITING box gets status WAITING."""
    if len(raw_codes) > MAX_SCANNED_BOXES:
        raise HTTPException(status_code=400, detail=f"At most {MAX_SCANNED_BOXES} boxes at a time. Nothing was changed.")
    codes = [normalize_box_code(c or "") for c in raw_codes]
    q = db.query(Box).filter(Box.code.in_([c for c in codes if BOX_CODE_RE.match(c)])).order_by(Box.id)
    boxes = {b.code: b for b in (q.with_for_update() if for_update else q)}
    where = {x.id: x.code for x in db.query(Location).filter(
        Location.id.in_({b.location_id for b in boxes.values() if b.location_id}))}
    entries, seen = [], set()
    for c in codes:
        box = boxes.get(c)
        e = {"code": c, "box": box, "status": None, "from": None, "errors": []}
        if not BOX_CODE_RE.match(c):
            e["errors"].append(f"'{c[:40]}' is not a box number (LPN + 8 digits).")
        elif c in seen:
            e["errors"].append("Scanned twice: each box counts once.")
        elif box is None:
            e["errors"].append("Unknown box number. Only labelled boxes can be scanned.")
        elif box.state == "EMPTY":
            e["errors"].append("This box is EMPTY (final). Its number is never used again.")
        elif box.state == "IN_STOCK" and box.location_id == loc.id:
            e["status"] = "HERE"
        elif box.state in ("IN_STOCK", "MISSING"):
            e["status"] = "ELSEWHERE" if box.state == "IN_STOCK" else "MISSING"
            e["from"] = where.get(box.location_id)
        elif box.state == "WAITING" and allow_waiting:
            e["status"] = "WAITING"
        else:                    # BLANK / WAITING / VOID or anything new: never guessed into a stock change
            e["errors"].append(NOT_SCANNABLE.get(box.state, f"This box is {box.state}: it can't be used here."))
        seen.add(c)
        entries.append(e)
    return entries


def _box_lines_and_rows(db, boxes, for_update):
    lines = current_lines(db, [b.id for b in boxes])
    ids = {ln.item_id for ls in lines.values() for ln in ls if ln.item_id}
    q = db.query(InventoryItem).filter(InventoryItem.id.in_(ids)).order_by(InventoryItem.id)
    rows = {i.id: i for i in (q.with_for_update() if for_update else q)} if ids else {}
    return lines, rows


def _ln_dict(ln) -> dict:
    return {"style": ln.style, "color": ln.color, "size": ln.size, "qty": ln.qty}


def _route_box(e, lines, src_rows, here_ids, items, newrows, out):
    """Where each line of a scanned box goes. Fills e["moves"] (pieces taken from a row at another spot), e["adds"]
    (pieces a MISSING box brings back, or a WAITING box brings into stock) and e["targets"] (line -> row here).
    Errors go to e["errors"]."""
    e.update({"moves": [], "adds": [], "targets": [], "counted": []})
    for ln in lines:
        key = (ln.style, ln.color, ln.size)
        row = src_rows.get(ln.item_id)
        active = row is not None and row.is_active
        if active and row.warehouse_part != "PART_2":   # never happens (boxes are made from Part 2 rows); never guess
            e["errors"].append(f"{_name(key)}: its stock row is not Part 2. Allbirds stock is not changed here.")
            continue
        if active and row.id in here_ids:
            target = row.id
        else:
            target, err = _target_of(items, newrows, key, row.pcs_per_box if row is not None else None)
            if err:
                e["errors"].append(f"{_name(key)}: {err}")
                continue
        e["targets"].append((ln, target))
        if e["status"] in ("MISSING", "WAITING"):
            e["adds"].append((target, ln.qty, key))
        elif active and row.id not in here_ids:
            e["moves"].append((row.id, target, ln.qty, key))
            out[row.id] += ln.qty
        elif not (active and row.id in here_ids):
            e["counted"].append((target, ln.qty, key))   # no active row anywhere: only a count can put them back


def _check_sources(entries, src_rows, out):
    for e in entries:
        for row_id, _, qty, key in e.get("moves", []):
            row = src_rows[row_id]
            if out[row_id] > row.quantity:
                e["errors"].append(f"{_name(key)}: the row at its old spot has only {row.quantity} pcs but the "
                                   f"box(es) say {out[row_id]}. Count {e['from'] or 'that spot'} first.")


def _box_public(e, lines) -> dict:
    ls = [_ln_dict(ln) for ln in lines]
    return {"code": e["code"], "status": e["status"], "action": e.get("action"), "from": e["from"],
            "summary": contents_summary(ls) if ls else None, "pieces": sum(x["qty"] for x in ls),
            "errors": e["errors"]}


def _box_snap(boxes, lines, src_rows):
    return [[[b.id, b.code, b.state, b.location_id] for b in boxes],
            [[b, [[ln.id, ln.item_id, ln.qty] for ln in ls]] for b, ls in sorted(lines.items())],
            [[r.id, r.quantity, r.is_active, r.location_id, r.pcs_per_box] for _, r in sorted(src_rows.items())]]


def _relink(e):
    """Lines whose stock row changes (the box moved, or its row is gone): the box lines are replaced, never edited."""
    return [(ln.id, t) for ln, t in e.get("targets", []) if t != ln.item_id]


# ================================================================================================= Map
def _plan_map(db, loc: Location, raw_lines: list, raw_boxes: list, for_update: bool = False,
              move_only: bool = False, waiting_only: bool = False) -> dict:
    """move_only (the Move screen): scanned boxes only; a box already here or MISSING is refused.
    waiting_only (Floor Map): WAITING boxes only, no typed lines; any other box is refused with the reason."""
    if waiting_only and raw_lines:
        raise HTTPException(status_code=400, detail="Floor Map takes scanned boxes only. Nothing was changed.")
    _check_count(len(raw_lines))
    coords = location_coords(loc)
    items = rows_at(db, loc, for_update)
    here_ids = {i.id for i in items}
    newrows = _NewRows(coords)
    ops = []                     # ("OUT", row, qty, box) / ("ADD", target, qty, movement type, why)
    lines, seen, new_boxes = [], set(), 0
    for raw in raw_lines:
        line, errors = _clean_line(raw, coords)
        line.update({"action": None, "item_id": None, "before": None, "after": None, "boxes": None, "loose": None})
        try:
            nb = _int(raw.get("boxes"), 1, MAX_BOXES)
        except (TypeError, ValueError):
            nb = None
            errors.append(f"Boxes must be empty or a whole number from 1 to {MAX_BOXES}.")
        if nb:
            if line["pcs_per_box"] is None:
                errors.append("Boxes needs Pcs/box (how many pieces in each box).")
            elif line["quantity"] is not None and line["quantity"] < nb * line["pcs_per_box"]:
                errors.append(f"Qty {line['quantity']} is less than {nb} boxes x {line['pcs_per_box']} pcs = "
                              f"{nb * line['pcs_per_box']}.")
            else:
                line["boxes"] = nb
                new_boxes += nb
        k = _key(line["style"], line["color"], line["size"]) + (line["pcs_per_box"],)
        if line["style"] and k in seen:
            errors.append("This line is listed twice. Put the pieces on one line.")
        seen.add(k)
        if not errors:
            row, err = _resolve(items, k[:3], line["pcs_per_box"])
            if err:
                errors.append(err)
            elif row:
                line.update({"action": "ADD_TO_ROW", "item_id": row.id, "before": row.quantity,
                             "pcs_per_box": row.pcs_per_box})
            else:
                target, err = newrows.target(k[:3], line["pcs_per_box"])
                if err:
                    errors.append(err)
                else:
                    line.update({"action": "NEW_ROW", "before": 0, "_target": target})
        if not errors:
            line["loose"] = line["quantity"] - (line["boxes"] or 0) * (line["pcs_per_box"] or 0)
        line["errors"] = errors
        lines.append(line)
    targets = [x["item_id"] for x in lines if x["item_id"]]
    for x in lines:
        if x["item_id"] and targets.count(x["item_id"]) > 1:
            x["errors"].append("Two lines add to the same row. Put the pieces on one line.")
    problems = []
    if new_boxes > MAX_BOXES:
        problems.append(f"At most {MAX_BOXES} new boxes at a time ({new_boxes} asked).")

    entries = _scan_boxes(db, loc, raw_boxes, for_update, allow_waiting=waiting_only)
    boxes = [e["box"] for e in entries if e["status"]]
    blines, src_rows = _box_lines_and_rows(db, boxes, for_update)
    out = defaultdict(int)
    for e in entries:
        if waiting_only and e["status"] and e["status"] != "WAITING":
            e["errors"].append(FLOOR_MAP_REFUSED[e["status"]].format(where=e["from"] or loc.code))
        elif move_only and e["status"] == "HERE":
            e["errors"].append("This box is already at this spot.")
        elif move_only and e["status"] == "MISSING":
            e["errors"].append(f"This box is MISSING (last recorded at {e['from']}). Scan it with Map or Count at "
                               f"the spot where it is: its pieces come back there.")
        elif e["status"] == "HERE":
            e["action"] = "ALREADY_HERE"
        elif e["status"]:
            _route_box(e, blines[e["box"].id], src_rows, here_ids, items, newrows, out)
            for target, qty, key in e.pop("counted"):
                e["errors"].append(f"{_name(key)}: its stock row is no longer active, so the pieces cannot be moved. "
                                   f"Count {e['from'] or 'its old spot'} or this spot instead.")
            e["action"] = {"ELSEWHERE": "MOVE", "MISSING": "FOUND", "WAITING": "MAPPED"}[e["status"]]
    _check_sources(entries, src_rows, out)

    # ops, in apply order: moves out, then every add (typed lines first, as the person listed them)
    for x in lines:
        if not x["errors"]:
            ops.append(("ADD", x["item_id"] or x["_target"], x["quantity"],
                        "STOCK_IN" if x["item_id"] else "NEW_ENTRY", ""))
    box_ops = []
    for e in entries:
        if e["errors"] or e["action"] not in ("MOVE", "FOUND", "MAPPED"):
            continue
        for src, target, qty, _ in e["moves"]:
            ops.append(("OUT", src, qty, e["code"]))
            ops.append(("ADD", target, qty, "MOVE_IN", f", box {e['code']} moved from {e['from']}"))
        why = (f", box {e['code']} mapped (filled box, was waiting)" if e["action"] == "MAPPED"
               else f", box {e['code']} found (was missing)")
        for target, qty, _ in e["adds"]:
            ops.append(("ADD", target, qty, "STOCK_IN", why))
        box_ops.append({"box_id": e["box"].id, "event": {"MOVE": "MOVED", "FOUND": "FOUND",
                                                         "MAPPED": "MAPPED"}[e["action"]],
                        "from": e["box"].location_id, "relink": _relink(e)})

    # what each target row ends with (preview "after")
    total = defaultdict(int)
    for op in ops:
        if op[0] == "ADD":
            total[op[1]] += op[2]
    before = {i.id: i.quantity for i in items}
    for x in lines:
        t = x["item_id"] or x.get("_target")
        if not x["errors"] and t is not None:
            x["after"] = before.get(t, 0) + total[t]

    errors = sum(1 for x in lines if x["errors"]) + sum(1 for e in entries if e["errors"])
    changes = sum(1 for x in lines if not x["errors"]) + len(box_ops)
    pub_boxes = [_box_public(e, blines.get(e["box"].id, []) if e["box"] else []) for e in entries]
    # each moved line, from -> to, with the pieces before / after on both rows (in apply order)
    left = {r.id: r.quantity for r in src_rows.values()}
    now = dict(before)
    for x in lines:
        t = x["item_id"] or x.get("_target")
        if not x["errors"] and t is not None:
            now[t] = now.get(t, 0) + x["quantity"]
    for e, pub in zip(entries, pub_boxes):
        pub["moves"] = []
        if e["errors"] or e.get("action") != "MOVE":
            continue
        for src, target, qty, key in e["moves"]:
            row = src_rows[src]
            to_before = now.get(target, 0)
            left[src] -= qty
            now[target] = to_before + qty
            pub["moves"].append({"style": key[0], "color": key[1], "size": key[2], "qty": qty, "from": e["from"],
                                 "from_before": left[src] + qty, "from_after": left[src],
                                 "hides_row": left[src] == 0, "to": loc.code, "to_before": to_before,
                                 "to_after": now[target], "new_row": isinstance(target, tuple),
                                 "pcs_per_box": row.pcs_per_box})
    snap = _box_snap(boxes, blines, src_rows)
    pub_lines = [{k: v for k, v in x.items() if not k.startswith("_")} for x in lines]
    plan = {"code": loc.code, "description": describe(loc), "lines": pub_lines, "boxes": pub_boxes,
            "problems": problems, "errors": errors,
            "pieces_added": sum(x["quantity"] or 0 for x in lines)
            + sum(q for e in entries if not e["errors"] for _, q, _ in e.get("adds", [])),
            "pieces_moved": sum(q for e in entries if not e["errors"] for _, _, q, _ in e.get("moves", [])),
            "new_boxes": new_boxes if not problems else 0,
            "can_apply": changes > 0 and not errors and not problems}
    plan["plan_hash"] = _plan_hash(loc, items, [pub_lines, pub_boxes, snap, ops, box_ops])
    plan["_ops"], plan["_box_ops"], plan["_lines"], plan["_newrows"] = ops, box_ops, lines, newrows
    return plan


FLOOR_MAP_REFUSED = {
    "HERE": "This box is already in stock at this spot. Only boxes waiting to be mapped can be mapped.",
    "ELSEWHERE": "This box is already in stock at {where}. To put it here, a supervisor uses Move.",
    "MISSING": "This box is MISSING (last recorded at {where}). A supervisor finds it with Map or Count.",
}


def public(plan: dict) -> dict:
    return {k: v for k, v in plan.items() if not k.startswith("_")}


def plan_map(db, loc: Location, raw_lines: list, raw_boxes=None) -> dict:
    return public(_plan_map(db, loc, raw_lines, raw_boxes or []))


def plan_move(db, loc: Location, raw_boxes: list) -> dict:
    """Move screen: the scanned boxes to this spot. Same rules as a box moved by Map."""
    if not raw_boxes:
        raise HTTPException(status_code=400, detail="Scan at least one box. Nothing was changed.")
    return public(_plan_map(db, loc, [], raw_boxes, move_only=True))


def plan_floor_map(db, loc: Location, raw_boxes: list) -> dict:
    """Floor Map: WAITING boxes to this spot (changes nothing)."""
    if not raw_boxes:
        raise HTTPException(status_code=400, detail="Scan at least one box. Nothing was changed.")
    return public(_plan_map(db, loc, [], raw_boxes, waiting_only=True))


def apply_floor_map(db, code: str, raw_boxes: list, plan_hash: str, actor: str, user_id: int) -> dict:
    """Caller commits. Exactly the previewed boxes, all or nothing."""
    if not raw_boxes:
        raise HTTPException(status_code=400, detail="Scan at least one box. Nothing was changed.")
    return apply_map(db, code, [], raw_boxes, "", plan_hash, actor, user_id, kind="Floor map")


def apply_move(db, code: str, raw_boxes: list, note: str, plan_hash: str, actor: str, user_id: int) -> dict:
    """Caller commits. All or nothing."""
    if not raw_boxes:
        raise HTTPException(status_code=400, detail="Scan at least one box. Nothing was changed.")
    return apply_map(db, code, [], raw_boxes, note, plan_hash, actor, user_id, kind="Move")


# ================================================================================================= Count
def _plan_count(db, loc: Location, counts: list, found: list, raw_boxes: list, for_update: bool = False) -> dict:
    _check_count(len(counts) + len(found))
    coords = location_coords(loc)
    items = rows_at(db, loc, for_update)
    by_id = {i.id: i for i in items}
    here_ids = set(by_id)
    newrows = _NewRows(coords)
    problems, loose, counted_ids, row_errors = [], {}, set(), {}
    for c in counts:
        try:
            item_id = int(c.get("item_id"))
        except (TypeError, ValueError):
            problems.append("A counted line has no row number. Reload the spot and count again.")
            continue
        row = by_id.get(item_id)
        if not row:
            problems.append("A counted row is no longer active at this spot. Reload the spot and count again.")
            continue
        if item_id in counted_ids:
            problems.append(f"{row.style} {row.color} {row.size} was counted twice.")
            continue
        counted_ids.add(item_id)
        try:
            n = _int(c.get("counted"), 0, MAX_QTY)
            row_errors[item_id] = [] if n is not None else ["Enter the count of loose pieces (0 if none are there)."]
        except (TypeError, ValueError):
            n = None
            row_errors[item_id] = [f"The count must be a whole number from 0 to {MAX_QTY}."]
        loose[item_id] = n
    missing = [i for i in items if i.id not in counted_ids]
    if missing:
        problems.append(f"{len(missing)} row(s) at this spot were not counted (added since you started?). Reload the "
                        f"spot and count again.")

    # scanned boxes, and the IN_STOCK boxes recorded here that were not scanned
    entries = _scan_boxes(db, loc, raw_boxes, for_update)
    scanned_ids = {e["box"].id for e in entries if e["box"] is not None}
    q = db.query(Box).filter(Box.location_id == loc.id, Box.state.in_(("IN_STOCK", "MISSING"))).order_by(Box.id)
    at_spot = [b for b in (q.with_for_update() if for_update else q) if b.id not in scanned_ids]
    unscanned = [b for b in at_spot if b.state == "IN_STOCK"]
    still_missing = [b for b in at_spot if b.state == "MISSING"]
    boxes = [e["box"] for e in entries if e["status"]] + at_spot
    blines, src_rows = _box_lines_and_rows(db, boxes, for_update)
    out = defaultdict(int)
    in_boxes, pre_in = defaultdict(int), defaultdict(int)
    for e in entries:
        if not e["status"]:
            continue
        _route_box(e, blines[e["box"].id], src_rows, here_ids, items, newrows, out)
        e["action"] = {"HERE": "COUNTED", "ELSEWHERE": "MOVE", "MISSING": "FOUND"}[e["status"]]
    _check_sources(entries, src_rows, out)
    for e in entries:
        if e["errors"] or not e["status"]:
            continue
        for ln, target in e["targets"]:
            in_boxes[target] += ln.qty
        for _, target, qty, _ in e["moves"]:
            pre_in[target] += qty
        for target, qty, _ in e["adds"]:
            pre_in[target] += qty

    # found loose lines (typed): not on record here; may join a new row a scanned box makes
    found_loose, found_lines = defaultdict(int), []
    seen = set()
    for raw in found:
        line, errors = _clean_line(raw, coords)
        k = _key(line["style"], line["color"], line["size"])
        target = None
        if line["style"] and any(_key(i.style, i.color, i.size) == k for i in items):
            errors.append("This item is already on record here: count it in the list above.")
        elif line["style"] and k in seen:
            errors.append("This found item is listed twice. Put the pieces on one line.")
        seen.add(k)
        if not errors:
            same = [t for t in newrows.rows if t[0] == k]
            pack = line["pcs_per_box"]
            if same and pack is None:
                pack = same[0][1]
            target, err = newrows.target(k, pack)
            if err:
                errors.append(err)
            else:
                found_loose[target] += line["quantity"]
        found_lines.append((line, errors, target))

    lines = []
    for i in items:
        n = loose.get(i.id)
        errs = row_errors.get(i.id, [])
        moved = pre_in[i.id]
        line = {"kind": "ROW", "item_id": i.id, "style": i.style, "color": i.color, "size": i.size,
                "pcs_per_box": i.pcs_per_box, "before": i.quantity, "boxes_in": moved, "loose": n,
                "in_boxes": in_boxes[i.id], "counted": None, "diff": None, "action": None, "errors": list(errs)}
        if i.id in counted_ids and not errs:
            counted = n + in_boxes[i.id]
            now = i.quantity + moved
            line["counted"] = counted
            line["diff"] = counted - now
            line["action"] = ("DEACTIVATE" if counted == 0 and now == 0 else "SET_ZERO_DEACTIVATE" if counted == 0
                              else "NO_CHANGE" if counted == now else "SET")
        if i.id in counted_ids:
            lines.append(line)
    new_targets = [("NEW",) + target for target in newrows.rows]
    for line, errors, target in found_lines:
        if errors:
            lines.append({"kind": "FOUND", "item_id": None, "style": line["style"], "color": line["color"],
                          "size": line["size"], "pcs_per_box": line["pcs_per_box"], "before": 0, "boxes_in": 0,
                          "loose": line["quantity"], "in_boxes": 0, "counted": line["quantity"],
                          "diff": line["quantity"], "action": None, "errors": errors})
    for t in new_targets:
        info = newrows.rows[t[1:]]
        moved = pre_in[t]
        counted = found_loose[t] + in_boxes[t]
        if not counted and not moved:
            continue
        lines.append({"kind": "FOUND", "item_id": None, "style": info["style"], "color": info["color"],
                      "size": info["size"], "pcs_per_box": info["pcs_per_box"], "before": 0, "boxes_in": moved,
                      "loose": found_loose[t], "in_boxes": in_boxes[t], "counted": counted, "diff": counted - moved,
                      "action": "NEW_ROW", "errors": [], "_target": t})
    for x in lines:
        x["goes_down"] = x["diff"] is not None and x["diff"] < 0
        x["big"] = x["diff"] is not None and abs(x["diff"]) > COUNT_MANAGER_LIMIT

    ok_entries = [e for e in entries if e["status"] and not e["errors"]]
    box_ops = []
    for e in ok_entries:
        box_ops.append({"box_id": e["box"].id, "event": {"COUNTED": "COUNTED", "MOVE": "MOVED",
                                                         "FOUND": "FOUND"}[e["action"]],
                        "from": e["box"].location_id, "relink": _relink(e)})
    for b in unscanned:
        box_ops.append({"box_id": b.id, "event": "MISSING", "from": b.location_id, "relink": []})

    ops = []
    for e in ok_entries:
        for src, target, qty, _ in e["moves"]:
            ops.append(("OUT", src, qty, e["code"]))
            ops.append(("ADD", target, qty, "MOVE_IN", f", box {e['code']} found here (recorded at {e['from']})"))
        for target, qty, _ in e["adds"]:
            ops.append(("ADD", target, qty, "STOCK_IN", f", box {e['code']} found (was missing)"))
    for x in lines:
        if x["errors"] or x["action"] in (None, "NO_CHANGE"):
            continue
        if x["kind"] == "ROW":
            ops.append(("SET", x["item_id"], x["counted"], x["action"] != "SET"))
        else:
            ops.append(("SET_NEW", x["_target"], x["counted"]))

    errors = sum(1 for x in lines if x["errors"]) + sum(1 for e in entries if e["errors"])
    ok = not problems and not errors
    stock_changes = sum(1 for x in lines if x["action"] not in (None, "NO_CHANGE"))
    changes = stock_changes + sum(1 for b in box_ops if b["event"] != "COUNTED" or b["relink"])
    pub_boxes = [_box_public(e, blines.get(e["box"].id, []) if e["box"] else []) for e in entries]
    expected = [{"code": b.code, "state": b.state, "summary": contents_summary([_ln_dict(ln) for ln in blines[b.id]]),
                 "pieces": sum(ln.qty for ln in blines[b.id])} for b in unscanned]
    pub_lines = [{k: v for k, v in x.items() if not k.startswith("_")} for x in lines]
    snap = _box_snap(boxes, blines, src_rows)
    plan = {"code": loc.code, "description": describe(loc), "lines": pub_lines, "problems": problems,
            "boxes": pub_boxes, "not_scanned": expected, "still_missing": [b.code for b in still_missing],
            "errors": errors, "changes": changes,
            "pieces_before": sum(x["before"] for x in lines if x["kind"] == "ROW"),
            "pieces_moved_in": sum(x["boxes_in"] for x in lines),
            "pieces_counted": sum(x["counted"] or 0 for x in lines),
            "needs_admin": any(x["big"] for x in lines), "limit": COUNT_MANAGER_LIMIT, "ok": ok,
            # nothing changes, but the scanned boxes get a COUNTED event ("last counted")
            "confirm_only": ok and changes == 0 and any(b["event"] == "COUNTED" for b in box_ops)}
    plan["plan_hash"] = _plan_hash(loc, items, [pub_lines, pub_boxes, expected, snap, ops, box_ops])
    plan["_ops"], plan["_box_ops"], plan["_newrows"] = ops, box_ops, newrows
    return plan


def plan_count(db, loc: Location, counts: list, found: list, raw_boxes=None) -> dict:
    return public(_plan_count(db, loc, counts, found, raw_boxes or []))


def count_can_apply(plan: dict, role: str) -> bool:
    """A count with changes, or a "Confirm count" (nothing changes, scanned boxes get a COUNTED event)."""
    return (plan["ok"] and (plan["changes"] > 0 or plan["confirm_only"])
            and (role == "ADMIN" or not plan["needs_admin"]))


# ================================================================================================= apply
class _Writer:
    """Executes a plan's ops: every stock change a movement with the user's name, every box change an event."""

    def __init__(self, db, loc, newrows, actor, user_id, note, kind):
        self.db, self.loc, self.newrows, self.actor, self.user_id = db, loc, newrows, actor, user_id
        self.note, self.kind, self.created = note, kind, {}

    def reason(self, extra=""):
        return _reason(self.kind, self.loc.code, self.note, extra)

    def row(self, target):
        if isinstance(target, tuple):
            return self.created.get(target)
        return self.db.query(InventoryItem).filter(InventoryItem.id == target).with_for_update().one()

    def move(self, row, delta, mtype, reason):
        row.quantity = row.quantity + delta
        self.db.add(StockMovement(item_id=row.id, style=row.style, change_amount=delta, quantity_after=row.quantity,
                                  movement_type=mtype, reason=reason, staff_name=self.actor))

    def create(self, target, qty, mtype, reason):
        info = self.newrows.rows[target[1:]]
        row_pos, section, level = location_coords(self.loc)
        li = build_location_info(style=info["style"], row_pos=row_pos, section=section, level=level)
        if li["warehouse_part"] != "PART_2" or li["brand"] == "ALLBIRDS":   # checked in the plan; never Part 1
            raise HTTPException(status_code=409, detail="Part 2 only. Nothing was changed.")
        item = InventoryItem(
            style=info["style"], brand=li["brand"], warehouse_part="PART_2", placement_type=li["placement_type"],
            color=info["color"], size=info["size"], row_pos=li["row_pos"], section=li["section"], level=li["level"],
            location_code=li["location_code"], location=li["location"], pcs_per_box=info["pcs_per_box"],
            quantity=qty, location_id=self.loc.id, gender=None, is_active=True)
        self.db.add(item)
        self.db.flush()
        self.db.add(StockMovement(item_id=item.id, style=item.style, change_amount=qty, quantity_after=qty,
                                  movement_type=mtype, reason=reason, staff_name=self.actor))
        self.created[target] = item
        return item

    def add(self, target, qty, mtype, extra):
        row = self.row(target)
        if row is None:
            self.create(target, qty, "NEW_ENTRY" if mtype == "STOCK_IN" else mtype, self.reason(extra))
        else:
            self.move(row, qty, mtype, self.reason(extra))

    def out(self, row_id, qty, box_code):
        row = self.row(row_id)
        if row.quantity < qty:   # checked in the plan under the same locks
            raise HTTPException(status_code=409, detail="A row has fewer pieces than a box says. Nothing was changed.")
        self.move(row, -qty, "MOVE_OUT", _reason(self.kind, self.loc.code, self.note,
                                                 f", box {box_code} moved there from here"))
        if row.quantity == 0:   # never leave an active 0-pc row: hidden with a movement, history kept
            self.deactivate(row, _reason(self.kind, self.loc.code, self.note,
                                         f", 0 pcs left after box {box_code} moved (row hidden, history kept)"))

    def deactivate(self, row, reason):
        row.is_active = False
        self.db.add(StockMovement(item_id=row.id, style=row.style, change_amount=0, quantity_after=0,
                                  movement_type="DEACTIVATE", reason=reason, staff_name=self.actor))

    def target_id(self, target):
        return self.created[target].id if isinstance(target, tuple) else target

    def box(self, op, note):
        box = self.db.query(Box).filter(Box.id == op["box_id"]).with_for_update().one()
        if op["relink"]:
            now = func.now()
            targets = dict(op["relink"])
            current = current_lines(self.db, [box.id])[box.id]
            last = self.db.query(func.max(BoxLine.line_no)).filter(BoxLine.box_id == box.id).scalar() or 0
            for ln in current:
                ln.replaced_at, ln.replaced_by = now, self.user_id
            self.db.flush()
            for n, ln in enumerate(current, start=last + 1):
                item_id = self.target_id(targets[ln.id]) if ln.id in targets else ln.item_id
                self.db.add(BoxLine(box_id=box.id, line_no=n, item_id=item_id, style=ln.style, color=ln.color,
                                    size=ln.size, qty=ln.qty, created_by=self.user_id))
        event = op["event"]
        if event in ("MOVED", "FOUND", "MAPPED"):   # MAPPED: a WAITING box goes into stock here
            box.state, box.location_id = "IN_STOCK", self.loc.id
        elif event == "MISSING":
            box.state = "MISSING"
        if event != "COUNTED" or op["relink"]:
            box.updated_at, box.updated_by = func.now(), self.user_id
        from_id = op["from"] if event in ("MOVED", "FOUND") and op["from"] != self.loc.id else None
        self.db.add(BoxEvent(box_id=box.id, event=event, from_location_id=from_id, to_location_id=self.loc.id,
                             created_by=self.user_id, note=note(event)))


def _locked(db, code, plan_hash, make_plan):
    loc = find_location(db, code, for_update=True)   # one apply per spot at a time
    plan = make_plan(loc)
    if plan["plan_hash"] != plan_hash:
        raise HTTPException(status_code=409, detail="Stock or boxes at this spot changed since your preview. "
                                                    "Preview again. Nothing was changed.")
    return loc, plan


def _event_note(kind, loc, note, confirm=False):
    extra = f": {note}" if note else ""

    def text(event):
        return {"MOVED": f"{kind}: moved to {loc.code}", "FOUND": f"{kind}: found at {loc.code}",
                "COUNTED": f"Counted at {loc.code}" + (" (confirmed, no change)" if confirm else ""), "MISSING": f"Not found when {loc.code} was counted",
                "MAPPED": f"Mapped at {loc.code}"}[event] + extra
    return text


def apply_map(db, code: str, raw_lines: list, raw_boxes: list, note: str, plan_hash: str, actor: str,
              user_id: int, kind: str = "Map") -> dict:
    """Caller commits. kind "Move" = the Move screen (boxes only, no MISSING / already-here boxes); kind "Floor map" =
    WAITING boxes only."""
    move_only, waiting_only = kind == "Move", kind == "Floor map"
    loc, plan = _locked(db, code, plan_hash, lambda loc: _plan_map(db, loc, raw_lines, raw_boxes, for_update=True,
                                                                    move_only=move_only, waiting_only=waiting_only))
    if not plan["can_apply"]:
        raise HTTPException(status_code=409, detail="The preview has lines to fix. Nothing was changed.")
    note = (note or "").strip()
    w = _Writer(db, loc, plan["_newrows"], actor, user_id, note, kind)
    for op in plan["_ops"]:
        if op[0] == "OUT":
            w.out(op[1], op[2], op[3])
        else:
            w.add(op[1], op[2], op[3], op[4])
    db.flush()
    text = _event_note(kind, loc, note[:150])
    for op in plan["_box_ops"]:
        w.box(op, text)
    made = []
    for x in plan["_lines"]:
        for _ in range(x["boxes"] or 0):
            number = _next_number(db)
            box = Box(code=f"LPN{number:08d}", number=number, source="SHELF", state="IN_STOCK", location_id=loc.id,
                      created_by=user_id)
            db.add(box)
            db.flush()
            db.add(BoxLine(box_id=box.id, line_no=1, item_id=w.target_id(x["item_id"] or x["_target"]),
                           style=x["style"], color=x["color"], size=x["size"], qty=x["pcs_per_box"],
                           created_by=user_id))
            db.add(BoxEvent(box_id=box.id, event="MAPPED", to_location_id=loc.id, created_by=user_id,
                            note=text("MAPPED")))
            made.append(box.code)
    db.flush()
    return {"code": loc.code, "lines": len(plan["lines"]), "pieces_added": plan["pieces_added"],
            "pieces_moved": plan["pieces_moved"], "boxes_moved": sum(1 for b in plan["boxes"] if b["action"] == "MOVE"),
            "boxes_found": sum(1 for b in plan["boxes"] if b["action"] == "FOUND"),
            "boxes_mapped": sum(1 for b in plan["boxes"] if b["action"] == "MAPPED"), "new_boxes": made}


def apply_count(db, code: str, counts: list, found: list, raw_boxes: list, note: str, plan_hash: str, actor: str,
                role: str, user_id: int, kind: str = "Count", enforce_limit: bool = True, after=None) -> dict:
    """Caller commits. kind "Recount" + enforce_limit False = the floor Recount: the worker's count applies whatever the
    difference; after(loc, plan) then records a review flag when it is big (app/floor_stock.py)."""
    loc, plan = _locked(db, code, plan_hash,
                        lambda loc: _plan_count(db, loc, counts, found, raw_boxes, for_update=True))
    if not plan["ok"]:
        raise HTTPException(status_code=409, detail="The preview has lines to fix. Nothing was changed.")
    if enforce_limit and plan["needs_admin"] and role != "ADMIN":
        raise HTTPException(status_code=403, detail=f"A line differs by more than {COUNT_MANAGER_LIMIT} pcs: an admin "
                                                    f"must apply this count. Nothing was changed.")
    if not plan["changes"] and not plan["confirm_only"]:
        raise HTTPException(status_code=409, detail="The count matches the records and no box was scanned: "
                                                    "nothing to record.")
    note = (note or "").strip()
    w = _Writer(db, loc, plan["_newrows"], actor, user_id, note, kind)
    for op in plan["_ops"]:
        if op[0] == "OUT":
            w.out(op[1], op[2], op[3])
        elif op[0] == "ADD":
            w.add(op[1], op[2], op[3], op[4])
        elif op[0] == "SET":
            row = w.row(op[1])
            if row.quantity != op[2]:
                w.move(row, op[2] - row.quantity, "SET_EXACT", w.reason())
            if op[3]:   # counted 0: row hidden, history kept
                w.deactivate(row, w.reason(", counted 0 (row hidden, history kept)"))
        else:   # SET_NEW: a row this count creates (found loose pieces, or a box whose row is gone)
            row = w.row(op[1])
            if row is None:
                w.create(op[1], op[2], "NEW_ENTRY", w.reason(", found (not on record)"))
            elif row.quantity != op[2]:
                w.move(row, op[2] - row.quantity, "SET_EXACT", w.reason())
    db.flush()
    text = _event_note(kind, loc, note[:150], confirm=plan["confirm_only"])
    for op in plan["_box_ops"]:
        w.box(op, text)
    db.flush()
    extra = after(loc, plan) if after else {}
    return {**extra, "code": loc.code, "changes": plan["changes"], "confirmed": plan["confirm_only"],
            "boxes_counted": sum(1 for b in plan["boxes"] if b["action"] == "COUNTED"),
            "pieces_before": plan["pieces_before"],
            "pieces_counted": plan["pieces_counted"],
            "boxes_missing": [b["code"] for b in plan["not_scanned"]],
            "boxes_moved": sum(1 for b in plan["boxes"] if b["action"] == "MOVE"),
            "boxes_found": sum(1 for b in plan["boxes"] if b["action"] == "FOUND")}
