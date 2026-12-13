"""Boxes (LPN), PR C: Label boxes from shelf stock, 4x2 Code 128 labels (print once, reprint with a reason), Lookup.
Part 2 storage spots only, Allbirds never boxed, labelling moves no stock, nothing deleted, every box action recorded
with the logged-in user."""
import json
import shutil
import subprocess

import pytest
from reportlab.graphics.barcode.code128 import Code128
from reportlab.lib.units import inch
from reportlab.pdfbase.pdfmetrics import stringWidth
from sqlalchemy import text

from app.database import engine
from app.box_labels import MARGIN, SMALLEST, WIDTH_IN, label_texts
from app.boxes import contents_summary
from app.location_labels import PRINTER_DOT, barcode_bar_width
from app.models import Box, BoxEvent, BoxLine, InventoryItem, StockMovement
from tests.conftest import ROOT
from tests import test_stock_scan as stock_scan_tests

spots = stock_scan_tests.spots          # fixture: R3-S5-L2, R3-GF-L1, W-SB-L2, R-RECV, R9-S9-L9 (off)
p2 = stock_scan_tests.p2
allbirds_row = stock_scan_tests.allbirds_row
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


def label(client, body):
    p = client.post("/api/boxes/label/preview", json=body)
    assert p.status_code == 200, p.text
    return p.json(), client.post("/api/boxes/label/apply", json={**body, "plan_hash": p.json()["plan_hash"]})


def one(item_id, qty):
    return {"lines": [{"item_id": item_id, "qty": qty}]}


def stock_state(db):
    """Every stock row and movement: labelling must not change either."""
    db.expire_all()
    rows = [(i.id, i.quantity, i.is_active, i.location_id) for i in db.query(InventoryItem).order_by(InventoryItem.id)]
    return rows, db.query(StockMovement).count()


# ------------------------------------------------------------------------------------------------ access
def test_admin_or_manager_only_lookup_for_everyone(staff, anon, manager, db, spots):
    a = p2(db, "VDBP-039", 24)
    for url in ("/api/boxes/spot?code=R3-S5-L2",):
        assert staff.get(url).status_code == 403 and anon.get(url).status_code == 401
    body = {"code": "R3-S5-L2", "boxes": [one(a, 24)]}
    assert staff.post("/api/boxes/label/preview", json=body).status_code == 403
    assert staff.post("/api/boxes/label/apply", json={**body, "plan_hash": "x"}).status_code == 403
    assert staff.post("/api/boxes/labels.pdf", json={"codes": ["LPN10000001"]}).status_code == 403
    assert staff.get("/boxes", follow_redirects=False).headers["location"] == "/"
    assert anon.get("/boxes", follow_redirects=False).headers["location"] == "/login?next=/boxes"
    page = manager.get("/boxes")
    assert page.status_code == 200 and "/static/scanner.js" in page.text and "/static/boxes.js" in page.text

    _, r = label(manager, body)
    assert r.status_code == 200
    assert staff.get("/api/boxes/lookup", params={"q": "LPN10000001"}).status_code == 200   # read only, any user
    assert anon.get("/api/boxes/lookup", params={"q": "LPN10000001"}).status_code == 401


@pytest.mark.parametrize("code,status", [("R1-S1-L1", 404), ("R9-S9-L9", 409), ("R-RECV", 409)])
def test_only_active_storage_spots(manager, spots, code, status):
    assert manager.get("/api/boxes/spot", params={"code": code}).status_code == status
    assert manager.post("/api/boxes/label/preview", json={"code": code, "boxes": [one(1, 1)]}).status_code == status


# ------------------------------------------------------------------------------------------------ labelling
def test_whole_row_one_box_moves_no_stock(manager, db, spots):
    a = p2(db, "VDBP-039", 24, size="M")
    before = stock_state(db)
    v = manager.get("/api/boxes/spot", params={"code": "https://x/loc/R3-S5-L2"}).json()
    assert v["rows"][0]["free"] == 24 and v["boxes"] == []

    plan, r = label(manager, {"code": "R3-S5-L2", "boxes": [one(a, 24)], "note": "test spot"})
    assert plan["can_apply"] and plan["pieces"] == 24
    assert r.status_code == 200, r.text
    assert r.json()["boxes"] == ["LPN10000001"]
    assert stock_state(db) == before                       # no stock row or movement changed

    db.expire_all()
    box = db.query(Box).one()
    assert (box.code, box.number, box.state, box.source, box.location_id) == (
        "LPN10000001", 10000001, "IN_STOCK", "SHELF", spots["R3-S5-L2"])
    ln = db.query(BoxLine).one()
    assert (ln.item_id, ln.style, ln.color, ln.size, ln.qty) == (a, "VDBP-039", "BLACK", "M", 24)
    ev = db.query(BoxEvent).one()
    assert ev.event == "LABELLED" and ev.to_location_id == spots["R3-S5-L2"] and "test spot" in ev.note
    assert ev.created_by == box.created_by == ln.created_by     # the logged-in manager

    v = manager.get("/api/boxes/spot", params={"code": "R3-S5-L2"}).json()
    assert v["rows"][0]["boxed"] == 24 and v["rows"][0]["free"] == 0 and v["boxes"][0]["code"] == "LPN10000001"


def test_split_and_mixed_boxes_numbers_in_order(manager, db, spots):
    a = p2(db, "VDBP-039", 20, size="S", pcs=8)
    b = p2(db, "VDBP-039", 10, size="M", color="CAMO")
    plan, r = label(manager, {"code": "R3-S5-L2", "boxes": [
        one(a, 8), one(a, 8), {"lines": [{"item_id": a, "qty": 4}, {"item_id": b, "qty": 10}]}]})
    assert r.status_code == 200, r.text
    assert r.json()["boxes"] == ["LPN10000001", "LPN10000002", "LPN10000003"]
    assert plan["boxes"][2]["summary"]["mixed"] and plan["boxes"][2]["summary"]["line_count"] == 2
    v = manager.get("/api/boxes/lookup", params={"q": "lpn10000003"}).json()
    assert v["summary"]["mixed"] and v["summary"]["total"] == 14 and v["check"] == []


def test_never_more_in_boxes_than_the_row_has(manager, db, spots):
    a = p2(db, "VDBP-039", 24)
    plan = manager.post("/api/boxes/label/preview", json={"code": "R3-S5-L2", "boxes": [one(a, 20), one(a, 5)]}).json()
    assert not plan["can_apply"] and "only 24" in plan["problems"][0]
    _, r = label(manager, {"code": "R3-S5-L2", "boxes": [one(a, 20)]})
    assert r.status_code == 200
    plan = manager.post("/api/boxes/label/preview", json={"code": "R3-S5-L2", "boxes": [one(a, 5)]}).json()
    assert not plan["can_apply"] and "only 4" in plan["problems"][0]
    r = manager.post("/api/boxes/label/apply", json={"code": "R3-S5-L2", "boxes": [one(a, 5)],
                                                     "plan_hash": plan["plan_hash"]})
    assert r.status_code == 409 and db.query(Box).count() == 1


@pytest.mark.parametrize("boxes,expect", [
    ([{"lines": []}], "no lines"),
    ([{"lines": [{"item_id": "A", "qty": 1}]}], "no stock row"),
    ([{"lines": [{"item_id": 999, "qty": 1}]}], "no longer active"),
    ([{"lines": [{"item_id": 1, "qty": 0}]}], "whole number"),
    ([{"lines": [{"item_id": 1, "qty": "2.5"}]}], "whole number"),
    ([{"lines": [{"item_id": 1, "qty": 1}, {"item_id": 1, "qty": 1}]}], "listed twice"),
])
def test_bad_lines_are_listed_never_guessed(manager, db, spots, boxes, expect):
    p2(db, "VDBP-039", 24)
    plan = manager.post("/api/boxes/label/preview", json={"code": "R3-S5-L2", "boxes": boxes}).json()
    assert not plan["can_apply"] and expect in " ".join(plan["boxes"][0]["errors"])


def test_rows_of_other_spots_and_allbirds_are_refused(manager, db, spots):
    other = p2(db, "VDBP-039", 24, row="3", sec="6", lvl="2")       # another spot
    ab = allbirds_row(db)                                            # Allbirds, Part 1
    bad = p2(db, "A12501", 5)                                        # Allbirds style on a Part 2 row (bad data)
    for item_id, expect in ((other, "no longer active"), (ab, "no longer active"), (bad, "Allbirds")):
        plan = manager.post("/api/boxes/label/preview", json={"code": "R3-S5-L2", "boxes": [one(item_id, 1)]}).json()
        assert not plan["can_apply"] and expect in " ".join(plan["boxes"][0]["errors"]), item_id
    assert db.query(BoxLine).count() == 0


def test_apply_refuses_a_stale_preview(manager, admin, db, spots):
    a = p2(db, "VDBP-039", 24)
    body = {"code": "R3-S5-L2", "boxes": [one(a, 10)]}
    plan = manager.post("/api/boxes/label/preview", json=body).json()
    _, r = label(admin, {"code": "R3-S5-L2", "boxes": [one(a, 4)]})      # someone else boxes pieces meanwhile
    assert r.status_code == 200
    r = manager.post("/api/boxes/label/apply", json={**body, "plan_hash": plan["plan_hash"]})
    assert r.status_code == 409 and "changed since your preview" in r.json()["detail"]
    assert db.query(Box).count() == 1
    assert manager.post("/api/boxes/label/apply", json=body).status_code == 400   # no preview at all


# ------------------------------------------------------------------------------------------------ printing
def test_first_print_then_reprint_only_with_a_reason(manager, db, spots):
    a = p2(db, "VDBP-039", 24)
    label(manager, {"code": "R3-S5-L2", "boxes": [one(a, 24)]})
    r = manager.post("/api/boxes/labels.pdf", json={"codes": ["LPN10000001"]})
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF")
    r = manager.post("/api/boxes/labels.pdf", json={"codes": ["LPN10000001"]})
    assert r.status_code == 409 and "needs a reason" in r.json()["detail"]
    r = manager.post("/api/boxes/labels.pdf", json={"codes": ["LPN10000001"], "reason": "label torn"})
    assert r.status_code == 200
    db.expire_all()
    events = [(e.event, e.note) for e in db.query(BoxEvent).order_by(BoxEvent.id)]
    assert events == [("LABELLED", "Labelled at R3-S5-L2"), ("LABEL_PRINTED", None), ("REPRINTED", "label torn")]


def test_print_refuses_unknown_bad_and_empty_boxes(manager, db, spots):
    a = p2(db, "VDBP-039", 24)
    label(manager, {"code": "R3-S5-L2", "boxes": [one(a, 12), one(a, 12)]})
    assert manager.post("/api/boxes/labels.pdf", json={"codes": ["LPN10000009"]}).status_code == 404
    assert manager.post("/api/boxes/labels.pdf", json={"codes": ["R3-S5-L2"]}).status_code == 400
    assert manager.post("/api/boxes/labels.pdf", json={"codes": []}).status_code == 400
    with engine.begin() as conn:
        conn.execute(text("UPDATE boxes SET state = 'EMPTY', location_id = NULL WHERE code = 'LPN10000002'"))
    r = manager.post("/api/boxes/labels.pdf", json={"codes": ["LPN10000001", "LPN10000002"]})
    assert r.status_code == 409 and "LPN10000002" in r.json()["detail"]
    db.expire_all()
    assert db.query(BoxEvent).filter(BoxEvent.event != "LABELLED").count() == 0   # all or nothing


# ------------------------------------------------------------------------------------------------ lookup
def test_lookup_box_and_spot_and_check_flag(manager, staff, db, spots):
    a = p2(db, "VDBP-039", 24, size="M")
    label(manager, {"code": "R3-S5-L2", "boxes": [one(a, 24)]})
    v = staff.get("/api/boxes/lookup", params={"q": "https://x/loc/LPN10000001"}).json()
    assert v["location"] == "R3-S5-L2" and v["state"] == "IN_STOCK" and v["lines"][0]["qty"] == 24
    assert v["summary"]["size_parts"] == ["M 24"] and v["check"] == [] and v["events"][0]["event"] == "LABELLED"
    assert v["events"][0]["by"] == "Mgrtest Person"

    loc = staff.get("/api/locations/lookup", params={"q": "R3-S5-L2"}).json()
    assert loc["items"][0]["in_boxes"] == 24 and loc["pieces_in_boxes"] == 24 and loc["boxes"][0]["code"] == "LPN10000001"
    assert loc["pieces"] == 24 and loc["rows"] == 1                                      # older keys unchanged

    # Another screen lowers the row below what the box holds: Lookup says "check", nothing is changed.
    with engine.begin() as conn:
        conn.execute(text("UPDATE inventory_items SET quantity = 20 WHERE id = :i"), {"i": a})
    v = staff.get("/api/boxes/lookup", params={"q": "LPN10000001"}).json()
    assert len(v["check"]) == 1 and "boxes hold 24" in v["check"][0] and v["lines"][0]["qty"] == 24

    assert staff.get("/api/boxes/lookup", params={"q": "LPN99999999"}).status_code == 404
    assert staff.get("/api/boxes/lookup", params={"q": "R3-S5-L2"}).status_code == 400


# ------------------------------------------------------------------------------------------------ label layout
def test_summary_sizes_in_size_order_and_mixed():
    s = contents_summary([{"style": "VDBP-039", "color": "CAMO", "size": sz, "qty": q}
                          for sz, q in (("XL", 4), ("S", 6), ("M", 6), ("XS", 4), ("L", 4))])
    assert not s["mixed"] and s["size_parts"] == ["XS 4", "S 6", "M 6", "L 4", "XL 4"] and s["total"] == 24
    s = contents_summary([{"style": "A", "color": "X", "size": "M", "qty": 1}, {"style": "B", "color": "X", "size": "M", "qty": 2}])
    assert s["mixed"] and s["line_count"] == 2 and s["total"] == 3


@pytest.mark.parametrize("lines", [
    [("VDSW-2092 SND", "HEATHER CHARCOAL/BLACK", sz, 12) for sz in ("XXS", "XS", "S", "M", "L", "XL", "XXL", "3XL", "4XL", "5XL")],
    [(f"VDBP-0{n}", "CAMO", "OS", 3) for n in range(10, 30)],
    [("VD" + "X" * 60, "Y" * 60, "M", 1)],
])
def test_label_text_always_fits_a_4x2_label(lines):
    view = {"code": "LPN10000001", "summary": contents_summary(
        [{"style": s, "color": c, "size": z, "qty": q} for s, c, z, q in lines])}
    W = WIDTH_IN * inch
    inner = W - 2 * MARGIN
    t = label_texts(view, W)
    assert t["head_size"] >= SMALLEST and t["sizes_size"] >= SMALLEST
    assert stringWidth(t["head"], "Helvetica-Bold", t["head_size"]) <= inner
    total_w = stringWidth(t["total"], "Helvetica-Bold", t["total_size"]) + 0.12 * inch
    assert stringWidth(t["sizes"], "Helvetica", t["sizes_size"]) + total_w <= inner
    assert t["total"] == f"TOTAL {view['summary']['total']} PCS"


def test_box_barcode_has_thick_bars():
    inner = WIDTH_IN * inch - 2 * MARGIN
    dots = round(barcode_bar_width("LPN10000001", inner) / PRINTER_DOT)
    assert dots >= 4      # at least 4 printer dots (0.5 mm) per bar: readable from shelf distance


@needs_node
def test_box_barcode_decodes_with_the_app_scanner(tmp_path):
    """Draw the label's exact Code 128 bar pattern at the label's bar width (whole 203 dpi dots) and read it back with
    the vendored zxing-wasm; scanner.js accepts it as a box and not as a location."""
    from PIL import Image, ImageDraw
    code = "LPN10000001"
    dots = round(barcode_bar_width(code, WIDTH_IN * inch - 2 * MARGIN) / PRINTER_DOT)
    bc = Code128(code, barWidth=1, quiet=False)
    bc.validate()
    bc.encode()
    bc.decompose()
    quiet = 10 * dots
    widths = [ord(ch.upper()) - ord("A") + 1 for ch in bc.decomposed]
    img = Image.new("L", (sum(widths) * dots + 2 * quiet, 120), 255)
    draw, x = ImageDraw.Draw(img), quiet
    for i, w in enumerate(widths):
        if i % 2 == 0:  # bars and spaces alternate, starting with a bar
            draw.rectangle([x, 10, x + w * dots - 1, 109], fill=0)
        x += w * dots
    f = tmp_path / "box.png"
    img.save(f)
    r = subprocess.run(["node", "tests/js/decode_png.js", str(f)], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout.strip()) == {"text": code, "format": "Code 128"}
    check = ("const s=require('./app/static/scanner.js');"
             "console.log(JSON.stringify([s.acceptBox(process.argv[1]).value, s.acceptLocation(process.argv[1]).value||null,"
             " s.acceptLocationOrBox(process.argv[1]).value]))")
    r = subprocess.run(["node", "-e", check, code], cwd=ROOT, capture_output=True, text=True)
    assert json.loads(r.stdout) == [code, None, code]


@needs_node
def test_boxes_page_helpers_js():
    r = subprocess.run(["node", "--test", "tests/js/boxes.test.js"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
