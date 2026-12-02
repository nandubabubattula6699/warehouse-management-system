"""Gender for Allbirds rows (migration 0004a): MEN / WOMEN or empty, Part 1 only, every change recorded."""
import base64

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from app.gender import parse_gender
from app.models import InventoryItem, StockMovement
from tests.test_active_slots import _p1, _p2

MAP_HEADER = "row_id,style,size,line,section,level,location,men_women\n"


def _row_payload(item, **over):
    body = {"style": item.style, "color": item.color, "size": item.size, "line": item.line, "section": item.section,
            "level": item.level, "row_pos": item.row_pos, "box_num": item.box_num, "pcs_per_box": item.pcs_per_box,
            "quantity": item.quantity}
    body.update(over)
    return body


def _map(lines):
    data = MAP_HEADER + "".join(",".join(str(v) for v in ln) + "\n" for ln in lines)
    return {"filename": "gender_map.csv", "data_base64": base64.b64encode(data.encode()).decode()}


def _line(item, gender, **over):
    v = {"row_id": item.id, "style": item.style, "size": item.size, "line": item.line, "section": item.section,
         "level": item.level, "location": "x", "men_women": gender}
    v.update(over)
    return [v[k] for k in ("row_id", "style", "size", "line", "section", "level", "location", "men_women")]


def _moves(db, item_id, kind):
    return db.query(StockMovement).filter_by(item_id=item_id, movement_type=kind).order_by(StockMovement.id).all()


# ----------------------------------------------------------------------------- values and DB checks
@pytest.mark.parametrize("raw,want", [("Men", "MEN"), (" m ", "MEN"), ("MEN", "MEN"), ("women", "WOMEN"),
                                      ("W", "WOMEN"), ("", None), (None, None), ("  ", None)])
def test_parse_gender(raw, want):
    assert parse_gender(raw) == want


@pytest.mark.parametrize("raw", ["Unisex", "Kids", "MW", "0"])
def test_parse_gender_refuses_anything_else(raw):
    with pytest.raises(HTTPException) as e:
        parse_gender(raw)
    assert e.value.status_code == 400


def test_db_refuses_gender_on_part2_and_unknown_values(db):
    p2 = _p2(db)
    p2.gender = "MEN"
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    p1 = _p1(db)
    p1.gender = "Men"
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ----------------------------------------------------------------------------- Manage: edit one row
def test_edit_sets_and_clears_gender_with_a_recorded_movement(manager, db):
    item = _p1(db)
    r = manager.put(f"/api/items/{item.id}", json=_row_payload(item, gender="Women"))
    assert r.status_code == 200, r.text
    assert r.json()["gender"] == "WOMEN"
    edit = _moves(db, item.id, "ROW_EDIT")[-1]
    assert edit.change_amount == 0 and "gender empty -> Women" in edit.reason and edit.staff_name == "Mgrtest Person"

    # Left out = unchanged (older pages, other edits)
    r = manager.put(f"/api/items/{item.id}", json=_row_payload(item, quantity=19))
    assert r.status_code == 200 and r.json()["gender"] == "WOMEN"
    assert "gender" not in _moves(db, item.id, "ROW_EDIT")[-1].reason

    r = manager.put(f"/api/items/{item.id}", json=_row_payload(item, quantity=19, gender=""))
    assert r.status_code == 200 and r.json()["gender"] is None
    assert "gender Women -> empty" in _moves(db, item.id, "ROW_EDIT")[-1].reason


def test_edit_refuses_unclear_gender_and_part2_gender(manager, db):
    item = _p1(db)
    r = manager.put(f"/api/items/{item.id}", json=_row_payload(item, gender="Unisex", quantity=5))
    assert r.status_code == 400
    db.expire_all()
    assert db.get(InventoryItem, item.id).quantity == 20 and not _moves(db, item.id, "ROW_EDIT")

    p2 = _p2(db)
    r = manager.put(f"/api/items/{p2.id}", json=_row_payload(p2, gender="Men"))
    assert r.status_code == 400 and "only for Allbirds" in r.json()["detail"]
    db.expire_all()
    assert db.get(InventoryItem, p2.id).gender is None and not _moves(db, p2.id, "ROW_EDIT")


def test_edit_moving_a_gendered_row_to_part2_is_refused(manager, db):
    item = _p1(db)
    item.gender = "MEN"
    db.commit()
    body = _row_payload(item, line=None, row_pos="4", section="21", level="1")  # gender left out = kept
    r = manager.put(f"/api/items/{item.id}", json=body)
    assert r.status_code == 400
    db.expire_all()
    assert db.get(InventoryItem, item.id).warehouse_part == "PART_1"


# ----------------------------------------------------------------------------- Manage: sheet / CSV upload
def _sheet(client, rows):
    return client.post("/api/sheet-submit", json={"rows": rows, "sheet_note": "Test sheet"})


P1_SPOT = {"line": "2", "section": "1", "level": "4"}


def test_sheet_new_row_gets_gender(manager, db):
    r = _sheet(manager, [{"action": "IN", "style": "NEWG1", "size": "9", "quantity": 12, "gender": "Men", **P1_SPOT}])
    assert r.status_code == 200, r.text
    assert db.query(InventoryItem).filter_by(style="NEWG1").one().gender == "MEN"


def test_sheet_fills_an_empty_gender_and_records_it(manager, db):
    item = _p1(db)
    r = _sheet(manager, [{"action": "SET", "style": item.style, "size": "7", "quantity": 20, "gender": "W", **P1_SPOT}])
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(InventoryItem, item.id).gender == "WOMEN"
    assert _moves(db, item.id, "SHEET_SET")[-1].reason.endswith("; gender set to Women")


def test_sheet_never_overwrites_a_different_gender(manager, db):
    item = _p1(db)
    item.gender = "MEN"
    db.commit()
    for action in ("SET", "IN", "OUT"):
        r = _sheet(manager, [{"action": action, "style": item.style, "size": "7", "quantity": 1, "gender": "Women",
                              **P1_SPOT}])
        assert r.status_code == 400 and "is Men, the sheet says Women" in r.json()["detail"], action
    db.expire_all()
    got = db.get(InventoryItem, item.id)
    assert (got.gender, got.quantity) == ("MEN", 20)
    # Same gender (or none on the sheet) is fine
    assert _sheet(manager, [{"action": "IN", "style": item.style, "size": "7", "quantity": 1, "gender": "men",
                             **P1_SPOT}]).status_code == 200
    assert _sheet(manager, [{"action": "IN", "style": item.style, "size": "7", "quantity": 1, **P1_SPOT}]).status_code == 200


def test_sheet_refuses_gender_on_part2_and_unclear_values_whole_sheet(manager, db):
    p2_row = {"action": "IN", "style": "VDNEW", "quantity": 8, "row_pos": "4", "section": "21", "level": "1"}
    ok_row = {"action": "IN", "style": "NEWG2", "size": "9", "quantity": 12, **P1_SPOT}
    r = _sheet(manager, [ok_row, {**p2_row, "gender": "Women"}])
    assert r.status_code == 400 and "only for Allbirds" in r.json()["detail"]
    r = _sheet(manager, [ok_row, {**ok_row, "style": "NEWG3", "gender": "Kids"}])
    assert r.status_code == 400 and "Row #2" in r.json()["detail"]
    assert db.query(InventoryItem).filter(InventoryItem.style.in_(["NEWG2", "NEWG3", "VDNEW"])).count() == 0


# ----------------------------------------------------------------------------- exports
def test_exports_have_a_gender_column(manager, admin, db):
    item = _p1(db)
    item.gender = "WOMEN"
    _p2(db)
    db.commit()
    lines = manager.get("/api/export-csv").text.splitlines()
    assert lines[0].endswith(",BOX #,GENDER")
    assert any(ln.startswith("TB1WJBK,") and ln.endswith(",Women") for ln in lines)
    assert any(ln.startswith("VDBP-039,") and ln.endswith(",") for ln in lines)
    lines = admin.get("/api/export-csv", params={"include_inactive": "true"}).text.splitlines()
    assert lines[0].endswith(",GENDER,ACTIVE")
    assert any(ln.startswith("TB1WJBK,") and ln.endswith(",Women,YES") for ln in lines)


# ----------------------------------------------------------------------------- gender import (recount map)
def test_gender_import_preview_then_apply(admin, db):
    men, women, empty = _p1(db, style="TB1M"), _p1(db, style="TB1W"), _p1(db, style="TB1E")
    moved, gone, p2 = _p1(db, style="TB1X"), _p1(db, style="TB1G", qty=0), _p2(db)
    gone.is_active = False
    other = _p1(db, style="TB1O")
    other.gender = "MEN"
    same = _p1(db, style="TB1S")
    same.gender = "WOMEN"
    db.commit()
    lines = [_line(men, "Men"), _line(women, "Women"), _line(empty, ""), _line(moved, "Men", level="3"),
             _line(gone, "Women"), _line(p2, "Men"), _line(other, "Women"), _line(same, "Women"),
             _line(men, "Men", row_id=999999, style="NOPE"), _line(women, "Men", style="TB1Z", row_id=women.id + 1000)]
    payload = _map(lines)
    moves_before = db.query(StockMovement).count()

    p = admin.post("/api/gender-import/preview", json=payload).json()
    assert (p["map_lines"], p["men"], p["women"], p["already_set"], p["empty_in_map"]) == (10, 1, 1, 1, 1)
    why = {s["row_id"]: s["why"] for s in p["skipped"]}
    assert len(why) == 6
    assert "now at 2/1/4" in why[moved.id] and why[gone.id] == "row is deactivated"
    assert why[p2.id] == "not an Allbirds row" and why[999999] == "row not found"
    assert "already has gender Men" in why[other.id]
    assert db.query(StockMovement).count() == moves_before  # preview changes nothing

    r = admin.post("/api/gender-import/apply", json={**payload, "plan_hash": p["plan_hash"]})
    assert r.status_code == 200, r.text
    assert (r.json()["set"], r.json()["men"], r.json()["women"], r.json()["skipped"]) == (2, 1, 1, 6)
    db.expire_all()
    got = {i.style: i.gender for i in db.query(InventoryItem)}
    assert got == {"TB1M": "MEN", "TB1W": "WOMEN", "TB1E": None, "TB1X": None, "TB1G": None, "VDBP-039": None,
                   "TB1O": "MEN", "TB1S": "WOMEN"}
    assert all(i.quantity == q for i, q in ((db.get(InventoryItem, men.id), 20), (db.get(InventoryItem, gone.id), 0)))
    m = _moves(db, men.id, "GENDER_SET")
    assert len(m) == 1 and m[0].change_amount == 0 and m[0].quantity_after == 20 and m[0].staff_name == "Admintest Person"
    assert m[0].reason.startswith("Gender set to Men (gender map gender_map.csv sha256:")
    assert db.query(StockMovement).count() == moves_before + 2

    # Same map again: nothing left to set
    p2nd = admin.post("/api/gender-import/preview", json=payload).json()
    assert (p2nd["will_set"], p2nd["already_set"], p2nd["can_apply"]) == (0, 3, False)
    r = admin.post("/api/gender-import/apply", json={**payload, "plan_hash": p2nd["plan_hash"]})
    assert r.status_code == 400


def test_gender_import_refuses_a_stale_preview(admin, manager, db):
    item = _p1(db)
    payload = _map([_line(item, "Women")])
    p = admin.post("/api/gender-import/preview", json=payload).json()
    assert manager.put(f"/api/items/{item.id}", json=_row_payload(item, gender="Men")).status_code == 200
    r = admin.post("/api/gender-import/apply", json={**payload, "plan_hash": p["plan_hash"]})
    assert r.status_code == 409
    db.expire_all()
    assert db.get(InventoryItem, item.id).gender == "MEN" and not _moves(db, item.id, "GENDER_SET")


def test_gender_import_rejects_bad_files(admin, db):
    bad_header = {"filename": "x.csv", "data_base64": base64.b64encode(b"id,style\n1,A\n").decode()}
    assert admin.post("/api/gender-import/preview", json=bad_header).status_code == 400
    item = _p1(db)
    dup = _map([_line(item, "Men"), _line(item, "Men")])
    assert "twice" in admin.post("/api/gender-import/preview", json=dup).json()["detail"]
    assert admin.post("/api/gender-import/apply", json=_map([_line(item, "Men")])).status_code == 400  # no plan_hash


def test_gender_import_is_admin_only(manager, staff, admin, db):
    payload = _map([_line(_p1(db), "Men")])
    for c in (manager, staff):
        assert c.post("/api/gender-import/preview", json=payload).status_code == 403
        assert c.post("/api/gender-import/apply", json={**payload, "plan_hash": "x"}).status_code == 403
    assert manager.get("/admin/gender", follow_redirects=False).status_code == 302
    assert admin.get("/admin/gender").status_code == 200
