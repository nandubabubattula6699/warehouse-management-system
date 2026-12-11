"""Location labels: plain-code QR (never Micro QR), size per print, 'print many' selection and the test label."""
import segno

from app.location_labels import MAX_LABELS, make_qr, parse_selection, qr_content, resolve_selection
from app.models import Location
from tests.conftest import make_user
from tests.test_location_labels import _pages


def _spots(db, extra=()):
    uid = make_user(db, "selmaker", role="ADMIN").id
    rows = [(8, s, lv) for s in (30, 31, 32) for lv in (1, 2, 3)] + list(extra)
    for r, s, lv in rows:
        db.add(Location(code=f"R{r}-S{s}-L{lv}", location_type="STORAGE", area="SHELF", row_no=r, section_no=s,
                        level_no=lv, created_by=uid))
    db.add(Location(code="W-SF-L1", location_type="STORAGE", area="WALL_FRONT", level_no=1, created_by=uid))
    db.add(Location(code="W-SF-L2", location_type="STORAGE", area="WALL_FRONT", level_no=2, created_by=uid))
    db.add(Location(code="R-RECV", location_type="RECEIVING", created_by=uid))
    db.commit()
    off = db.query(Location).filter_by(code="R8-S31-L2").one()
    off.is_active = False
    db.commit()
    return db.query(Location).all()


def test_label_qr_holds_the_plain_code_and_is_never_micro():
    assert qr_content("{code}", "https://x", "R8-S32-L2") == "R8-S32-L2"
    assert segno.make("R8-S32-L2", error="m").is_micro   # why make_qr exists
    q = make_qr("R8-S32-L2")
    assert not q.is_micro and q.designator.startswith("1")


def test_parse_selection():
    codes, ranges, errors = parse_selection("r3-s5-l2, R8-S30-L1 .. R8-S32-L4;W-SF-L1..W-SF-L2\nR-RECV")
    assert codes == ["R3-S5-L2", "R-RECV"]
    assert ranges == [("R8-S30-L1", "R8-S32-L4"), ("W-SF-L1", "W-SF-L2")]
    assert errors == []
    _, _, errors = parse_selection("nope R1-S1-L1..R2-S1-L1 W-SF-L1..W-SB-L1 R8-S1-L1..R8-GF-L1 A..B..C")
    assert len(errors) == 5


def test_resolve_selection_range_lists_missing_and_inactive(db):
    sel = resolve_selection("R8-S30-L1..R8-S32-L4, R9-S1-L1, W-SF-L1..W-SF-L2, R-RECV", _spots(db))
    printed = [x.code for x in sel["print"]]
    assert printed == [f"R8-S{s}-L{lv}" for s in (30, 31, 32) for lv in (1, 2, 3) if (s, lv) != (31, 2)] + \
        ["W-SF-L1", "W-SF-L2", "R-RECV"]
    assert sel["inactive"] == ["R8-S31-L2"]
    assert sel["missing"] == ["R9-S1-L1", "R8-S32-L4"]   # typed code that is no spot; range end with no level 4
    assert sel["errors"] == []


def test_selection_preview_and_print(manager, db):
    _spots(db)
    r = manager.get("/api/locations/labels/selection", params={"codes": "R8-S30-L1..R8-S30-L3, R8-S31-L2, R9-S9-L9"})
    body = r.json()
    assert r.status_code == 200 and body["print"] == ["R8-S30-L1", "R8-S30-L2", "R8-S30-L3"]
    assert body["inactive"] == ["R8-S31-L2"] and body["missing"] == ["R9-S9-L9"] and body["can_print"]
    pdf = manager.get("/api/locations/labels.pdf", params={"codes": "R8-S30-L1..R8-S30-L3, R8-S31-L2", "size": "4x2"})
    assert pdf.status_code == 200 and _pages(pdf.content) == 3
    assert b"/MediaBox [ 0 0 288 144 ]" in pdf.content and "selection_3_4x2in" in pdf.headers["content-disposition"]


def test_selection_refuses_errors_empty_and_too_many(manager, db, monkeypatch):
    _spots(db)
    assert manager.get("/api/locations/labels.pdf", params={"codes": "R8-S30-L1, bogus"}).status_code == 400
    assert manager.get("/api/locations/labels.pdf", params={"codes": "R8-S31-L2"}).status_code == 404  # inactive only
    assert manager.get("/api/locations/labels.pdf", params={"codes": "R8-S30-L1", "row": "8"}).status_code == 400
    monkeypatch.setattr("app.location_labels.MAX_LABELS", 2)
    r = manager.get("/api/locations/labels.pdf", params={"codes": "R8-S30-L1..R8-S30-L3"})
    assert r.status_code == 400 and "at most 2" in r.json()["detail"]
    assert MAX_LABELS == 500


def test_size_per_print_and_bad_size(manager, db):
    _spots(db)
    r = manager.get("/api/locations/labels.pdf", params={"code": "R8-S30-L1", "size": "4x6"})
    assert r.status_code == 200 and b"/MediaBox [ 0 0 288 432 ]" in r.content
    assert manager.get("/api/locations/labels.pdf", params={"code": "R8-S30-L1", "size": "3x9"}).status_code == 400


def test_test_label(manager):
    for size, box in (("4x6", b"/MediaBox [ 0 0 288 432 ]"), ("4x2", b"/MediaBox [ 0 0 288 144 ]")):
        r = manager.get("/api/locations/labels/test.pdf", params={"size": size})
        assert r.status_code == 200 and box in r.content and _pages(r.content) == 1
        assert "test_label_R8-S32-L2" in r.headers["content-disposition"]
    assert manager.get("/api/locations/labels/test.pdf", params={"code": "R-RECV"}).status_code == 400


def test_tick_list_codes(manager, db):
    _spots(db)
    rows = manager.get("/api/locations/codes", params={"row": "8"}).json()
    assert [x["code"] for x in rows][:3] == ["R8-S30-L1", "R8-S30-L2", "R8-S30-L3"] and len(rows) == 9
    assert {x["code"]: x["active"] for x in rows}["R8-S31-L2"] is False
    assert [x["code"] for x in manager.get("/api/locations/codes", params={"row": "WALL"}).json()] == \
        ["W-SF-L1", "W-SF-L2"]
    assert manager.get("/api/locations/codes", params={"row": "X"}).status_code == 400


def test_new_label_endpoints_need_a_supervisor(staff):
    for url in ("/api/locations/labels/selection?codes=R8-S30-L1", "/api/locations/labels/test.pdf",
                "/api/locations/codes?row=8"):
        assert staff.get(url).status_code == 403
