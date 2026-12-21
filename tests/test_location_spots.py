"""Spots from /locations (ADMIN or MANAGER): add (bigger rectangle, add-only), switch off / on, layout download as the
row-size workbook (with the switched-off section) and the import warning. Import, link and unlink stay ADMIN only."""
import io

import pytest
from openpyxl import load_workbook
from sqlalchemy import text

from app.location_import import parse_row_sizes
from app.models import Box, InventoryItem, Location, LocationChange, StockMovement
from tests.test_location_import import SMALL, payload, workbook


def _import(client, data):
    p = client.post("/api/locations/import/preview", json=payload(data))
    assert p.status_code == 200, p.text
    plan = p.json()
    if plan["can_apply"]:
        r = client.post("/api/locations/import/apply", json=payload(data, plan["plan_hash"]))
        assert r.status_code == 200, r.text
    return plan


def add(client, body, note=None):
    p = client.post("/api/locations/spots/add/preview", json=body)
    assert p.status_code == 200, p.text
    plan = p.json()
    r = client.post("/api/locations/spots/add/apply", json={**body, "note": note, "plan_hash": plan["plan_hash"]})
    return plan, r


def switch(client, codes, on=False, reason="no shelf there"):
    p = client.post("/api/locations/spots/switch/preview", json={"codes": codes, "on": on})
    assert p.status_code == 200, p.text
    plan = p.json()
    r = client.post("/api/locations/spots/switch/apply",
                    json={"codes": codes, "on": on, "reason": reason, "plan_hash": plan["plan_hash"]})
    return plan, r


def active(db):
    db.expire_all()
    return {c for (c,) in db.query(Location.code).filter(Location.is_active.is_(True))}


def everything(db):
    """Stock rows, movements and boxes: nothing here may change them."""
    db.expire_all()
    return (db.execute(text("SELECT * FROM inventory_items ORDER BY id")).fetchall(),
            db.query(StockMovement).count(), db.query(Box).count())


# ------------------------------------------------------------------------------------------------ access
def test_admins_and_managers_spots_but_import_link_unlink_stay_admin_only(db, admin, manager, staff, anon):
    _import(admin, workbook(SMALL))
    for client, ok in ((manager, True), (admin, True), (staff, False)):
        assert (client.get("/api/locations/layout").status_code == 200) == ok
        assert (client.get("/api/locations/layout.xlsx").status_code == 200) == ok
        assert (client.get("/api/locations/summary").status_code == 200) == ok
        assert (client.post("/api/locations/spots/add/preview", json={"row": "4", "shelf_sections": 4,
                                                                      "shelf_levels": 4}).status_code == 200) == ok
        assert (client.post("/api/locations/spots/switch/preview", json={"codes": "R4-S1-L1"}).status_code == 200) == ok
    assert staff.post("/api/locations/spots/add/apply", json={"row": "4", "plan_hash": "x"}).status_code == 403
    assert staff.post("/api/locations/spots/switch/apply", json={"codes": "R4-S1-L1", "plan_hash": "x"}).status_code == 403
    assert anon.get("/api/locations/layout").status_code == 401
    # Admin only, as before.
    data = workbook(SMALL)
    assert manager.post("/api/locations/import/preview", json=payload(data)).status_code == 403
    assert manager.post("/api/locations/import/apply", json=payload(data, "x")).status_code == 403
    assert manager.get("/api/locations/link/preview").status_code == 403
    assert manager.post("/api/locations/link/apply", json={"plan_hash": "x"}).status_code == 403
    assert manager.get("/api/locations/unlink/preview", params={"code": "R4-S1-L1"}).status_code == 403
    assert manager.post("/api/locations/unlink/apply", json={"plan_hash": "x", "code": "R4-S1-L1"}).status_code == 403
    assert manager.get("/api/locations/empty-rows/preview").status_code == 403
    # The page: managers in (admin sections hidden by the page), staff out.
    page = manager.get("/locations")
    assert page.status_code == 200 and 'class="admin-only' in page.text and "Switch spots off / on" in page.text
    assert staff.get("/locations", follow_redirects=False).headers["location"] == "/"
    assert anon.get("/locations", follow_redirects=False).headers["location"] == "/login?next=/locations"


# ------------------------------------------------------------------------------------------------ add
def test_add_a_new_row_then_grow_it_add_only(db, manager, admin):
    before = everything(db)
    plan, r = add(manager, {"row": "6", "shelf_sections": "2", "shelf_levels": "2", "ground_front": "1"}, "new rack")
    assert r.status_code == 200, r.text
    assert plan["before"] == [0, 0, 0, 0] and plan["after"] == [2, 2, 1, 0]
    assert plan["create"] == ["R6-S1-L1", "R6-S1-L2", "R6-S2-L1", "R6-S2-L2", "R6-GF-L1"]
    assert active(db) == set(plan["create"])
    ch = db.query(LocationChange).all()
    assert {c.action for c in ch} == {"CREATE"} and len(ch) == 5
    assert all(c.source == "added on /locations by Mgrtest Person: new rack" for c in ch)

    # Rectangle rule: one more section and one more level create every new spot of the 3 x 3 rectangle.
    plan, r = add(admin, {"row": "6", "shelf_sections": 3, "shelf_levels": 3, "ground_front": 1})
    assert r.status_code == 200
    assert plan["create"] == ["R6-S1-L3", "R6-S2-L3", "R6-S3-L1", "R6-S3-L2", "R6-S3-L3"]
    assert len(active(db)) == 10
    assert everything(db) == before                                                # no stock touched


@pytest.mark.parametrize("body,expect", [
    ({"row": "4", "shelf_sections": 2, "shelf_levels": 4}, "smaller than today's 3"),       # add never removes
    ({"row": "4", "shelf_sections": 3, "shelf_levels": 4}, "Nothing to add"),
    ({"row": "7", "shelf_sections": 3, "shelf_levels": 0}, "both be 0 or both"),
    ({"row": "7", "shelf_sections": "x", "shelf_levels": 1}, "whole number"),
    ({"row": "7", "shelf_sections": 2.5, "shelf_levels": 1}, "whole number"),
    ({"row": "7", "shelf_sections": 1, "shelf_levels": 12}, "0 to 9"),
    ({"row": "0", "shelf_sections": 1, "shelf_levels": 1}, "row number"),
    ({"row": "R4", "shelf_sections": 1, "shelf_levels": 1}, "row number"),
    ({"row": "WALL", "wall_front": 0, "wall_back": 1}, "smaller than today's 2"),
])
def test_add_refuses_and_changes_nothing(db, admin, manager, body, expect):
    _import(admin, workbook(SMALL))
    n = db.query(Location).count()
    p = manager.post("/api/locations/spots/add/preview", json=body).json()
    assert not p["can_apply"] and expect in " ".join(p["errors"]), p["errors"]
    r = manager.post("/api/locations/spots/add/apply", json={**body, "plan_hash": p["plan_hash"]})
    assert r.status_code == 400
    assert db.query(Location).count() == n


def test_add_wall_levels_and_stale_preview(db, admin, manager):
    _import(admin, workbook(SMALL))                                        # wall back 2, front 0
    body = {"row": "WALL", "wall_front": 1, "wall_back": 3}
    plan = manager.post("/api/locations/spots/add/preview", json=body).json()
    assert plan["create"] == ["W-SF-L1", "W-SB-L3"]
    _, r = add(admin, {"row": "WALL", "wall_front": 1, "wall_back": 2})     # someone else adds W-SF-L1 meanwhile
    assert r.status_code == 200
    r = manager.post("/api/locations/spots/add/apply", json={**body, "plan_hash": plan["plan_hash"]})
    assert r.status_code == 409 and "Preview again" in r.json()["detail"]
    assert manager.post("/api/locations/spots/add/apply", json=body).status_code == 400   # no preview at all


# ------------------------------------------------------------------------------------------------ switch off / on
def test_switch_off_and_on_with_a_reason_recorded(db, admin, manager):
    _import(admin, workbook(SMALL))
    before = everything(db)
    plan, r = switch(manager, "R4-S3-L1..R4-S3-L4, R4-S1-L1", reason="")
    assert plan["switch"] == ["R4-S1-L1", "R4-S3-L1", "R4-S3-L2", "R4-S3-L3", "R4-S3-L4"] and plan["can_apply"]
    assert r.status_code == 400 and "reason" in r.json()["detail"]                 # a reason is needed
    assert "R4-S1-L1" in active(db)
    _, r = switch(manager, "R4-S3-L1..R4-S3-L4, R4-S1-L1", reason="no shelf there")
    assert r.status_code == 200 and r.json()["switched"] == 5
    assert not active(db) & {"R4-S1-L1", "R4-S3-L1"}
    db.expire_all()
    assert db.query(Location).count() == 21                                        # never deleted
    last = db.query(LocationChange).order_by(LocationChange.id.desc()).first()
    assert last.action == "DEACTIVATE" and last.source == "switched off on /locations by Mgrtest Person: no shelf there"

    plan = manager.post("/api/locations/spots/switch/preview", json={"codes": "R4-S1-L1, R4-S2-L1"}).json()
    assert plan["switch"] == ["R4-S2-L1"] and plan["already"] == ["R4-S1-L1"]
    plan, r = switch(admin, "R4-S1-L1", on=True, reason="shelf is back")
    assert r.status_code == 200 and "R4-S1-L1" in active(db)
    db.expire_all()
    assert db.query(Location).filter_by(code="R4-S1-L1").one().row_version == 3
    assert everything(db) == before


def test_switch_off_refused_while_the_spot_has_stock_rows_or_boxes(db, admin, manager):
    _import(admin, workbook(SMALL))
    db.add(InventoryItem(style="VDBP-039", color="CAMO", size="OS", row_pos="4", section="2", level="1",
                         warehouse_part="PART_2", location="Row 4 • Sec 2 • Lvl 1", quantity=0, pcs_per_box=8))
    db.commit()
    plan = manager.post("/api/locations/spots/switch/preview", json={"codes": "R4-S2-L1, R4-S2-L2"}).json()
    assert not plan["can_apply"] and plan["blocked"] == ["R4-S2-L1: 1 active stock row(s), 0 pcs"]
    r = manager.post("/api/locations/spots/switch/apply", json={"codes": "R4-S2-L1, R4-S2-L2", "reason": "test",
                                                                "plan_hash": plan["plan_hash"]})
    assert r.status_code == 409 and {"R4-S2-L1", "R4-S2-L2"} <= active(db)          # all or nothing

    loc = db.query(Location).filter_by(code="R4-S2-L2").one()
    db.execute(text("INSERT INTO boxes (code, number, location_id, created_by) VALUES ('LPN10000001', 10000001, :l, :u)"),
               {"l": loc.id, "u": loc.created_by})
    db.commit()
    plan = manager.post("/api/locations/spots/switch/preview", json={"codes": "R4-S2-L2"}).json()
    assert plan["blocked"] == ["R4-S2-L2: 1 box(es) recorded here"]


def test_switch_refuses_special_spots_and_bad_input(db, admin, manager):
    _import(admin, workbook(SMALL))
    for codes, expect in (("R-RECV", "Special spots"), ("nonsense", "not a location code")):
        plan = manager.post("/api/locations/spots/switch/preview", json={"codes": codes}).json()
        assert not plan["can_apply"] and expect in " ".join(plan["errors"])
    plan = manager.post("/api/locations/spots/switch/preview", json={"codes": "R9-S9-L9"}).json()
    assert plan["missing"] == ["R9-S9-L9"] and not plan["can_apply"]


def test_switch_stale_preview(db, admin, manager):
    _import(admin, workbook(SMALL))
    plan = manager.post("/api/locations/spots/switch/preview", json={"codes": "R4-S1-L1..R4-S1-L2"}).json()
    switch(admin, "R4-S1-L1")
    r = manager.post("/api/locations/spots/switch/apply", json={"codes": "R4-S1-L1..R4-S1-L2", "reason": "x y z",
                                                                "plan_hash": plan["plan_hash"]})
    assert r.status_code == 409 and "R4-S1-L2" in active(db)


# ------------------------------------------------------------------------------------------------ layout + import
def _layout_xlsx(client) -> bytes:
    r = client.get("/api/locations/layout.xlsx")
    assert r.status_code == 200 and r.headers["content-disposition"].startswith("attachment;")
    return r.content


def test_layout_download_imports_back_with_no_change(db, admin, manager):
    _import(admin, workbook(SMALL, wall=(1, 2), specials=(("R-RECV", "Y"), ("R-STAGE", "N"), ("R-DAMAGE", "Y"))))
    add(manager, {"row": "6", "shelf_sections": 2, "shelf_levels": 1})
    switch(manager, "R4-S3-L4, R6-S2-L1, W-SB-L2")
    layout = manager.get("/api/locations/layout").json()
    assert layout["switched_off"] == ["R4-S3-L4", "R6-S2-L1", "W-SB-L2"] and layout["gaps"] == []
    assert [r["row"] for r in layout["rows"]] == [1, 4, 6]
    data = _layout_xlsx(manager)

    rs = parse_row_sizes(data)
    assert rs.errors == [] and rs.unconfirmed == [] and rs.has_off_section
    assert rs.rows == {1: (0, 0, 2, 2), 4: (3, 4, 0, 0), 6: (2, 1, 0, 0)} and rs.wall == {"WALL_FRONT": 1, "WALL_BACK": 2}
    assert rs.specials == {"R-RECV": True, "R-STAGE": False, "R-DAMAGE": True}
    assert rs.switched_off == ["R4-S3-L4", "R6-S2-L1", "W-SB-L2"]
    ws = load_workbook(io.BytesIO(data))["Row sizes (fill in)"]
    off_rows = [r for r in ws.iter_rows(values_only=True) if r[0] == "R6-S2-L1"]
    assert "switched off on /locations by Mgrtest Person" in off_rows[0][1]       # the last change, for the reader

    plan = admin.post("/api/locations/import/preview", json=payload(data)).json()
    assert (plan["create_count"], plan["reactivate"], plan["deactivate"], plan["create_off"]) == (0, [], [], [])
    assert plan["warnings"] == [] and plan["can_apply"] is False                   # nothing to change


def test_import_warns_when_an_old_file_would_undo_page_changes(db, admin, manager):
    old = workbook(SMALL)                                                          # no switched-off section
    _import(admin, old)
    switch(manager, "R4-S3-L4")
    add(manager, {"row": "1", "ground_front": 3, "ground_back": 2})                # R1-GF-L3 added on the page
    plan = admin.post("/api/locations/import/preview", json=payload(old)).json()
    assert plan["reactivate"] == ["R4-S3-L4"] and plan["deactivate"] == ["R1-GF-L3"]
    text_ = " ".join(plan["warnings"])
    assert "no 'Switched off spots' section" in text_ and "R4-S3-L4" in text_
    assert "added or switched on on /locations" in text_ and "R1-GF-L3" in text_
    assert plan["can_apply"] is True                                               # a warning, not a block
    # The current layout keeps both: no warning, nothing to change.
    plan = admin.post("/api/locations/import/preview", json=payload(_layout_xlsx(admin))).json()
    assert plan["warnings"] == [] and not plan["can_apply"]


def _with_off(data: bytes, codes, ok="OK") -> bytes:
    """Insert a 'Switched off spots' section before the TOTAL line of a test workbook."""
    wb = load_workbook(io.BytesIO(data))
    ws = wb["Row sizes (fill in)"]
    total = next(i for i, r in enumerate(ws.iter_rows(values_only=True), 1) if str(r[0] or "").startswith("TOTAL"))
    lines = [["Switched off spots", "Last change", None, None, None, None, None, None, "Confirmed: OK or correction"]]
    lines += [[c, "", None, None, None, None, None, None, ok] for c in codes]
    ws.insert_rows(total, amount=len(lines))
    for i, line in enumerate(lines):
        for j, v in enumerate(line):
            ws.cell(row=total + i, column=j + 1, value=v)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_import_keeps_and_creates_switched_off_spots(db, admin):
    data = _with_off(workbook(SMALL), ["R4-S3-L4", "W-SB-L1"])
    plan = _import(admin, data)
    assert plan["create_off"] == ["R4-S3-L4", "W-SB-L1"] and "R4-S3-L4" not in plan["create"]
    db.expire_all()
    off = db.query(Location).filter_by(code="R4-S3-L4").one()
    assert off.is_active is False
    assert [c.action for c in db.query(LocationChange).filter_by(location_id=off.id).order_by(LocationChange.id)] == [
        "CREATE", "DEACTIVATE"]
    assert len(active(db)) == 21 - 2
    # Same file again: nothing to change (they stay off).
    again = admin.post("/api/locations/import/preview", json=payload(data)).json()
    assert not again["can_apply"] and again["reactivate"] == []
    # Listing a spot that is on switches it off through the import (blocked while it holds stock, as before).
    plan = admin.post("/api/locations/import/preview", json=payload(_with_off(workbook(SMALL), ["R4-S3-L4", "W-SB-L1", "R4-S1-L1"]))).json()
    assert plan["deactivate"] == ["R4-S1-L1"]


@pytest.mark.parametrize("codes,expect", [
    (["R9-S1-L1"], "not in this table's rows"),
    (["R4-S9-L1"], "not in this table's rows"),
    (["R-RECV"], "not a shelf, ground or wall spot"),
    (["HELLO"], "not a shelf, ground or wall spot"),
    (["R4-S1-L1", "R4-S1-L1"], "appears twice"),
])
def test_import_refuses_bad_switched_off_lines(db, admin, codes, expect):
    plan = admin.post("/api/locations/import/preview", json=payload(_with_off(workbook(SMALL), codes))).json()
    assert not plan["can_apply"] and any(expect in e for e in plan["errors"]), plan["errors"]


def test_switched_off_lines_need_ok(db, admin):
    plan = admin.post("/api/locations/import/preview", json=payload(_with_off(workbook(SMALL), ["R4-S1-L1"], ok=""))).json()
    assert not plan["can_apply"] and any(u.startswith("R4-S1-L1") for u in plan["unconfirmed"])
