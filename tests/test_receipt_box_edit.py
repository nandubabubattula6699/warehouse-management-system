"""Box edit / remove while the receipt is OPEN: old rows and removed boxes stay on record; LPN back to PRINTED."""
import json

import pytest
from sqlalchemy import text

from app.models import Lpn, ReceiptBox, ReceiptBoxChange, ReceiptBoxLine


@pytest.fixture
def boxed(manager, staff):
    manager.post("/api/lpn/batches", json={"count": 3})
    rid = staff.post("/api/receipts", json={"po_number": "PO-ED"}).json()["id"]
    r = staff.post(f"/api/receipts/{rid}/boxes", json={"lpn": "LPN00000001", "method": "MANUAL", "lines": [
        {"style": "VDAW-120", "color": "BLACK", "size": "S", "qty": 6}, {"style": "VDAW-120", "color": "BLACK", "size": "M", "qty": 12}]})
    return rid, r.json()["box_id"]


def test_edit_replaces_rows_keeps_old_ones_and_records_the_change(staff, db, boxed):
    rid, box_id = boxed
    r = staff.put(f"/api/receipts/{rid}/boxes/{box_id}", json={"lines": [
        {"style": "VDAW-120", "color": "BLACK", "size": "S", "qty": 5},
        {"style": "VDAW-120", "color": "BLACK", "size": "L", "qty": 7}]})
    assert r.status_code == 200, r.text
    assert r.json()["pieces"] == 12
    d = staff.get(f"/api/receipts/{rid}").json()
    assert [(x["size"], x["qty"]) for x in d["boxes"][0]["lines"]] == [("S", 5), ("L", 7)] and d["received_pieces"] == 12
    all_lines = db.query(ReceiptBoxLine).order_by(ReceiptBoxLine.line_no).all()
    assert [(x.line_no, x.size, x.replaced_at is not None) for x in all_lines] == [
        (1, "S", True), (2, "M", True), (3, "S", False), (4, "L", False)]
    ch = db.query(ReceiptBoxChange).one()
    assert ch.action == "EDIT" and ch.changed_by is not None
    assert [x["size"] for x in json.loads(ch.lines_before)] == ["S", "M"] and [x["size"] for x in json.loads(ch.lines_after)] == ["S", "L"]
    cmp = staff.get(f"/api/receipts/{rid}/compare").json()
    assert cmp["received_total"] == 12
    assert staff.put(f"/api/receipts/{rid}/boxes/{box_id}", json={"lines": [{"style": "", "qty": 1}]}).status_code == 400


def test_remove_box_keeps_it_on_record_and_frees_the_lpn(staff, db, boxed):
    rid, box_id = boxed
    r = staff.post(f"/api/receipts/{rid}/boxes/{box_id}/remove", json={"reason": "scanned the wrong box"})
    assert r.status_code == 200 and r.json() == {"box_id": box_id, "lpn": "LPN00000001", "lpn_status": "PRINTED"}
    box = db.get(ReceiptBox, box_id)
    assert box.removed_at is not None and box.removed_by is not None
    assert db.query(ReceiptBoxLine).filter_by(box_id=box_id).count() == 2     # rows kept
    ch = db.query(ReceiptBoxChange).one()
    assert (ch.action, ch.reason) == ("REMOVE", "scanned the wrong box")
    lpn = db.query(Lpn).filter_by(code="LPN00000001").one()
    assert (lpn.status, lpn.used_at, lpn.used_by) == ("PRINTED", None, None)
    d = staff.get(f"/api/receipts/{rid}").json()
    assert d["box_count"] == 0 and d["received_pieces"] == 0
    assert staff.post(f"/api/receipts/{rid}/boxes/{box_id}/remove", json={}).status_code == 409
    again = staff.post(f"/api/receipts/{rid}/boxes", json={"lpn": "LPN00000001", "method": "MANUAL",
                                                           "lines": [{"style": "VDBP-039", "qty": 8}]})
    assert again.status_code == 200 and db.query(ReceiptBox).filter_by(lpn_id=lpn.id).count() == 2   # label reused
    assert staff.post(f"/api/receipts/{rid}/finish").status_code == 200


def test_no_edit_or_remove_after_finish(staff, db, boxed):
    rid, box_id = boxed
    assert staff.post(f"/api/receipts/{rid}/finish").status_code == 200
    assert staff.put(f"/api/receipts/{rid}/boxes/{box_id}", json={"lines": [{"style": "A", "qty": 1}]}).status_code == 409
    assert staff.post(f"/api/receipts/{rid}/boxes/{box_id}/remove", json={}).status_code == 409
    assert db.query(ReceiptBoxChange).count() == 0
    assert db.query(Lpn).filter_by(code="LPN00000001").one().status == "USED"


def test_box_on_another_receipt_or_unknown(staff, boxed):
    rid, box_id = boxed
    other = staff.post("/api/receipts", json={"po_number": "PO-OTHER"}).json()["id"]
    assert staff.post(f"/api/receipts/{other}/boxes/{box_id}/remove", json={}).status_code == 404
    assert staff.put(f"/api/receipts/{rid}/boxes/999", json={"lines": [{"style": "A", "qty": 1}]}).status_code == 404


def test_change_record_is_append_only(staff, db, boxed):
    rid, box_id = boxed
    staff.post(f"/api/receipts/{rid}/boxes/{box_id}/remove", json={})
    for sql in ("UPDATE receipt_box_changes SET reason = 'x'", "DELETE FROM receipt_box_changes"):
        with pytest.raises(Exception, match="append-only"):
            db.execute(text(sql))
        db.rollback()
