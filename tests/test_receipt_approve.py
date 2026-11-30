"""Receiving part 5: supervisor approval adds every box row to Part 2 stock at R-RECV with RECEIPT movements."""
import base64

import pytest

from app.models import InventoryItem, Location, Receipt, StockMovement
from tests.conftest import make_user


def b64(data: bytes) -> str:
    return "data:text/csv;base64," + base64.b64encode(data).decode()


@pytest.fixture
def recv(db):
    uid = make_user(db, "locmaker", role="ADMIN").id
    for code, t in (("R-RECV", "RECEIVING"), ("R-STAGE", "STAGING")):
        db.add(Location(code=code, location_type=t, created_by=uid))
    db.commit()
    return db.query(Location).filter_by(code="R-RECV").one().id


def finished_receipt(manager, staff, packing=b"Style,Color,Size,Qty\nVDAW-120,Black,S,6\nVDAW-120,Black,M,12\n", boxes=None):
    manager.post("/api/lpn/batches", json={"count": 5})
    rid = staff.post("/api/receipts", json={"po_number": "PO-9"}).json()["id"]
    if packing:
        staff.post(f"/api/receipts/{rid}/files", json={"kind": "PACKING_LIST", "filename": "pl.csv", "data_base64": b64(packing)})
    for lpn, lines in (boxes or [("LPN00000001", [{"style": "VDAW-120", "color": "BLACK", "size": "S", "qty": 6}]),
                                 ("LPN00000002", [{"style": "VDAW-120", "color": "BLACK", "size": "M", "qty": 12}])]):
        r = staff.post(f"/api/receipts/{rid}/boxes", json={"lpn": lpn, "method": "MANUAL", "lines": lines})
        assert r.status_code == 200, r.text
    assert staff.post(f"/api/receipts/{rid}/finish").status_code == 200
    return rid


def test_approve_balanced_receipt_adds_stock_at_r_recv(manager, staff, db, recv):
    rid = finished_receipt(manager, staff)
    allbirds = InventoryItem(style="TB1WJBK", line="2", section="1", level="4", warehouse_part="PART_1",
                             location="Line 2 • Sec 1 • Lvl 4", quantity=20)
    db.add(allbirds)
    db.commit()
    r = manager.post(f"/api/receipts/{rid}/approve", json={})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "APPROVED" and r.json()["approved_by"] == "Mgrtest Person"
    assert r.json()["approved"] == {"lines": 2, "pieces": 18, "accepted_differences": False}
    rows = db.query(InventoryItem).filter_by(row_pos="R-RECV").order_by(InventoryItem.size).all()
    assert [(i.style, i.color, i.size, i.quantity, i.warehouse_part, i.location_id, i.section, i.level) for i in rows] == [
        ("VDAW-120", "BLACK", "M", 12, "PART_2", recv, None, None), ("VDAW-120", "BLACK", "S", 6, "PART_2", recv, None, None)]
    mv = db.query(StockMovement).filter_by(movement_type="RECEIPT").order_by(StockMovement.id).all()
    assert [(m.change_amount, m.staff_name) for m in mv] == [(6, "Mgrtest Person"), (12, "Mgrtest Person")]
    assert mv[0].reason == "Receipt #1 PO PO-9 · LPN00000001 -> R-RECV"
    db.refresh(allbirds)
    assert allbirds.quantity == 20
    assert manager.post(f"/api/receipts/{rid}/approve", json={}).status_code == 409    # never twice


def test_same_item_in_two_boxes_adds_to_one_row(manager, staff, db, recv):
    rid = finished_receipt(manager, staff, packing=None, boxes=[
        ("LPN00000001", [{"style": "VDBP-039", "color": "CAMO", "size": "OS", "qty": 8}]),
        ("LPN00000002", [{"style": "VDBP-039", "color": "CAMO", "size": "OS", "qty": 8}])])
    r = manager.post(f"/api/receipts/{rid}/approve", json={"accept_differences": True, "note": "no packing list sent"})
    assert r.status_code == 200, r.text
    row = db.query(InventoryItem).filter_by(row_pos="R-RECV").one()
    assert row.quantity == 16 and db.query(StockMovement).filter_by(item_id=row.id).count() == 2


def test_differences_need_explicit_acceptance_and_a_note(manager, staff, db, recv):
    rid = finished_receipt(manager, staff, boxes=[("LPN00000001", [{"style": "VDAW-120", "color": "BLACK", "size": "S", "qty": 5}])])
    r = manager.post(f"/api/receipts/{rid}/approve", json={})
    assert r.status_code == 409 and "differ from the packing list" in r.json()["detail"]
    assert manager.post(f"/api/receipts/{rid}/approve", json={"accept_differences": True, "note": "  "}).status_code == 400
    assert db.query(InventoryItem).count() == 0 and db.get(Receipt, rid).status == "FINISHED"
    r = manager.post(f"/api/receipts/{rid}/approve", json={"accept_differences": True, "note": "1 pc short, 1 size missing"})
    assert r.status_code == 200 and r.json()["accepted_differences"] is True
    assert r.json()["approval_note"] == "1 pc short, 1 size missing"


def test_approve_refusals(manager, staff, db):
    rid = finished_receipt(manager, staff)
    r = manager.post(f"/api/receipts/{rid}/approve", json={})   # no R-RECV location yet
    assert r.status_code == 409 and "R-RECV" in r.json()["detail"]
    assert staff.post(f"/api/receipts/{rid}/approve", json={}).status_code == 403
    open_rid = staff.post("/api/receipts", json={"po_number": "PO-OPEN"}).json()["id"]
    assert manager.post(f"/api/receipts/{open_rid}/approve", json={}).status_code == 409
    assert db.query(InventoryItem).count() == 0
