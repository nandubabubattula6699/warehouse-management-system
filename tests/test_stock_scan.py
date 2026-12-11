"""Map location / Count location (/stock-scan): Part 2 only, Allbirds never touched, nothing deleted, every change a
movement by the logged-in user, preview -> apply with a plan hash, managers limited to +/-10 pcs per counted line."""
import shutil
import subprocess

import pytest

from app.models import InventoryItem, Location, StockMovement
from tests.conftest import ROOT, make_user


@pytest.fixture
def spots(db):
    uid = make_user(db, "spotmaker", role="ADMIN").id
    for code, t, area, r, s, lv, active in [
        ("R3-S5-L2", "STORAGE", "SHELF", 3, 5, 2, True), ("R3-GF-L1", "STORAGE", "GROUND_FRONT", 3, None, 1, True),
        ("W-SB-L2", "STORAGE", "WALL_BACK", None, None, 2, True), ("R-RECV", "RECEIVING", None, None, None, None, True),
        ("R9-S9-L9", "STORAGE", "SHELF", 9, 9, 9, False),
    ]:
        db.add(Location(code=code, location_type=t, area=area, row_no=r, section_no=s, level_no=lv, created_by=uid,
                        is_active=active))
    db.commit()
    return {loc.code: loc.id for loc in db.query(Location)}


def p2(db, style, qty, color="BLACK", size="OS", pcs=8, row="3", sec="5", lvl="2", active=True):
    item = InventoryItem(style=style, brand="VON DUTCH", color=color, size=size, row_pos=row, section=sec, level=lvl,
                         pcs_per_box=pcs, warehouse_part="PART_2", location=f"Row {row} • Sec {sec} • Lvl {lvl}",
                         quantity=qty, is_active=active)
    db.add(item)
    db.commit()
    return item.id


def allbirds_row(db):
    item = InventoryItem(style="TB1WJBK", brand="ALLBIRDS", line="3", section="5", level="2", warehouse_part="PART_1",
                         location="Line 3 • Sec 5 • Lvl 2", quantity=20)
    db.add(item)
    db.commit()
    return item.id


def moves(db, item_id):
    db.expire_all()
    return db.query(StockMovement).filter(StockMovement.item_id == item_id).order_by(StockMovement.id).all()


def item(db, item_id):
    db.expire_all()
    return db.get(InventoryItem, item_id)


def preview_apply(client, kind, body):
    p = client.post(f"/api/stock-scan/{kind}/preview", json=body)
    assert p.status_code == 200, p.text
    return p.json(), client.post(f"/api/stock-scan/{kind}/apply", json={**body, "plan_hash": p.json()["plan_hash"]})


# ------------------------------------------------------------------------------------------------ access and spots
def test_admin_or_manager_only(staff, anon, manager, spots):
    assert staff.get("/api/stock-scan/location", params={"code": "R3-S5-L2"}).status_code == 403
    assert anon.get("/api/stock-scan/location", params={"code": "R3-S5-L2"}).status_code == 401
    for kind in ("map", "count"):
        assert staff.post(f"/api/stock-scan/{kind}/preview", json={"code": "R3-S5-L2"}).status_code == 403
        assert staff.post(f"/api/stock-scan/{kind}/apply", json={"code": "R3-S5-L2", "plan_hash": "x"}).status_code == 403
    assert staff.get("/stock-scan", follow_redirects=False).headers["location"] == "/"
    assert anon.get("/stock-scan", follow_redirects=False).headers["location"] == "/login?next=/stock-scan"
    page = manager.get("/stock-scan")
    assert page.status_code == 200 and "/static/scanner.js" in page.text


def test_count_view_is_blind_map_view_is_not(manager, db, spots):
    p2(db, "VDBP-039", 24)
    m = manager.get("/api/stock-scan/location", params={"code": "https://x/loc/R3-S5-L2", "mode": "map"}).json()
    assert m["code"] == "R3-S5-L2" and m["pieces"] == 24 and m["rows"][0]["quantity"] == 24
    c = manager.get("/api/stock-scan/location", params={"code": "R3-S5-L2", "mode": "count"}).json()
    assert "pieces" not in c and "quantity" not in c["rows"][0] and c["rows"][0]["style"] == "VDBP-039"


@pytest.mark.parametrize("code,status", [("R1-S1-L1", 404), ("R9-S9-L9", 409), ("R-RECV", 409)])
def test_unknown_deactivated_and_special_spots_are_refused(manager, spots, code, status):
    assert manager.get("/api/stock-scan/location", params={"code": code}).status_code == status
    assert manager.post("/api/stock-scan/map/preview",
                        json={"code": code, "lines": [{"style": "VDX", "quantity": 1}]}).status_code == status


# ------------------------------------------------------------------------------------------------ Map
def test_map_adds_to_the_same_row_or_makes_a_new_one(manager, db, spots):
    same = p2(db, "VDBP-039", 24, pcs=8)
    ab = allbirds_row(db)
    plan, r = preview_apply(manager, "map", {"code": "R3-S5-L2", "note": "pallet 7", "lines": [
        {"style": "vdbp-039", "color": "black", "size": "", "pcs_per_box": "8", "quantity": "16"},
        {"style": "VOSB-030", "color": "RED", "size": "M", "pcs_per_box": "10", "quantity": 30},
    ]})
    assert [x["action"] for x in plan["lines"]] == ["ADD_TO_ROW", "NEW_ROW"] and plan["can_apply"]
    assert r.status_code == 200, r.text
    assert item(db, same).quantity == 40
    m = moves(db, same)[-1]
    assert (m.movement_type, m.change_amount, m.quantity_after) == ("STOCK_IN", 16, 40)
    assert m.staff_name == "Mgrtest Person" and m.reason == "Map R3-S5-L2: pallet 7"
    new = db.query(InventoryItem).filter(InventoryItem.style == "VOSB-030").one()
    assert (new.warehouse_part, new.brand, new.row_pos, new.section, new.level, new.location_id, new.quantity) == \
        ("PART_2", "VALENTINO", "3", "5", "2", spots["R3-S5-L2"], 30)
    nm = moves(db, new.id)
    assert [(x.movement_type, x.change_amount, x.staff_name) for x in nm] == [("NEW_ENTRY", 30, "Mgrtest Person")]
    assert item(db, ab).quantity == 20 and moves(db, ab) == []          # Allbirds row untouched


def test_map_ground_and_wall_spots_get_the_right_coordinates(manager, db, spots):
    for code, coords in (("R3-GF-L1", ("3", "FRONT", "1")), ("W-SB-L2", ("WALL", "BACK", "2"))):
        _, r = preview_apply(manager, "map", {"code": code, "lines": [{"style": f"VD-{code}", "quantity": 5}]})
        assert r.status_code == 200, r.text
        row = db.query(InventoryItem).filter(InventoryItem.style == f"VD-{code}").one()
        assert (row.row_pos, row.section, row.level, row.location_id) == (*coords, spots[code])


@pytest.mark.parametrize("lines,error", [
    ([{"style": "A12501", "quantity": 5}], "Allbirds"),
    ([{"style": "TB1WJBK", "quantity": 5}], "Allbirds"),
    ([{"style": "VDBP-039", "color": "BLACK", "pcs_per_box": 12, "quantity": 5}], "already here with pcs/box 8"),
    ([{"style": "VDX", "quantity": 0}], "Quantity must be"),
    ([{"style": "VDX", "quantity": "2.5"}], "Quantity must be"),
    ([{"style": "VDX"}], "Quantity is missing"),
    ([{"style": "", "quantity": 3}], "Style is missing"),
    ([{"style": "VDX", "quantity": 2}, {"style": "vdx", "quantity": 3}], "listed twice"),
    ([{"style": "VDBP-039", "color": "BLACK", "quantity": 2},
      {"style": "VDBP-039", "color": "BLACK", "pcs_per_box": 8, "quantity": 3}], "same row"),
])
def test_map_flags_what_it_cannot_do_and_changes_nothing(manager, db, spots, lines, error):
    row = p2(db, "VDBP-039", 24, pcs=8)
    p = manager.post("/api/stock-scan/map/preview", json={"code": "R3-S5-L2", "lines": lines}).json()
    assert not p["can_apply"] and any(error in e for x in p["lines"] for e in x["errors"]), p
    r = manager.post("/api/stock-scan/map/apply", json={"code": "R3-S5-L2", "lines": lines, "plan_hash": p["plan_hash"]})
    assert r.status_code == 409
    assert item(db, row).quantity == 24 and db.query(InventoryItem).count() == 1 and db.query(StockMovement).count() == 0


def test_map_apply_needs_the_current_preview(manager, db, spots):
    row = p2(db, "VDBP-039", 24)
    body = {"code": "R3-S5-L2", "lines": [{"style": "VDBP-039", "color": "BLACK", "quantity": 4}]}
    assert manager.post("/api/stock-scan/map/apply", json=body).status_code == 400          # no preview
    p = manager.post("/api/stock-scan/map/preview", json=body).json()
    manager.post(f"/api/items/{row}/adjust", json={"change_amount": 1, "reason": "meanwhile"})
    r = manager.post("/api/stock-scan/map/apply", json={**body, "plan_hash": p["plan_hash"]})
    assert r.status_code == 409 and "changed since your preview" in r.json()["detail"]
    other = {**body, "lines": [{"style": "VDBP-039", "color": "BLACK", "quantity": 400}]}    # not what was previewed
    p = manager.post("/api/stock-scan/map/preview", json=body).json()
    assert manager.post("/api/stock-scan/map/apply", json={**other, "plan_hash": p["plan_hash"]}).status_code == 409
    assert item(db, row).quantity == 25


# ------------------------------------------------------------------------------------------------ Count
def test_count_sets_changed_rows_hides_zero_rows_adds_found_lines(manager, db, spots):
    a = p2(db, "VDA", 20)                  # counted 18 -> SET (goes down)
    b = p2(db, "VDB", 6)                   # counted 0 -> set 0 + hide
    c = p2(db, "VDC", 5)                   # counted 5 -> no change, no movement
    z = p2(db, "VDZ", 0)                   # counted 0, already 0 -> hide only
    before_rows = db.query(InventoryItem).count()
    plan, r = preview_apply(manager, "count", {"code": "R3-S5-L2", "note": "cycle 12/11", "counts": [
        {"item_id": a, "counted": "18"}, {"item_id": b, "counted": 0}, {"item_id": c, "counted": 5},
        {"item_id": z, "counted": 0}], "found": [{"style": "VDNEW", "color": "BLUE", "size": "L", "quantity": 3}]})
    by = {x["style"]: x for x in plan["lines"]}
    assert [by[s]["action"] for s in ("VDA", "VDB", "VDC", "VDZ", "VDNEW")] == \
        ["SET", "SET_ZERO_DEACTIVATE", "NO_CHANGE", "DEACTIVATE", "NEW_ROW"]
    assert by["VDA"]["goes_down"] and by["VDB"]["goes_down"] and not by["VDNEW"]["goes_down"]
    assert (plan["pieces_before"], plan["pieces_counted"], plan["changes"]) == (31, 26, 4)
    assert plan["can_apply"] and not plan["needs_admin"]
    assert r.status_code == 200, r.text
    assert (item(db, a).quantity, item(db, a).is_active) == (18, True)
    assert (item(db, b).quantity, item(db, b).is_active) == (0, False)
    assert (item(db, z).quantity, item(db, z).is_active) == (0, False)
    assert [(m.movement_type, m.change_amount, m.staff_name) for m in moves(db, a)] == [("SET_EXACT", -2, "Mgrtest Person")]
    assert [m.movement_type for m in moves(db, b)] == ["SET_EXACT", "DEACTIVATE"]
    assert moves(db, b)[0].reason == "Count R3-S5-L2: cycle 12/11"
    assert moves(db, c) == []
    new = db.query(InventoryItem).filter(InventoryItem.style == "VDNEW").one()
    assert new.quantity == 3 and new.location_id == spots["R3-S5-L2"] and new.warehouse_part == "PART_2"
    assert moves(db, new.id)[0].reason == "Count R3-S5-L2, found (not on record): cycle 12/11"
    assert db.query(InventoryItem).count() == before_rows + 1           # nothing deleted


def test_count_must_cover_every_row_with_a_number(manager, db, spots):
    a, b = p2(db, "VDA", 20), p2(db, "VDB", 6)
    p = manager.post("/api/stock-scan/count/preview",
                     json={"code": "R3-S5-L2", "counts": [{"item_id": a, "counted": 20}]}).json()
    assert p["problems"] and not p["can_apply"]
    p = manager.post("/api/stock-scan/count/preview", json={"code": "R3-S5-L2", "counts": [
        {"item_id": a, "counted": ""}, {"item_id": b, "counted": 6}]}).json()
    assert "Enter the count" in p["lines"][0]["errors"][0] and not p["can_apply"]
    p = manager.post("/api/stock-scan/count/preview", json={"code": "R3-S5-L2", "counts": [
        {"item_id": a, "counted": 20}, {"item_id": b, "counted": 6}],
        "found": [{"style": "VDA", "color": "BLACK", "quantity": 2}]}).json()
    assert "already on record" in p["lines"][-1]["errors"][0] and not p["can_apply"]
    p = manager.post("/api/stock-scan/count/preview", json={"code": "R3-S5-L2", "counts": [
        {"item_id": a, "counted": 20}, {"item_id": b, "counted": 6}]}).json()
    assert p["ok"] and p["changes"] == 0 and not p["can_apply"]          # matches: nothing to apply


def test_count_rows_elsewhere_or_allbirds_are_never_counted(manager, db, spots):
    here = p2(db, "VDA", 20)
    elsewhere = p2(db, "VDE", 7, lvl="1")
    ab = allbirds_row(db)
    p = manager.post("/api/stock-scan/count/preview", json={"code": "R3-S5-L2", "counts": [
        {"item_id": here, "counted": 20}, {"item_id": elsewhere, "counted": 0}, {"item_id": ab, "counted": 0}]}).json()
    assert len(p["problems"]) == 2 and all("no longer active at this spot" in t for t in p["problems"])
    assert not p["can_apply"]


def test_big_count_differences_need_an_admin(manager, admin, db, spots):
    a = p2(db, "VDA", 20)
    body = {"code": "R3-S5-L2", "counts": [{"item_id": a, "counted": 9}]}               # -11
    p = manager.post("/api/stock-scan/count/preview", json=body).json()
    assert p["needs_admin"] and p["lines"][0]["big"] and not p["can_apply"]
    r = manager.post("/api/stock-scan/count/apply", json={**body, "plan_hash": p["plan_hash"]})
    assert r.status_code == 403 and item(db, a).quantity == 20
    plan, r = preview_apply(admin, "count", body)
    assert plan["can_apply"] and r.status_code == 200
    m = moves(db, a)[-1]
    assert (item(db, a).quantity, m.change_amount, m.staff_name) == (9, -11, "Admintest Person")


def test_manager_can_apply_up_to_ten_pcs(manager, db, spots):
    a = p2(db, "VDA", 20)
    found = [{"style": "VDF", "quantity": 10}]                                           # +10 (found) is allowed
    plan, r = preview_apply(manager, "count", {"code": "R3-S5-L2", "counts": [{"item_id": a, "counted": 30}],
                                               "found": found})
    assert not plan["needs_admin"] and r.status_code == 200, r.text
    assert item(db, a).quantity == 30


def test_lookup_still_reads_the_same_rows(staff, db, spots):
    p2(db, "VDA", 20)
    p2(db, "VDH", 4, active=False)
    p2(db, "VDG", 7, row="3", sec="FRONT", lvl="1")
    d = staff.get("/api/locations/lookup", params={"q": "R3-S5-L2"}).json()
    assert (d["rows"], d["pieces"]) == (1, 20)
    assert staff.get("/api/locations/lookup", params={"q": "R3-GF-L1"}).json()["pieces"] == 7


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_stock_scan_page_helpers_js():
    r = subprocess.run(["node", "--test", "tests/js/stock_scan.test.js"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_dashboard_link_is_for_admins_and_managers_only():
    import pathlib
    static = pathlib.Path(ROOT) / "app" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    assert 'id="headerStockScanBtn" href="/stock-scan" class="supervisor-control hidden' in html
    assert '.supervisor-control' in (static / "auth_client.js").read_text(encoding="utf-8")
