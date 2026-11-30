"""Receiving part 1: LPN labels issued and printed by the WMS; used or unknown numbers refused."""
import pytest
from sqlalchemy import text

from app.lpn import lpn_code, normalize_lpn
from app.models import Lpn, LpnLabelBatch


def test_codes_and_scans():
    assert lpn_code(1) == "LPN00000001" and lpn_code(12345678) == "LPN12345678"
    assert normalize_lpn(" lpn00000007 ") == "LPN00000007"
    assert normalize_lpn("https://x/lpn/LPN00000007") == "LPN00000007"


def test_issue_ranges_are_consecutive_and_recorded(manager, db):
    r1 = manager.post("/api/lpn/batches", json={"count": 100})
    assert r1.status_code == 200, r1.text
    assert r1.json() == {"id": 1, "first": "LPN00000001", "last": "LPN00000100", "count": 100}
    r2 = manager.post("/api/lpn/batches", json={"count": 5}).json()
    assert (r2["first"], r2["last"]) == ("LPN00000101", "LPN00000105")
    assert db.query(Lpn).count() == 105 and {s for (s,) in db.query(Lpn.status)} == {"PRINTED"}
    batches = manager.get("/api/lpn/batches").json()
    assert [b["first"] for b in batches] == ["LPN00000101", "LPN00000001"]
    assert batches[1]["printed_not_used"] == 100 and batches[1]["used"] == 0
    assert batches[1]["created_by"] == "Mgrtest Person"


@pytest.mark.parametrize("count", [0, -1, 1001])
def test_issue_refuses_bad_counts(manager, count):
    assert manager.post("/api/lpn/batches", json={"count": count}).status_code == 400


def test_labels_pdf_has_one_page_per_unused_number(manager, db):
    manager.post("/api/lpn/batches", json={"count": 3})
    r = manager.get("/api/lpn/batches/1/labels.pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert r.content.count(b"/Type /Page\n") + r.content.count(b"/Type /Page ") + r.content.count(b"/Type /Page>") == 3
    assert b"/MediaBox [ 0 0 288 432 ]" in r.content and "LPN00000001_LPN00000003_3" in r.headers["content-disposition"]
    db.execute(text("UPDATE lpns SET status = 'USED' WHERE code = 'LPN00000002'"))
    db.commit()
    r = manager.get("/api/lpn/batches/1/labels.pdf")
    assert "LPN00000001_LPN00000003_2" in r.headers["content-disposition"]   # a used number is never printed again
    assert manager.get("/api/lpn/batches/99/labels.pdf").status_code == 404


def test_status_check_refuses_unknown_used_void_and_garbage(staff, manager, db):
    manager.post("/api/lpn/batches", json={"count": 3})
    assert staff.get("/api/lpn/LPN00000001").json() == {"code": "LPN00000001", "status": "PRINTED", "usable": True}
    assert staff.get("/api/lpn/lpn00000001").status_code == 200
    db.execute(text("UPDATE lpns SET status = 'USED' WHERE code = 'LPN00000002'"))
    assert manager.post("/api/lpn/LPN00000003/void", json={"reason": "label torn"}).status_code == 200
    db.commit()
    assert staff.get("/api/lpn/LPN00000002").status_code == 409
    assert staff.get("/api/lpn/LPN00000003").status_code == 409
    assert staff.get("/api/lpn/LPN00000999").status_code == 404
    assert staff.get("/api/lpn/R3-S5-L2").status_code == 400


def test_database_guards_numbers_forever(manager, db):
    manager.post("/api/lpn/batches", json={"count": 2})
    db.execute(text("UPDATE lpns SET status = 'USED' WHERE code = 'LPN00000001'"))
    db.commit()
    for sql in ("UPDATE lpns SET status = 'PRINTED' WHERE code = 'LPN00000001'",   # no removed box: stays used
                "UPDATE lpns SET status = 'VOID', void_reason = 'x', voided_at = now(), voided_by = 1 "
                "WHERE code = 'LPN00000001'",                                      # used can't be voided
                "UPDATE lpns SET status = 'VOID' WHERE code = 'LPN00000002'",     # void needs reason / who / when
                "UPDATE lpns SET code = 'LPN00000009', number = 9 WHERE code = 'LPN00000002'",
                "DELETE FROM lpns WHERE code = 'LPN00000002'",
                "UPDATE lpns SET status = 'LOST' WHERE code = 'LPN00000002'"):
        with pytest.raises(Exception):
            db.execute(text(sql))
        db.rollback()
    with pytest.raises(Exception):  # code must match the number
        db.execute(text("INSERT INTO lpns (code, number, batch_id) VALUES ('LPN00000099', 98, 1)"))
    db.rollback()
    assert db.query(Lpn).count() == 2 and db.query(LpnLabelBatch).count() == 1


def test_lpn_admin_pages_and_api_need_a_supervisor(staff):
    assert staff.post("/api/lpn/batches", json={"count": 1}).status_code == 403
    assert staff.get("/api/lpn/batches").status_code == 403
    assert staff.get("/lpn", follow_redirects=False).status_code == 302


def test_void_only_printed_with_a_reason(manager, staff, db):
    manager.post("/api/lpn/batches", json={"count": 3})
    assert manager.post("/api/lpn/LPN00000001/void", json={"reason": "  "}).status_code == 400
    r = manager.post("/api/lpn/lpn00000001/void", json={"reason": "damaged label"})
    assert r.status_code == 200 and r.json() == {"code": "LPN00000001", "status": "VOID", "void_reason": "damaged label"}
    lpn = db.query(Lpn).filter_by(code="LPN00000001").one()
    assert lpn.voided_by is not None and lpn.voided_at is not None
    assert manager.post("/api/lpn/LPN00000001/void", json={"reason": "again"}).status_code == 409    # void is final
    db.execute(text("UPDATE lpns SET status = 'USED' WHERE code = 'LPN00000002'"))
    db.commit()
    assert manager.post("/api/lpn/LPN00000002/void", json={"reason": "x"}).status_code == 409        # never a used one
    assert manager.post("/api/lpn/LPN00000099/void", json={"reason": "x"}).status_code == 404
    assert staff.post("/api/lpn/LPN00000003/void", json={"reason": "x"}).status_code == 403
    batches = manager.get("/api/lpn/batches").json()
    assert (batches[0]["printed_not_used"], batches[0]["used"], batches[0]["void"]) == (1, 1, 1)
