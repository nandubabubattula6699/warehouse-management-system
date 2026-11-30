"""Receiving part 6: put-away moves a box's rows from R-RECV to the scanned storage spot (recorded movements)."""
import pytest

from app.models import InventoryItem, Location, ReceiptBox, StockMovement
from tests.conftest import make_user


@pytest.fixture
def spots(db):
    uid = make_user(db, "spots", role="ADMIN").id
    db.add_all([Location(code="R-RECV", location_type="RECEIVING", created_by=uid),
                Location(code="R4-S21-L1", location_type="STORAGE", area="SHELF", row_no=4, section_no=21, level_no=1, created_by=uid),
                Location(code="R15-GF-L1", location_type="STORAGE", area="GROUND_FRONT", row_no=15, level_no=1, created_by=uid),
                Location(code="W-SB-L2", location_type="STORAGE", area="WALL_BACK", level_no=2, created_by=uid),
                Location(code="R9-S9-L9", location_type="STORAGE", area="SHELF", row_no=9, section_no=9, level_no=9,
                         created_by=uid, is_active=False)])
    db.commit()
    return {loc.code: loc.id for loc in db.query(Location)}


@pytest.fixture
def approved(manager, staff, spots):
    manager.post("/api/lpn/batches", json={"count": 4})
    rid = staff.post("/api/receipts", json={"po_number": "PO-PA"}).json()["id"]
    for lpn, lines in (("LPN00000001", [{"style": "VDAW-120", "color": "BLACK", "size": "S", "qty": 6},
                                        {"style": "VDAW-120", "color": "BLACK", "size": "M", "qty": 12}]),
                       ("LPN00000002", [{"style": "VDAW-120", "color": "BLACK", "size": "S", "qty": 4}])):
        assert staff.post(f"/api/receipts/{rid}/boxes", json={"lpn": lpn, "method": "MANUAL", "lines": lines}).status_code == 200
    staff.post(f"/api/receipts/{rid}/finish")
    r = manager.post(f"/api/receipts/{rid}/approve", json={"accept_differences": True, "note": "no packing list"})
    assert r.status_code == 200, r.text
    return rid


def qty(db, style, size, row_pos, section=None, level=None):
    db.expire_all()
    q = db.query(InventoryItem).filter_by(style=style, size=size, row_pos=row_pos, section=section, level=level).all()
    return sum(i.quantity for i in q)


def test_putaway_moves_rows_with_recorded_movements(staff, db, spots, approved):
    check = staff.get("/api/putaway/lpn/lpn00000001").json()
    assert check["ready"] is True and check["pieces"] == 18 and check["po_number"] == "PO-PA"
    r = staff.post("/api/putaway", json={"lpn": "LPN00000001",
                                         "location": "https://alexander-warehouse.up.railway.app/loc/R4-S21-L1"})
    assert r.status_code == 200, r.text
    assert r.json()["location"] == "R4-S21-L1" and r.json()["pieces"] == 18
    assert qty(db, "VDAW-120", "S", "R-RECV") == 4 and qty(db, "VDAW-120", "M", "R-RECV") == 0
    assert qty(db, "VDAW-120", "S", "4", "21", "1") == 6 and qty(db, "VDAW-120", "M", "4", "21", "1") == 12
    dst = db.query(InventoryItem).filter_by(row_pos="4", size="S").one()
    assert dst.location_id == spots["R4-S21-L1"] and dst.warehouse_part == "PART_2"
    mv = db.query(StockMovement).filter(StockMovement.movement_type.in_(["PUTAWAY_OUT", "PUTAWAY_IN"])).order_by(StockMovement.id).all()
    assert [(m.movement_type, m.change_amount) for m in mv] == [("PUTAWAY_OUT", -6), ("PUTAWAY_IN", 6), ("PUTAWAY_OUT", -12), ("PUTAWAY_IN", 12)]
    assert {m.staff_name for m in mv} == {"Stafftest Person"}
    assert mv[0].reason == "Put-away LPN00000001 R-RECV -> R4-S21-L1 (receipt #1, PO PO-PA)"
    box = db.query(ReceiptBox).filter_by(id=check["box_id"]).one()
    assert box.putaway_location_id == spots["R4-S21-L1"] and box.putaway_by is not None
    again = staff.post("/api/putaway", json={"lpn": "LPN00000001", "location": "R15-GF-L1"})
    assert again.status_code == 409 and "already put away at R4-S21-L1" in again.json()["detail"]


def test_second_box_adds_to_the_same_spot_row_and_ground_wall_spots(staff, db, approved):
    staff.post("/api/putaway", json={"lpn": "LPN00000001", "location": "R4-S21-L1"})
    assert staff.post("/api/putaway", json={"lpn": "LPN00000002", "location": "r4-s21-l1"}).status_code == 200
    assert db.query(InventoryItem).filter_by(row_pos="4", size="S").one().quantity == 10
    assert qty(db, "VDAW-120", "S", "R-RECV") == 0


@pytest.mark.parametrize("location,status", [("R15-GF-L1", 200), ("W-SB-L2", 200), ("R-RECV", 409), ("R9-S9-L9", 404),
                                             ("R1-S1-L1", 404)])
def test_target_must_be_an_active_storage_spot(staff, db, approved, location, status):
    r = staff.post("/api/putaway", json={"lpn": "LPN00000002", "location": location})
    assert r.status_code == status, r.text
    if status == 200:
        row = db.query(InventoryItem).filter(InventoryItem.row_pos != "R-RECV").one()
        assert (row.row_pos, row.section, row.level) == (("15", "FRONT", "1") if location == "R15-GF-L1" else ("WALL", "BACK", "2"))


def test_refused_before_approval_unknown_and_not_received(manager, staff, db, spots):
    manager.post("/api/lpn/batches", json={"count": 2})
    rid = staff.post("/api/receipts", json={"po_number": "PO-X"}).json()["id"]
    staff.post(f"/api/receipts/{rid}/boxes", json={"lpn": "LPN00000001", "method": "MANUAL", "lines": [{"style": "A", "qty": 1}]})
    r = staff.post("/api/putaway", json={"lpn": "LPN00000001", "location": "R4-S21-L1"})
    assert r.status_code == 409 and "not approved yet" in r.json()["detail"]
    assert staff.post("/api/putaway", json={"lpn": "LPN00000002", "location": "R4-S21-L1"}).status_code == 409   # never received
    assert staff.post("/api/putaway", json={"lpn": "LPN00000099", "location": "R4-S21-L1"}).status_code == 404
    assert db.query(StockMovement).count() == 0


def test_short_r_recv_refuses_the_whole_box(staff, db, approved):
    row = db.query(InventoryItem).filter_by(row_pos="R-RECV", size="M").one()
    row.quantity = 5     # someone took 7 pcs out of receiving without moving the box
    db.commit()
    r = staff.post("/api/putaway", json={"lpn": "LPN00000001", "location": "R4-S21-L1"})
    assert r.status_code == 409 and "R-RECV holds only 5" in r.json()["detail"]
    assert qty(db, "VDAW-120", "S", "R-RECV") == 10 and db.query(InventoryItem).filter_by(row_pos="4").count() == 0


def test_putaway_respects_location_enforcement(staff, db, approved, monkeypatch):
    monkeypatch.setenv("PART2_LOCATIONS_ENFORCED", "1")
    assert staff.post("/api/putaway", json={"lpn": "LPN00000002", "location": "R4-S21-L1"}).status_code == 200
    assert db.query(InventoryItem).filter_by(row_pos="4").one().location_id is not None
