"""Receiving part 3: box scan. LPN must be printed and unused; rows from the photo reader or typed; LPN becomes USED."""
import base64
import json

import httpx
import pytest

from app.models import Lpn, ReceiptBox, ReceiptBoxLine

PHOTO = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff fake jpeg").decode()


@pytest.fixture
def setup(manager, staff):
    manager.post("/api/lpn/batches", json={"count": 3})
    rid = staff.post("/api/receipts", json={"po_number": "PO-7"}).json()["id"]
    return rid


def test_manual_box_with_several_sizes(staff, db, setup):
    r = staff.post(f"/api/receipts/{setup}/boxes", json={"lpn": "lpn00000001", "method": "MANUAL", "lines": [
        {"style": " vdaw-120 ", "color": "black", "size": "s", "qty": "6"},
        {"style": "VDAW-120", "color": "BLACK", "size": "M", "qty": 12},
        {"style": "VDAW-121", "color": "", "size": "", "qty": "3"},
    ]})
    assert r.status_code == 200, r.text
    assert r.json()["lpn"] == "LPN00000001" and r.json()["pieces"] == 21
    lpn = db.query(Lpn).filter_by(code="LPN00000001").one()
    assert lpn.status == "USED" and lpn.used_by is not None and lpn.used_at is not None
    lines = db.query(ReceiptBoxLine).order_by(ReceiptBoxLine.line_no).all()
    assert [(x.style, x.color, x.size, x.qty) for x in lines] == [
        ("VDAW-120", "BLACK", "S", 6), ("VDAW-120", "BLACK", "M", 12), ("VDAW-121", "STANDARD", "OS", 3)]
    d = staff.get(f"/api/receipts/{setup}").json()
    assert d["box_count"] == 1 and d["received_pieces"] == 21 and d["boxes"][0]["entry_method"] == "MANUAL"


def test_used_unknown_and_garbage_lpns_refused(staff, db, setup):
    ok = {"method": "MANUAL", "lines": [{"style": "A", "qty": "1"}]}
    assert staff.post(f"/api/receipts/{setup}/boxes", json={"lpn": "LPN00000001", **ok}).status_code == 200
    again = staff.post(f"/api/receipts/{setup}/boxes", json={"lpn": "LPN00000001", **ok})
    assert again.status_code == 409 and "already used" in again.json()["detail"]
    assert staff.post(f"/api/receipts/{setup}/boxes", json={"lpn": "LPN00000777", **ok}).status_code == 404
    assert staff.post(f"/api/receipts/{setup}/boxes", json={"lpn": "R3-S5-L2", **ok}).status_code == 400
    assert db.query(ReceiptBox).count() == 1


@pytest.mark.parametrize("lines,msg", [
    ([], "at least one row"),
    ([{"style": "", "qty": "2"}], "style is missing"),
    ([{"style": "A", "qty": "0"}], "whole number above 0"),
    ([{"style": "A", "qty": "1.5"}], "whole number above 0"),
    ([{"style": "A", "qty": "-3"}], "whole number above 0"),
    ([{"style": "A", "qty": ""}], "whole number above 0"),
])
def test_bad_rows_refuse_the_whole_box(staff, db, setup, lines, msg):
    r = staff.post(f"/api/receipts/{setup}/boxes", json={"lpn": "LPN00000002", "method": "MANUAL", "lines": lines})
    assert r.status_code == 400 and msg in r.json()["detail"]
    assert db.query(ReceiptBox).count() == 0
    assert db.query(Lpn).filter_by(code="LPN00000002").one().status == "PRINTED"   # still usable


def test_photo_read_keeps_only_style_color_size_qty(staff, setup, monkeypatch):
    class Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"style": "vdbp-039", "color": "camo", "size": None, "quantity": 24, "pcs_per_box": 8, "brand": "VON DUTCH",
                    "raw_text": "VDBP-039 CAMO 24 PCS MADE IN ...", "warehouse_locations": [{"location": "R4"}]}

    seen = {}

    def fake_post(url, json=None, timeout=None):
        seen.update(url=url, json=json)
        return Resp()

    monkeypatch.setenv("VISION_SERVICE_URL", "http://vision.test:8002")
    monkeypatch.setattr(httpx, "post", fake_post)   # read_box_photo calls httpx.post
    r = staff.post(f"/api/receipts/{setup}/photo-read", json={"image_data": PHOTO})
    assert r.status_code == 200, r.text
    assert seen["url"] == "http://vision.test:8002/scan/api/analyze" and seen["json"] == {"image_data": PHOTO}
    assert r.json() == {"rows": [{"style": "VDBP-039", "color": "CAMO", "size": "", "qty": 24}],
                        "result": {"style": "VDBP-039", "color": "CAMO", "size": None, "qty": 24}}


def test_photo_reader_down_is_a_clear_503(staff, setup, monkeypatch):
    def boom(*a, **k):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "post", boom)
    r = staff.post(f"/api/receipts/{setup}/photo-read", json={"image_data": PHOTO})
    assert r.status_code == 503 and "enter the box manually" in r.json()["detail"].lower()


def test_photo_box_keeps_the_photo_and_reader_result(staff, db, setup):
    r = staff.post(f"/api/receipts/{setup}/boxes", json={
        "lpn": "LPN00000003", "method": "PHOTO", "image_data": PHOTO,
        "vision_result": {"style": "VDBP-039", "color": "CAMO", "size": None, "qty": 24},
        "lines": [{"style": "VDBP-039", "color": "CAMO", "size": "OS", "qty": "24"}]})
    assert r.status_code == 200, r.text
    b = db.query(ReceiptBox).one()
    assert b.entry_method == "PHOTO" and b.photo == b"\xff\xd8\xff fake jpeg" and b.photo_content_type == "image/jpeg"
    assert json.loads(b.vision_result)["qty"] == 24
    img = staff.get(f"/api/receipts/{setup}/boxes/{b.id}/photo")
    assert img.status_code == 200 and img.content == b"\xff\xd8\xff fake jpeg"
    no_photo = staff.post(f"/api/receipts/{setup}/boxes", json={"lpn": "LPN00000001", "method": "PHOTO",
                                                                "lines": [{"style": "A", "qty": "1"}]})
    assert no_photo.status_code == 400


def test_no_boxes_on_a_closed_receipt(staff, db, setup):
    from app.models import Receipt
    db.query(Receipt).filter_by(id=setup).update({"status": "FINISHED", "finished_by": 1, "finished_at": Receipt.created_at})
    db.commit()
    r = staff.post(f"/api/receipts/{setup}/boxes", json={"lpn": "LPN00000001", "method": "MANUAL",
                                                         "lines": [{"style": "A", "qty": "1"}]})
    assert r.status_code == 409
    assert db.query(Lpn).filter_by(code="LPN00000001").one().status == "PRINTED"
