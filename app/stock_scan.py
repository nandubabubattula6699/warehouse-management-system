"""
Map location / Count location (/stock-scan, ADMIN or MANAGER): scan a Part 2 storage spot, then
  - Map:   add stock lines to it. Same style/color/size/pack size already active there -> pieces are added to that
           row (STOCK_IN); otherwise a new row (NEW_ENTRY). Never a duplicate row.
  - Count: blind count of every active row there (the counter sees no quantities until the preview), plus lines
           found that are not on record. Changed rows are SET to the count (SET_EXACT); rows counted 0 are set to 0
           and deactivated (history kept); found lines become new rows (NEW_ENTRY).
Rules: Part 2 only, Allbirds styles refused, nothing deleted, every change is a stock movement with the logged-in user.
Preview first; apply recomputes the plan under row locks and refuses if anything at the spot changed since the
preview (plan hash). A MANAGER may apply a count only if every line differs by at most COUNT_MANAGER_LIMIT pcs;
bigger differences need an ADMIN (the admin applying it is the approval).
"""
import hashlib
import json

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.location_engine import build_location_info, classify_brand_and_part
from app.location_labels import AREA_TEXT, describe, normalize_scan
from app.models import InventoryItem, Location, StockMovement

COUNT_MANAGER_LIMIT = 10      # pcs per line a MANAGER may change in a count; more needs an ADMIN
MAX_LINES = 200
MAX_QTY = 100000
MAX_PACK = 10000


def location_coords(loc: Location):
    """(row_pos, section, level) as Part 2 stock rows store them, or None for special spots (R-RECEIVING ...)."""
    if loc.area == "SHELF":
        return str(loc.row_no), str(loc.section_no), str(loc.level_no)
    if loc.area in ("GROUND_FRONT", "GROUND_BACK"):
        return str(loc.row_no), "FRONT" if loc.area == "GROUND_FRONT" else "BACK", str(loc.level_no)
    if loc.area in ("WALL_FRONT", "WALL_BACK"):
        return "WALL", "FRONT" if loc.area == "WALL_FRONT" else "BACK", str(loc.level_no)
    return None


def rows_at(db: Session, loc: Location, for_update: bool = False):
    """Active Part 2 stock rows at a spot: linked to it, or (until every row is linked) on its row/section/level."""
    match = InventoryItem.location_id == loc.id
    coords = location_coords(loc)
    if coords:
        match = or_(match, (func.upper(func.trim(InventoryItem.row_pos)) == coords[0])
                    & (func.upper(func.trim(InventoryItem.section)) == coords[1])
                    & (func.trim(InventoryItem.level) == coords[2]))
    q = (db.query(InventoryItem)
         .filter(InventoryItem.warehouse_part == "PART_2", InventoryItem.is_active.is_(True), match)
         .order_by(InventoryItem.style.asc(), InventoryItem.color.asc(), InventoryItem.size.asc(), InventoryItem.id))
    return q.with_for_update().all() if for_update else q.all()


def find_location(db: Session, code: str, for_update: bool = False) -> Location:
    """The active storage spot for a scanned/typed code; 404 / 409 with a plain message otherwise."""
    c = normalize_scan(code)
    q = db.query(Location).filter(Location.code == c)
    loc = (q.with_for_update() if for_update else q).first()
    if not loc:
        raise HTTPException(status_code=404, detail=f"Location '{c}' not found.")
    if not loc.is_active:
        raise HTTPException(status_code=409, detail=f"Location {loc.code} is deactivated. Nothing can be added or counted there.")
    if not location_coords(loc):
        raise HTTPException(status_code=409, detail=f"{loc.code} is a special spot. Map and Count work on shelf, ground "
                                                    f"and wall spots only.")
    return loc


def _key(style, color, size):
    return ((style or "").strip().upper(), ((color or "").strip() or "STANDARD").upper(),
            ((size or "").strip() or "OS").upper())


def _row_view(i: InventoryItem, with_qty: bool) -> dict:
    d = {"id": i.id, "style": i.style, "color": i.color, "size": i.size, "pcs_per_box": i.pcs_per_box,
         "box_num": i.box_num}
    if with_qty:
        d["quantity"] = i.quantity
    return d


def location_view(db: Session, code: str, blind: bool) -> dict:
    """Spot + its active rows. blind=True (count): no quantities and no totals."""
    loc = find_location(db, code)
    items = rows_at(db, loc)
    out = {"code": loc.code, "description": describe(loc), "area": AREA_TEXT.get(loc.area),
           "rows": [_row_view(i, not blind) for i in items]}
    if not blind:
        out["pieces"] = sum(i.quantity for i in items)
    return out


def _int(v, lo, hi):
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise ValueError
    n = int(v)
    if isinstance(v, float) and v != n:
        raise ValueError
    if not lo <= n <= hi:
        raise ValueError
    return n


def _clean_line(raw: dict, coords) -> tuple[dict, list]:
    """A typed stock line -> (clean line, errors). Never guesses: anything unclear is an error for a person to fix."""
    errors = []
    style, color, size = _key(raw.get("style"), raw.get("color"), raw.get("size"))
    if not style:
        errors.append("Style is missing.")
    elif len(style) > 100 or len(color) > 100 or len(size) > 50:
        errors.append("Style, color or size is too long.")
    try:
        qty = _int(raw.get("quantity"), 1, MAX_QTY)
        if qty is None:
            errors.append("Quantity is missing.")
    except (TypeError, ValueError):
        qty = None
        errors.append(f"Quantity must be a whole number from 1 to {MAX_QTY}.")
    try:
        pack = _int(raw.get("pcs_per_box"), 1, MAX_PACK)
    except (TypeError, ValueError):
        pack = None
        errors.append(f"Pcs/box must be empty or a whole number from 1 to {MAX_PACK}.")
    brand = None
    if style:
        _, brand, _ = classify_brand_and_part(style, row_pos=coords[0], section=coords[1])
        if brand == "ALLBIRDS":
            errors.append(f"{style} is an Allbirds style (Part 1, Lines). Allbirds stock is not changed here.")
    return {"style": style, "color": color, "size": size, "pcs_per_box": pack, "quantity": qty, "brand": brand}, errors


def _plan_hash(loc: Location, items, lines) -> str:
    snap = [[i.id, i.quantity, i.style, i.color, i.size, i.pcs_per_box, i.location_id] for i in items]
    blob = json.dumps({"loc": [loc.id, loc.code], "rows": snap, "lines": lines}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _check_count(n: int):
    if n > MAX_LINES:
        raise HTTPException(status_code=400, detail=f"At most {MAX_LINES} lines at a time. Nothing was changed.")


# ----------------------------------------------------------------------------------------------------- Map
def plan_map(db: Session, loc: Location, raw_lines: list, for_update: bool = False) -> dict:
    _check_count(len(raw_lines))
    coords = location_coords(loc)
    items = rows_at(db, loc, for_update)
    lines, seen = [], set()
    for raw in raw_lines:
        line, errors = _clean_line(raw, coords)
        line.update({"action": None, "item_id": None, "before": None, "after": None})
        k = _key(line["style"], line["color"], line["size"]) + (line["pcs_per_box"],)
        if line["style"] and k in seen:
            errors.append("This line is listed twice. Put the pieces on one line.")
        seen.add(k)
        same = [i for i in items if _key(i.style, i.color, i.size) == k[:3]]
        if not errors:
            if line["pcs_per_box"] is not None:
                hit = [i for i in same if i.pcs_per_box == line["pcs_per_box"]]
            else:
                hit = same
            if len(hit) == 1:
                row = hit[0]
                line.update({"action": "ADD_TO_ROW", "item_id": row.id, "before": row.quantity,
                             "after": row.quantity + line["quantity"], "pcs_per_box": row.pcs_per_box})
            elif len(hit) > 1:
                errors.append("This item is here with several pack sizes. Enter the pcs/box of the row to add to.")
            elif same:
                packs = ", ".join(str(i.pcs_per_box) if i.pcs_per_box else "none" for i in same)
                errors.append(f"This item is already here with pcs/box {packs}. Use that pack size, or fix the row "
                              f"on the Manage page first.")
            else:
                line.update({"action": "NEW_ROW", "before": 0, "after": line["quantity"]})
        line["errors"] = errors
        lines.append(line)
    targets = [x["item_id"] for x in lines if x["item_id"]]
    for x in lines:
        if x["item_id"] and targets.count(x["item_id"]) > 1:
            x["errors"].append("Two lines add to the same row. Put the pieces on one line.")
    can = bool(lines) and not any(x["errors"] for x in lines)
    return {"code": loc.code, "description": describe(loc), "lines": lines,
            "errors": sum(1 for x in lines if x["errors"]), "pieces_added": sum(x["quantity"] or 0 for x in lines),
            "can_apply": can, "plan_hash": _plan_hash(loc, items, lines)}


# ----------------------------------------------------------------------------------------------------- Count
def plan_count(db: Session, loc: Location, counts: list, found: list, for_update: bool = False) -> dict:
    _check_count(len(counts) + len(found))
    coords = location_coords(loc)
    items = rows_at(db, loc, for_update)
    by_id = {i.id: i for i in items}
    problems, lines, counted_ids = [], [], set()
    for c in counts:
        errors = []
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
            if n is None:
                errors.append("Enter the count (0 if none are there).")
        except (TypeError, ValueError):
            n = None
            errors.append(f"The count must be a whole number from 0 to {MAX_QTY}.")
        line = {"kind": "ROW", "item_id": row.id, "style": row.style, "color": row.color, "size": row.size,
                "pcs_per_box": row.pcs_per_box, "before": row.quantity, "counted": n, "diff": None, "action": None}
        if not errors:
            line["diff"] = n - row.quantity
            line["action"] = ("DEACTIVATE" if n == 0 and row.quantity == 0 else "SET_ZERO_DEACTIVATE" if n == 0
                              else "NO_CHANGE" if n == row.quantity else "SET")
        line["errors"] = errors
        lines.append(line)
    missing = [i for i in items if i.id not in counted_ids]
    if missing:
        problems.append(f"{len(missing)} row(s) at this spot were not counted (added since you started?). Reload the "
                        f"spot and count again.")
    seen = set()
    for raw in found:
        line, errors = _clean_line(raw, coords)
        k = _key(line["style"], line["color"], line["size"])
        if line["style"] and any(_key(i.style, i.color, i.size) == k for i in items):
            errors.append("This item is already on record here: count it in the list above.")
        elif line["style"] and k in seen:
            errors.append("This found item is listed twice. Put the pieces on one line.")
        seen.add(k)
        lines.append({"kind": "FOUND", "item_id": None, "style": line["style"], "color": line["color"],
                      "size": line["size"], "pcs_per_box": line["pcs_per_box"], "brand": line["brand"], "before": 0,
                      "counted": line["quantity"], "diff": line["quantity"],
                      "action": None if errors else "NEW_ROW", "errors": errors})
    for x in lines:
        x["goes_down"] = x["diff"] is not None and x["diff"] < 0
        x["big"] = x["diff"] is not None and abs(x["diff"]) > COUNT_MANAGER_LIMIT
    ok = not problems and not any(x["errors"] for x in lines)
    changes = sum(1 for x in lines if x["action"] not in (None, "NO_CHANGE"))
    return {"code": loc.code, "description": describe(loc), "lines": lines, "problems": problems,
            "errors": sum(1 for x in lines if x["errors"]), "changes": changes,
            "pieces_before": sum(x["before"] for x in lines if x["kind"] == "ROW"),
            "pieces_counted": sum(x["counted"] or 0 for x in lines),
            "needs_admin": any(x["big"] for x in lines), "limit": COUNT_MANAGER_LIMIT,
            "ok": ok, "plan_hash": _plan_hash(loc, items, lines)}


def count_can_apply(plan: dict, role: str) -> bool:
    return plan["ok"] and plan["changes"] > 0 and (role == "ADMIN" or not plan["needs_admin"])


# ----------------------------------------------------------------------------------------------------- apply
def _reason(kind: str, code: str, note: str, extra: str = "") -> str:
    text = f"{kind} {code}{extra}"
    note = (note or "").strip()
    return (f"{text}: {note}" if note else text)[:255]


def _new_row(db: Session, loc: Location, line: dict, actor: str, reason: str) -> InventoryItem:
    row_pos, section, level = location_coords(loc)
    info = build_location_info(style=line["style"], row_pos=row_pos, section=section, level=level)
    if info["warehouse_part"] != "PART_2" or info["brand"] == "ALLBIRDS":   # checked in the plan; never write Part 1
        raise HTTPException(status_code=409, detail="Part 2 only. Nothing was changed.")
    item = InventoryItem(
        style=line["style"], brand=info["brand"], warehouse_part="PART_2", placement_type=info["placement_type"],
        color=line["color"], size=line["size"], row_pos=info["row_pos"], section=info["section"],
        level=info["level"], location_code=info["location_code"], location=info["location"],
        pcs_per_box=line["pcs_per_box"], quantity=line["quantity"] if "quantity" in line else line["counted"],
        location_id=loc.id, gender=None, is_active=True,
    )
    db.add(item)
    db.flush()
    db.add(StockMovement(item_id=item.id, style=item.style, change_amount=item.quantity, quantity_after=item.quantity,
                         movement_type="NEW_ENTRY", reason=reason, staff_name=actor))
    return item


def _locked_plan(db: Session, code: str, plan_hash: str, make_plan):
    loc = find_location(db, code, for_update=True)   # one apply per spot at a time
    plan = make_plan(loc)
    if plan["plan_hash"] != plan_hash:
        raise HTTPException(status_code=409, detail="Stock at this spot changed since your preview. Preview again. "
                                                    "Nothing was changed.")
    return loc, plan


def apply_map(db: Session, code: str, raw_lines: list, note: str, plan_hash: str, actor: str) -> dict:
    """Caller commits."""
    loc, plan = _locked_plan(db, code, plan_hash, lambda loc: plan_map(db, loc, raw_lines, for_update=True))
    if not plan["can_apply"]:
        raise HTTPException(status_code=409, detail="The preview has lines to fix. Nothing was changed.")
    reason = _reason("Map", loc.code, note)
    for line in plan["lines"]:
        if line["action"] == "ADD_TO_ROW":
            row = db.query(InventoryItem).filter(InventoryItem.id == line["item_id"]).with_for_update().one()
            row.quantity = row.quantity + line["quantity"]
            db.add(StockMovement(item_id=row.id, style=row.style, change_amount=line["quantity"],
                                 quantity_after=row.quantity, movement_type="STOCK_IN", reason=reason,
                                 staff_name=actor))
        else:
            _new_row(db, loc, line, actor, reason)
    return {"code": loc.code, "lines": len(plan["lines"]), "pieces_added": plan["pieces_added"]}


def apply_count(db: Session, code: str, counts: list, found: list, note: str, plan_hash: str, actor: str,
                role: str) -> dict:
    """Caller commits."""
    loc, plan = _locked_plan(db, code, plan_hash, lambda loc: plan_count(db, loc, counts, found, for_update=True))
    if not plan["ok"]:
        raise HTTPException(status_code=409, detail="The preview has lines to fix. Nothing was changed.")
    if plan["needs_admin"] and role != "ADMIN":
        raise HTTPException(status_code=403, detail=f"A line differs by more than {COUNT_MANAGER_LIMIT} pcs: an admin "
                                                    f"must apply this count. Nothing was changed.")
    if not plan["changes"]:
        raise HTTPException(status_code=409, detail="The count matches the records: nothing to change.")
    reason = _reason("Count", loc.code, note)
    for line in plan["lines"]:
        action = line["action"]
        if action == "NO_CHANGE":
            continue
        if action == "NEW_ROW":
            _new_row(db, loc, line, actor, _reason("Count", loc.code, note, ", found (not on record)"))
            continue
        row = db.query(InventoryItem).filter(InventoryItem.id == line["item_id"]).with_for_update().one()
        if action in ("SET", "SET_ZERO_DEACTIVATE"):
            delta = line["counted"] - row.quantity
            row.quantity = line["counted"]
            db.add(StockMovement(item_id=row.id, style=row.style, change_amount=delta, quantity_after=row.quantity,
                                 movement_type="SET_EXACT", reason=reason, staff_name=actor))
        if action in ("SET_ZERO_DEACTIVATE", "DEACTIVATE"):
            row.is_active = False
            db.add(StockMovement(item_id=row.id, style=row.style, change_amount=0, quantity_after=0,
                                 movement_type="DEACTIVATE",
                                 reason=_reason("Count", loc.code, note, ", counted 0 (row hidden, history kept)"),
                                 staff_name=actor))
    return {"code": loc.code, "changes": plan["changes"], "pieces_before": plan["pieces_before"],
            "pieces_counted": plan["pieces_counted"]}
