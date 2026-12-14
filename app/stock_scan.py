"""
Shared helpers for Map location / Count location (/stock-scan, ADMIN or MANAGER). The Map and Count plans and their
apply (with boxes) are in app/box_stock.py. Scan a Part 2 storage spot, then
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

from app.location_engine import classify_brand_and_part
from app.location_labels import AREA_TEXT, describe, normalize_scan
from app.models import InventoryItem, Location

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
    """Spot + its active rows. blind=True (count): no quantities, no totals and no box list (the counter scans every
    box there). Map also gets the pieces in boxes per row and the boxes recorded here."""
    from app.boxes import boxed_by_item, boxes_at   # app.boxes imports this module
    loc = find_location(db, code)
    items = rows_at(db, loc)
    out = {"code": loc.code, "description": describe(loc), "area": AREA_TEXT.get(loc.area),
           "rows": [_row_view(i, not blind) for i in items]}
    if not blind:
        boxed = boxed_by_item(db, [i.id for i in items])
        for r in out["rows"]:
            r["in_boxes"] = boxed.get(r["id"], 0)
        out["pieces"] = sum(i.quantity for i in items)
        out["boxes"] = boxes_at(db, loc)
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


# ----------------------------------------------------------------------------------------------------- reasons
def _reason(kind: str, code: str, note: str, extra: str = "") -> str:
    text = f"{kind} {code}{extra}"
    note = (note or "").strip()
    return (f"{text}: {note}" if note else text)[:255]
