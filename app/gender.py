"""
Gender for Allbirds (Part 1) rows: stored MEN / WOMEN (or empty), shown Men / Women (migration 0004a).
Part 2 rows never have a gender (DB check).

  parse_gender(value)            typed / uploaded value -> 'MEN' | 'WOMEN' | None; anything else is refused (400)
  gender_label(value)            'MEN' -> 'Men' (exports, pages)
  plan_gender_import / apply_gender_import
                                 the recount gender map (row_id, style, size, line, section, level, men_women) ->
                                 preview (read only) -> apply exactly that preview, one 0-pc GENDER_SET movement per row
"""
import csv
import hashlib
import io
import json

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

GENDERS = {"MEN": "MEN", "M": "MEN", "MAN": "MEN", "MALE": "MEN", "MENS": "MEN", "MEN'S": "MEN",
           "WOMEN": "WOMEN", "W": "WOMEN", "WOMAN": "WOMEN", "FEMALE": "WOMEN", "WOMENS": "WOMEN", "WOMEN'S": "WOMEN"}
LABELS = {"MEN": "Men", "WOMEN": "Women"}
IMPORT_LOCK = "allbirds_gender_import"
MAP_COLUMNS = ("row_id", "style", "size", "line", "section", "level", "men_women")


def parse_gender(value, where: str = ""):
    """'Men', 'm', 'WOMEN', ... -> 'MEN' / 'WOMEN'; empty -> None. Anything else is refused, never guessed."""
    v = " ".join(str(value or "").split()).upper()
    if not v or v in ("-", "—"):
        return None
    if v not in GENDERS:
        raise HTTPException(status_code=400, detail=f"{where}gender '{value}' is not Men or Women (or empty).")
    return GENDERS[v]


def gender_label(value) -> str:
    return LABELS.get(value or "", "")


def require_part1(warehouse_part: str, gender, where: str = ""):
    if gender and warehouse_part != "PART_1":
        raise HTTPException(status_code=400, detail=f"{where}gender is only for Allbirds (Part 1) rows. Nothing was saved.")


# ----------------------------------------------------------------------------- import from the recount map
def _up(v) -> str:
    return " ".join(str(v or "").split()).upper()


def read_map(data: bytes) -> list:
    try:
        text_ = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="The gender map must be a UTF-8 CSV file.")
    rows = list(csv.DictReader(io.StringIO(text_)))
    if not rows or any(c not in rows[0] for c in MAP_COLUMNS):
        raise HTTPException(status_code=400, detail=f"The gender map needs the columns {', '.join(MAP_COLUMNS)}.")
    return rows


def plan_gender_import(db: Session, map_rows: list) -> dict:
    """READ ONLY. Every map line is checked against the live row with that id: exists, active, Allbirds, same style,
    size and location. Lines with an empty men_women are left alone. Rows that already have that gender are fine as they
    are. Rows that already have the OTHER gender, and every mismatch, are listed and skipped: nothing is guessed."""
    from app.models import InventoryItem
    errors, ids = [], []
    for n, r in enumerate(map_rows, start=2):
        rid = str(r.get("row_id") or "").strip()
        if not rid.isdigit():
            errors.append(f"line {n}: row_id '{rid}' is not a number")
        else:
            ids.append(int(rid))
    if errors:
        raise HTTPException(status_code=400, detail="Gender map not read: " + "; ".join(errors[:10]))
    if len(set(ids)) != len(ids):
        raise HTTPException(status_code=400, detail="Gender map not read: a row_id appears twice.")
    items = {i.id: i for i in db.query(InventoryItem).filter(InventoryItem.id.in_(ids))} if ids else {}
    will_set, already, empty, skipped = [], [], 0, []
    for n, r in enumerate(map_rows, start=2):
        rid = int(r["row_id"])
        try:
            want = parse_gender(r.get("men_women"), where=f"line {n}: ")
        except HTTPException as e:
            skipped.append({"row_id": rid, "why": e.detail})
            continue
        if want is None:
            empty += 1
            continue
        it = items.get(rid)
        why = None
        if it is None:
            why = "row not found"
        elif not it.is_active:
            why = "row is deactivated"
        elif it.warehouse_part != "PART_1":
            why = "not an Allbirds row"
        elif (_up(it.style), _up(it.size)) != (_up(r["style"]), _up(r["size"])):
            why = f"row is now {it.style} size {it.size}, the map says {r['style']} size {r['size']}"
        elif (_up(it.line), _up(it.section), _up(it.level)) != (_up(r["line"]), _up(r["section"]), _up(r["level"])):
            why = f"row is now at {it.line}/{it.section}/{it.level}, the map says {r['line']}/{r['section']}/{r['level']}"
        elif it.gender and it.gender != want:
            why = f"row already has gender {gender_label(it.gender)}, the map says {gender_label(want)}"
        if why:
            skipped.append({"row_id": rid, "style": r["style"], "size": r["size"], "why": why})
        elif it.gender == want:
            already.append(rid)
        else:
            will_set.append({"row_id": rid, "gender": want, "style": it.style, "size": it.size, "quantity": it.quantity})
    plan_hash = hashlib.sha256(json.dumps([[x["row_id"], x["gender"]] for x in will_set], separators=(",", ":"))
                               .encode()).hexdigest()
    return {"map_lines": len(map_rows), "will_set": len(will_set), "already_set": len(already), "empty_in_map": empty,
            "skipped": skipped, "men": sum(x["gender"] == "MEN" for x in will_set),
            "women": sum(x["gender"] == "WOMEN" for x in will_set), "plan_hash": plan_hash,
            "can_apply": bool(will_set), "_rows": will_set}


def apply_gender_import(db: Session, map_rows: list, plan_hash: str, actor: str, source: str) -> dict:
    """Caller commits. Sets gender on exactly the previewed rows, each with a 0-pc GENDER_SET movement."""
    from app.models import InventoryItem, StockMovement
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": IMPORT_LOCK})
    ids = [int(r["row_id"]) for r in map_rows if str(r.get("row_id") or "").strip().isdigit()]
    if ids:
        db.query(InventoryItem).filter(InventoryItem.id.in_(ids)).order_by(InventoryItem.id).with_for_update().all()
    plan = plan_gender_import(db, map_rows)
    if plan["plan_hash"] != plan_hash:
        raise HTTPException(status_code=409, detail="The rows changed since this preview (or another file was sent). "
                                                    "Preview again: nothing was changed.")
    if not plan["_rows"]:
        raise HTTPException(status_code=400, detail="Nothing to set.")
    want = {x["row_id"]: x["gender"] for x in plan["_rows"]}
    items = db.query(InventoryItem).filter(InventoryItem.id.in_(list(want))).order_by(InventoryItem.id).all()
    for it in items:
        it.gender = want[it.id]
        db.add(StockMovement(item_id=it.id, style=it.style, change_amount=0, quantity_after=it.quantity,
                             movement_type="GENDER_SET", staff_name=actor,
                             reason=f"Gender set to {gender_label(it.gender)} ({source})"[:255]))
    db.flush()
    return {"set": len(items), "men": plan["men"], "women": plan["women"], "already_set": plan["already_set"],
            "empty_in_map": plan["empty_in_map"], "skipped": len(plan["skipped"])}
