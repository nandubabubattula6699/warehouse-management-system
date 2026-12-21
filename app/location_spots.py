"""
Part 2 spots from /locations (ADMIN or MANAGER): add spots, switch spots off / on, and download the live layout as the
row-size workbook. The workbook import, stock linking and unlinking stay ADMIN only (app/location_import.py,
app/location_links.py).

  current_layout(db)                     -> each row's rectangle, the wall, special spots, switched-off spots (read only)
  plan_add / apply_add                   -> make one row (or the wall) bigger; every new spot of the rectangle is created
  plan_switch / apply_switch             -> switch storage spots off or on (codes and ranges, as "print many")
  layout_workbook(db)                    -> the live layout as an .xlsx the import reads back with no change

Rules:
  - Add-only, rectangle rule. A row is a rectangle: shelf sections x shelf levels, ground front levels, ground back
    levels; the wall has front and back levels. Spots are added by making it bigger, and every spot of the bigger
    rectangle that does not exist yet is created, so the row-size workbook always describes the spots exactly. A
    smaller number is refused (nothing is removed by an add). A spot that is not there on the floor is switched off.
  - Switch off: storage spots only; refused while the spot has any active stock row (even at 0 pcs: deactivate it
    first) or any IN_STOCK / MISSING box. Switch on: switched-off storage spots. Both need a reason.
  - Never deleted; every change is a location_changes row (CREATE / DEACTIVATE / REACTIVATE) with the user's id and
    a source starting "added on /locations", "switched off on /locations" or "switched on on /locations".
  - Preview first; apply re-plans under the import's advisory lock and refuses unless it is exactly the preview.
  - No stock row, movement or box is changed. Allbirds (Part 1) is not read.
"""
import hashlib
import io
import json
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.location_import import (IMPORT_LOCK, MAX_LEVELS, MAX_ROW, MAX_SECTIONS, OFF_SECTION, SHEET, SOURCE_ADDED,
                                 SOURCE_OFF, SOURCE_ON, SPECIAL_TYPES, RowSizes, last_changes, target_spots)
from app.location_labels import label_order, resolve_selection
from app.models import Box, Location, LocationChange
from app.stock_scan import rows_at

MAX_SWITCH = 500
WALL = "WALL"


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def _lock(db: Session):
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": IMPORT_LOCK})


# ------------------------------------------------------------------------------------------------ the live layout
def _rectangles(locations) -> tuple:
    """(rows, wall): each row's rectangle {row: [sections, levels, ground_front, ground_back]} and the wall
    {"WALL_FRONT": levels, "WALL_BACK": levels}, from every storage spot (switched on or off)."""
    rows, wall = {}, {"WALL_FRONT": 0, "WALL_BACK": 0}
    for loc in locations:
        if loc.location_type != "STORAGE":
            continue
        if loc.area in wall:
            wall[loc.area] = max(wall[loc.area], loc.level_no)
            continue
        r = rows.setdefault(loc.row_no, [0, 0, 0, 0])
        if loc.area == "SHELF":
            r[0], r[1] = max(r[0], loc.section_no), max(r[1], loc.level_no)
        elif loc.area == "GROUND_FRONT":
            r[2] = max(r[2], loc.level_no)
        elif loc.area == "GROUND_BACK":
            r[3] = max(r[3], loc.level_no)
    return rows, wall


def _row_sizes(rows: dict, wall: dict) -> RowSizes:
    rs = RowSizes()
    rs.rows = {r: tuple(v) for r, v in rows.items()}
    rs.wall = {a: n for a, n in wall.items() if n}
    return rs


def current_layout(db: Session) -> dict:
    """READ ONLY: the live layout as the workbook describes it, plus switched-off spots and any gap (a spot inside a
    rectangle that does not exist: the next add or import creates it)."""
    locations = db.query(Location).all()
    rows, wall = _rectangles(locations)
    by_code = {loc.code: loc for loc in locations}
    expected = target_spots(_row_sizes(rows, wall))
    off = sorted((loc for loc in locations if loc.location_type == "STORAGE" and not loc.is_active), key=label_order)
    off_count = {}
    for loc in off:
        key = WALL if loc.row_no is None else loc.row_no
        off_count[key] = off_count.get(key, 0) + 1
    out_rows = []
    for r in sorted(rows):
        s, lv, gf, gb = rows[r]
        out_rows.append({"row": r, "shelf_sections": s, "shelf_levels": lv, "ground_front": gf, "ground_back": gb,
                         "spots": s * lv + gf + gb, "switched_off": off_count.get(r, 0)})
    return {
        "rows": out_rows,
        "wall": {"front": wall["WALL_FRONT"], "back": wall["WALL_BACK"], "switched_off": off_count.get(WALL, 0)},
        "specials": [{"code": c, "exists": c in by_code, "active": bool(c in by_code and by_code[c].is_active)}
                     for c in SPECIAL_TYPES],
        "switched_off": [loc.code for loc in off],
        "gaps": sorted(c for c in expected if c not in by_code),
        "active": sum(1 for loc in locations if loc.is_active),
        "total": len(locations),
    }


# ------------------------------------------------------------------------------------------------ add spots
def _num(value, what, limit, errors) -> int:
    if value is None or str(value).strip() == "":
        return 0
    s = str(value).strip()
    if not s.isdigit() or int(s) > limit:
        errors.append(f"{what}: '{value}' must be a whole number from 0 to {limit}")
        return 0
    return int(s)


def _target(rows: dict, wall: dict, req: dict, errors: list) -> tuple:
    """(row key, before, after) for an add request; problems go to errors."""
    row = str(req.get("row") or "").strip().upper()
    if row == WALL:
        before = (wall["WALL_FRONT"], wall["WALL_BACK"])
        after = (_num(req.get("wall_front"), "Wall front levels", MAX_LEVELS, errors),
                 _num(req.get("wall_back"), "Wall back levels", MAX_LEVELS, errors))
        names = ("Wall front levels", "Wall back levels")
        key = WALL
    else:
        if not row.isdigit() or not 1 <= int(row) <= MAX_ROW:
            errors.append(f"Row must be a row number 1 to {MAX_ROW}, or WALL.")
            return None, None, None
        key = int(row)
        before = tuple(rows.get(key, (0, 0, 0, 0)))
        after = (_num(req.get("shelf_sections"), "Shelf sections", MAX_SECTIONS, errors),
                 _num(req.get("shelf_levels"), "Shelf levels", MAX_LEVELS, errors),
                 _num(req.get("ground_front"), "Ground front levels", MAX_LEVELS, errors),
                 _num(req.get("ground_back"), "Ground back levels", MAX_LEVELS, errors))
        names = ("Shelf sections", "Shelf levels", "Ground front levels", "Ground back levels")
        if bool(after[0]) != bool(after[1]):
            errors.append("Shelf sections and shelf levels must both be 0 or both be above 0.")
    for name, b, a in zip(names, before, after):
        if a < b:
            errors.append(f"{name}: {a} is smaller than today's {b}. Adding never removes spots; "
                          "switch spots off instead.")
    return key, before, after


def plan_add(db: Session, req: dict) -> dict:
    """READ ONLY: the spots a bigger row (or wall) would create."""
    locations = db.query(Location).all()
    rows, wall = _rectangles(locations)
    errors = []
    key, before, after = _target(rows, wall, req, errors)
    create, keep_off = [], []
    if key is not None and not errors:
        if key == WALL:
            new = {"WALL_FRONT": after[0], "WALL_BACK": after[1]}
            spots = target_spots(_row_sizes({}, new))
        else:
            spots = target_spots(_row_sizes({key: after}, {"WALL_FRONT": 0, "WALL_BACK": 0}))
        existing = {loc.code: loc for loc in locations}
        create = sorted((c for c in spots if c not in existing), key=lambda c: label_order(_stub(c, spots[c])))
        keep_off = sorted(c for c in spots if c in existing and not existing[c].is_active)
        if not create:
            errors.append("Nothing to add: every spot of this size already exists.")
    return {"row": key, "before": before, "after": after, "create": create, "switched_off_stay_off": keep_off,
            "errors": errors, "can_apply": not errors and bool(create),
            "plan_hash": _hash(["add", key, before, after, create])}


def _stub(code, attrs):
    from types import SimpleNamespace
    return SimpleNamespace(code=code, **attrs)


def apply_add(db: Session, req: dict, plan_hash: str, user_id: int, actor: str, note: str) -> dict:
    """Create exactly the previewed spots (caller commits); each a CREATE location change."""
    note = (note or "").strip()
    _lock(db)
    plan = plan_add(db, req)
    if plan["errors"]:
        raise HTTPException(status_code=400, detail=" ".join(plan["errors"]) + " Nothing was changed.")
    if plan["plan_hash"] != plan_hash:
        raise HTTPException(status_code=409, detail="The locations changed since this preview. Preview again: "
                                                    "nothing was changed.")
    row = plan["row"]
    if row == WALL:
        spots = target_spots(_row_sizes({}, {"WALL_FRONT": plan["after"][0], "WALL_BACK": plan["after"][1]}))
    else:
        spots = target_spots(_row_sizes({row: plan["after"]}, {}))
    source = f"{SOURCE_ADDED} by {actor}" + (f": {note}" if note else "")
    made = []
    for code in plan["create"]:
        loc = Location(code=code, created_by=user_id, **spots[code])
        db.add(loc)
        made.append(loc)
    db.flush()
    for loc in made:
        db.add(LocationChange(location_id=loc.id, action="CREATE", source=source[:255], changed_by=user_id))
    db.flush()
    return {"created": len(made), "codes": plan["create"]}


# ------------------------------------------------------------------------------------------------ switch off / on
def _holds(db: Session, loc: Location) -> str:
    """Why a spot cannot be switched off ('' when it can)."""
    why = []
    items = rows_at(db, loc)
    if items:
        why.append(f"{len(items)} active stock row(s), {sum(i.quantity for i in items)} pcs")
    boxes = db.query(func.count(Box.id)).filter(Box.location_id == loc.id,
                                                Box.state.in_(("IN_STOCK", "MISSING"))).scalar()
    if boxes:
        why.append(f"{boxes} box(es) recorded here")
    return "; ".join(why)


def plan_switch(db: Session, spec: str, on: bool) -> dict:
    """READ ONLY: which spots of a selection (codes and ranges) would be switched off (on=False) or on."""
    locations = db.query(Location).all()
    sel = resolve_selection(spec, locations)      # same codes and ranges as "print many"; it splits on / off spots
    picked = {x.code for x in sel["print"]} | set(sel["inactive"])
    chosen = sorted((x for x in locations if x.code in picked), key=label_order)
    errors = sel["errors"]
    special = [x.code for x in chosen if x.location_type != "STORAGE"]
    chosen = [x for x in chosen if x.location_type == "STORAGE"]
    will = [x for x in chosen if bool(x.is_active) != on]
    already = [x.code for x in chosen if bool(x.is_active) == on]
    blocked = []
    if not on:
        for x in will:
            why = _holds(db, x)
            if why:
                blocked.append(f"{x.code}: {why}")
    problems = list(errors)
    if special:
        problems.append("Special spots (" + ", ".join(special) + ") are kept or dropped in the row-size workbook, "
                        "not switched here.")
    if len(will) > MAX_SWITCH:
        problems.append(f"{len(will)} spots: at most {MAX_SWITCH} at a time.")
    codes = [x.code for x in will]
    return {"on": on, "switch": codes, "already": already, "missing": sel["missing"], "blocked": blocked,
            "errors": problems, "can_apply": bool(codes) and not problems and not blocked,
            "plan_hash": _hash(["switch", on, codes])}


def apply_switch(db: Session, spec: str, on: bool, plan_hash: str, user_id: int, actor: str, reason: str) -> dict:
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise HTTPException(status_code=400, detail="A reason is needed (at least 3 characters). Nothing was changed.")
    _lock(db)
    plan = plan_switch(db, spec, on)
    if plan["errors"] or plan["blocked"]:
        raise HTTPException(status_code=409, detail="Refused, nothing was changed: "
                                                    + "; ".join((plan["errors"] + plan["blocked"])[:10]))
    if plan["plan_hash"] != plan_hash or not plan["switch"]:
        raise HTTPException(status_code=409, detail="The locations changed since this preview. Preview again: "
                                                    "nothing was changed.")
    locs = (db.query(Location).filter(Location.code.in_(plan["switch"])).with_for_update().all())
    source = f"{SOURCE_ON if on else SOURCE_OFF} by {actor}: {reason}"
    for loc in locs:
        loc.is_active = on
        loc.updated_by = user_id
        loc.updated_at = func.now()
        loc.row_version = Location.row_version + 1
        db.add(LocationChange(location_id=loc.id, action="REACTIVATE" if on else "DEACTIVATE", source=source[:255],
                              changed_by=user_id))
    db.flush()
    return {"switched": len(locs), "on": on, "codes": plan["switch"]}


# ------------------------------------------------------------------------------------------------ layout download
HEADER = ["Row", "Shelf sections (count)", "Shelf levels", "Ground front levels", "Ground back levels",
          "Spots this creates", "What the data shows", "Unsure? (why)", "Confirmed: OK or correction"]


def layout_workbook(db: Session) -> bytes:
    """The live layout in the row-size workbook format (sheet 'Row sizes (fill in)'), every line marked OK because it
    is what the system has now. Importing it unchanged changes nothing. Switched-off spots are listed in their own
    section so an import keeps them off."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    locations = db.query(Location).all()
    rows, wall = _rectangles(locations)
    by_code = {loc.code: loc for loc in locations}
    off = sorted((x for x in locations if x.location_type == "STORAGE" and not x.is_active), key=label_order)
    last = last_changes(db, [x.id for x in off])
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    bold = Font(bold=True)
    ws.append([f"Part 2 row sizes - live layout downloaded {stamp}"])
    ws.append(["Every line is the layout the WMS has now, marked OK. Change a number (bigger adds spots, smaller "
               "switches spots off), check it, keep OK in the last column, then import it on /locations (admin)."])
    ws.append(["Codes: shelf R<row>-S<section>-L<level>, ground R<row>-GF-L<level> / R<row>-GB-L<level>, wall "
               "W-SF-L<level> / W-SB-L<level>. Spots under 'Switched off spots' exist but stay switched off."])
    ws.append([])
    ws.append(HEADER)
    ws[ws.max_row][0].font = bold
    for r in sorted(rows):
        s, lv, gf, gb = rows[r]
        ws.append([r, s, lv, gf, gb, s * lv + gf + gb, f"live {stamp}", "", "OK"])
    ws.append([])
    ws.append(["Wall (no section numbers)", "Levels", None, None, None, "Spots", "data", "unsure",
               "Confirmed: OK or correction"])
    ws.append(["Wall front (W-SF-L<level>)", wall["WALL_FRONT"], None, None, None, wall["WALL_FRONT"], "", "", "OK"])
    ws.append(["Wall back (W-SB-L<level>)", wall["WALL_BACK"], None, None, None, wall["WALL_BACK"], "", "", "OK"])
    ws.append([])
    ws.append(["Special spots", "Keep? (Y/N)", None, None, None, "Spots", "Purpose", None, "Confirmed: OK or correction"])
    for code in SPECIAL_TYPES:
        keep = code in by_code and by_code[code].is_active
        ws.append([code, "Y" if keep else "N", None, None, None, 1 if keep else 0, SPECIAL_TYPES[code].title(), None,
                   "OK"])
    ws.append([])
    ws.append([OFF_SECTION, "Last change", None, None, None, None, None, None, "Confirmed: OK or correction"])
    for loc in off:
        ws.append([loc.code, (last.get(loc.id) or ("", ""))[1], None, None, None, None, None, None, "OK"])
    ws.append(["(one spot code per line; it must be inside the rows above)"])
    ws.append([])
    total = sum(s * lv + gf + gb for s, lv, gf, gb in rows.values()) + wall["WALL_FRONT"] + wall["WALL_BACK"]
    ws.append(["TOTAL spots", None, None, None, None, total, f"{len(off)} switched off"])
    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["G"].width = 28
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
