"""Blank box labels (floor app F1, migration 0011): create 1-1000 BLANK boxes (no spot, nothing in them, not in stock),
print them on 4x2 or Avery 6240 (Code 128 + the number only), list the ones never printed, void spoiled ones with a
reason. ADMIN or MANAGER only. Map / Count / Move refuse BLANK, WAITING and VOID boxes (never guessed into a stock
change). Nothing deleted, no stock row or movement changes."""
import re

import pytest
from sqlalchemy import text

from app.box_labels import BOTTOM, MARGIN, build_box_labels_pdf, layout_blank, layout_blank_6240
from app.boxes import blank_view
from app.location_labels import PRINTER_DOT
from app.models import Box, BoxEvent, InventoryItem, StockMovement
from tests import label_pdf_reader as reader
from tests import test_box_stock as bs
from tests.test_labels_6240 import _decode_cells

spots = bs.spots
p2, labelled, preview, count_body, HERE, OTHER = bs.p2, bs.labelled, bs.preview, bs.count_body, bs.HERE, bs.OTHER


def make(client, count, note=None):
    r = client.post("/api/boxes/blank", json={"count": count, "note": note})
    assert r.status_code == 200, r.text
    return r.json()


def everything(db):
    """Stock rows and movements: blank labels must never change them."""
    db.expire_all()
    rows = [(i.id, i.quantity, i.is_active, i.location_id) for i in db.query(InventoryItem).order_by(InventoryItem.id)]
    return rows, db.query(StockMovement).count()


def events_of(db, code):
    db.expire_all()
    b = db.query(Box).filter(Box.code == code).one()
    return [(e.event, e.note) for e in db.query(BoxEvent).filter(BoxEvent.box_id == b.id).order_by(BoxEvent.id)]


# ------------------------------------------------------------------------------------------------ access
def test_admin_or_manager_only(staff, anon, manager, admin, db):
    for client, status in ((staff, 403), (anon, 401)):
        assert client.post("/api/boxes/blank", json={"count": 1}).status_code == status
        assert client.get("/api/boxes/blank/unprinted").status_code == status
        assert client.post("/api/boxes/void", json={"codes": ["LPN10000001"], "reason": "x"}).status_code == status
    db.expire_all()
    assert db.query(Box).count() == 0
    assert make(manager, 1)["codes"] == ["LPN10000001"] and make(admin, 1)["codes"] == ["LPN10000002"]
    page = manager.get("/boxes").text
    assert 'id="blankSection"' in page and "/static/boxes.js?v=3" in page


# ------------------------------------------------------------------------------------------------ create
@pytest.mark.parametrize("count", [0, 1001, -1, "abc", "", None, 2.5])
def test_count_must_be_1_to_1000(manager, db, count):
    r = manager.post("/api/boxes/blank", json={"count": count})
    assert r.status_code == 400 and "1 to 1000" in r.json()["detail"]
    db.expire_all()
    assert db.query(Box).count() == 0


def test_create_blank_boxes_records_who_and_changes_no_stock(manager, db, spots):
    p2(db, "VDA", 20)
    before = everything(db)
    out = make(manager, 3, note="March container")
    assert out["codes"] == ["LPN10000001", "LPN10000002", "LPN10000003"] and out["count"] == 3
    assert (out["first"], out["last"], out["consecutive"]) == ("LPN10000001", "LPN10000003", True)
    db.expire_all()
    for b in db.query(Box).order_by(Box.number):
        assert (b.state, b.source, b.location_id, b.updated_at) == ("BLANK", "PREPRINT", None, None)
        assert b.created_by is not None
    assert events_of(db, "LPN10000002") == [("BLANK_CREATED", "Blank label: March container")]
    assert everything(db) == before
    look = manager.get("/api/boxes/lookup", params={"q": "lpn10000001"}).json()
    assert (look["state"], look["location"], look["lines"], look["summary"]["total"]) == ("BLANK", None, [], 0)


def test_create_1000_at_once(manager, db):
    out = make(manager, 1000)
    assert out["count"] == 1000 and len(set(out["codes"])) == 1000
    assert (out["first"], out["last"]) == ("LPN10000001", "LPN10001000")
    db.expire_all()
    assert db.query(BoxEvent).filter(BoxEvent.event == "BLANK_CREATED").count() == 1000


def test_numbers_never_reused_gaps_are_listed_exactly(manager, db, spots):
    a = p2(db, "VDA", 20)
    assert make(manager, 2)["codes"] == ["LPN10000001", "LPN10000002"]
    assert labelled(manager, a, 8) == ["LPN10000003"]              # a box labelled at a spot takes the next number
    out = make(manager, 2)
    assert out["codes"] == ["LPN10000004", "LPN10000005"]
    db.execute(text("SELECT nextval('box_number_seq')"))            # a number taken by another screen meanwhile
    db.commit()
    out = make(manager, 2)
    assert out["codes"] == ["LPN10000007", "LPN10000008"] and out["consecutive"] is True


# ------------------------------------------------------------------------------------------------ print
def test_print_blank_labels_first_print_then_reprint_with_reason(manager, db):
    codes = make(manager, 3)["codes"]
    assert manager.get("/api/boxes/blank/unprinted").json() == {"count": 3, "codes": codes}
    r = manager.post("/api/boxes/labels.pdf", json={"codes": codes, "size": "4x2"})
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert len(reader.page_streams(r.content)) == 3                                 # one 4x2 label per page
    assert "3_blank_LPN10000001-LPN10000003" in r.headers["content-disposition"]
    assert manager.get("/api/boxes/blank/unprinted").json() == {"count": 0, "codes": []}
    r = manager.post("/api/boxes/labels.pdf", json={"codes": codes[:1]})
    assert r.status_code == 409 and "needs a reason" in r.json()["detail"]
    assert manager.post("/api/boxes/labels.pdf", json={"codes": codes[:1], "reason": "jammed"}).status_code == 200
    assert events_of(db, codes[0]) == [("BLANK_CREATED", "Blank label"), ("LABEL_PRINTED", None),
                                       ("REPRINTED", "jammed")]
    db.expire_all()
    assert {b.state for b in db.query(Box)} == {"BLANK"}                            # printing changes no state


def test_print_1000_blank_labels_on_avery_6240(manager, db):
    codes = make(manager, 1000)["codes"]
    r = manager.post("/api/boxes/labels.pdf", json={"codes": codes, "size": "6240", "start": 28})
    assert r.status_code == 200
    assert len(reader.page_streams(r.content)) == 1 + -(-(1000 - 3) // 30)          # 3 on sheet 1, then full sheets
    db.expire_all()
    assert db.query(BoxEvent).filter(BoxEvent.event == "LABEL_PRINTED").count() == 1000
    assert manager.post("/api/boxes/labels.pdf", json={"codes": codes + ["LPN10009999"]}).status_code == 422


def test_unprinted_list_shows_only_blank_boxes_never_printed(manager, db, spots):
    a = p2(db, "VDA", 20)
    labelled(manager, a, 8)                                                         # a shelf box: not a blank
    codes = make(manager, 4)["codes"]
    manager.post("/api/boxes/labels.pdf", json={"codes": codes[:2]})
    manager.post("/api/boxes/void", json={"codes": [codes[3]], "reason": "lost"})
    assert manager.get("/api/boxes/blank/unprinted").json() == {"count": 1, "codes": [codes[2]]}


# ------------------------------------------------------------------------------------------------ void
def test_void_needs_a_reason_only_blank_boxes_all_or_nothing(manager, db, spots):
    a = p2(db, "VDA", 20)
    [shelf] = labelled(manager, a, 8)
    codes = make(manager, 3)["codes"]
    before = everything(db)
    for body, status, words in (
            ({"codes": codes[:1]}, 400, "needs a reason"), ({"codes": codes[:1], "reason": "  "}, 400, "needs a reason"),
            ({"codes": [], "reason": "x"}, 400, "No box numbers"),
            ({"codes": ["R3-S5-L2"], "reason": "x"}, 400, "Not box numbers"),
            ({"codes": codes[:1] + ["LPN10009999"], "reason": "x"}, 404, "Unknown"),
            ({"codes": codes[:1] + [shelf], "reason": "x"}, 409, "Only blank labels")):
        r = manager.post("/api/boxes/void", json=body)
        assert r.status_code == status and words in r.json()["detail"], (body, r.text)
    db.expire_all()
    assert {b.state for b in db.query(Box).filter(Box.code.in_(codes))} == {"BLANK"}   # nothing changed
    assert db.query(BoxEvent).filter(BoxEvent.event == "VOIDED").count() == 0

    r = manager.post("/api/boxes/void", json={"codes": [codes[0], codes[1].lower()], "reason": "printed crooked"})
    assert r.status_code == 200 and r.json()["count"] == 2
    db.expire_all()
    b = db.query(Box).filter(Box.code == codes[0]).one()
    assert (b.state, b.location_id) == ("VOID", None) and b.updated_by is not None
    assert events_of(db, codes[0])[-1] == ("VOIDED", "printed crooked")
    assert everything(db) == before

    # VOID is final: never voided or printed again.
    assert manager.post("/api/boxes/void", json={"codes": codes[:1], "reason": "x"}).status_code == 409
    r = manager.post("/api/boxes/labels.pdf", json={"codes": codes[:1], "reason": "x"})
    assert r.status_code == 409 and "never printed again" in r.json()["detail"]
    look = manager.get("/api/boxes/lookup", params={"q": codes[0]}).json()
    assert look["state"] == "VOID" and look["location"] is None


# ------------------------------------------------------------------------------------------------ the bug fix
def _waiting(db, code):
    """A filled box not mapped yet (F3 will do this through Add box): state first, then its line, one transaction."""
    db.execute(text("UPDATE boxes SET state = 'WAITING', updated_at = now(), updated_by = created_by WHERE code = :c"),
               {"c": code})
    db.execute(text("INSERT INTO box_lines (box_id, line_no, style, color, size, qty, created_by) "
                    "SELECT id, 1, 'VDA', 'BLACK', 'OS', 8, created_by FROM boxes WHERE code = :c"), {"c": code})
    db.commit()


def test_map_count_move_refuse_blank_waiting_and_void_boxes(manager, db, spots):
    """Before F1 any box not EMPTY / IN_STOCK was treated as MISSING: a blank label scanned in Map would have been
    'found' and added pieces. Now each is refused with its own reason and nothing changes."""
    a = p2(db, "VDA", 20)
    [shelf] = labelled(manager, a, 8)
    blank, waiting, void = make(manager, 3)["codes"]
    _waiting(db, waiting)
    manager.post("/api/boxes/void", json={"codes": [void], "reason": "lost"})
    before = everything(db)
    n_events = db.query(BoxEvent).count()
    words = {blank: "blank label", waiting: "waiting to be mapped", void: "voided"}

    plan = preview(manager, "map", {"code": OTHER, "boxes": [blank, waiting, void]})
    assert not plan["can_apply"]
    for b in plan["boxes"]:
        assert words[b["code"]] in " ".join(b["errors"]), b

    plan = preview(manager, "count", count_body(HERE, [(a, 12)], boxes=[shelf, blank, waiting, void]))
    assert not plan["can_apply"]
    errors = {b["code"]: " ".join(b["errors"]) for b in plan["boxes"]}
    assert errors[shelf] == "" and all(words[c] in errors[c] for c in (blank, waiting, void)), errors

    plan = manager.post("/api/move/preview", json={"code": OTHER, "boxes": [blank, waiting, void]}).json()
    assert not plan["can_apply"]
    for b in plan["boxes"]:
        assert words[b["code"]] in " ".join(b["errors"]), b
    r = manager.post("/api/move/apply", json={"code": OTHER, "boxes": [blank], "plan_hash": plan["plan_hash"]})
    assert r.status_code == 409

    assert everything(db) == before and db.query(BoxEvent).count() == n_events
    db.expire_all()
    assert {b.code: b.state for b in db.query(Box)} == {shelf: "IN_STOCK", blank: "BLANK", waiting: "WAITING",
                                                         void: "VOID"}


def test_blank_boxes_never_show_at_a_spot_or_block_switching_it_off(manager, admin, db, spots):
    make(manager, 2)
    view = manager.get("/api/boxes/spot", params={"code": HERE}).json()
    assert view["boxes"] == []
    look = manager.get("/api/locations/lookup", params={"q": HERE})
    assert look.status_code == 200 and look.json()["boxes"] == []
    body = {"codes": OTHER, "on": False}                             # an empty spot still switches off
    plan = manager.post("/api/locations/spots/switch/preview", json=body).json()
    r = manager.post("/api/locations/spots/switch/apply", json={**body, "reason": "test", "plan_hash": plan["plan_hash"]})
    assert r.status_code == 200, r.text


# ------------------------------------------------------------------------------------------------ label layout
@pytest.mark.parametrize("reprint", [False, True])
def test_blank_4x2_layout_number_and_thick_barcode_inside_the_label(reprint):
    from reportlab.pdfbase.pdfmetrics import stringWidth
    lay = layout_blank("LPN10000001", reprint)
    W, H = lay["W"], lay["H"]
    assert round(lay["bar_width"] / PRINTER_DOT) >= 4                             # 4+ printer dots per bar
    assert lay["bar_bottom"] >= BOTTOM and lay["bar_top"] - lay["bar_bottom"] >= 1.0 * 72
    assert lay["bar_x"] >= MARGIN and lay["bar_x"] + lay["bar_w"] <= W - MARGIN
    assert lay["bar_x"] >= 10 * lay["bar_width"]                                   # quiet zones
    texts = [t for t, *_ in lay["items"]]
    assert texts == (["LPN10000001", "REPRINT"] if reprint else ["LPN10000001"])  # the number only
    for txt, font, size, x, y, align in lay["items"]:
        w = stringWidth(txt, font, size)
        left = x - w / 2 if align == "center" else (x - w if align == "right" else x)
        assert left >= MARGIN - 0.01 and left + w <= W - MARGIN + 0.01 and y + size * 0.75 <= H
        assert y - size * 0.25 >= lay["bar_top"]                                    # text never touches the bars
    assert lay["items"][0][2] >= 28                                                # big number


def test_blank_6240_labels_decode_from_the_pdf():
    views = [blank_view(Box(code=f"LPN{10000001 + n * 7:08d}", state="BLANK", source="PREPRINT")) for n in range(35)]
    flags = [n % 5 == 0 for n in range(35)]
    pdf = build_box_labels_pdf(views, flags, size="6240", start=6)
    found = _decode_cells(pdf, 300)
    assert [f[2] for f in found] == [v["code"] for v in views]
    assert (found[0][0], found[0][1]) == (0, 6) and (found[-1][0], found[-1][1]) == (1, 10)
    lay = layout_blank_6240("LPN10000001")
    assert lay["bar_top"] - lay["bar_bottom"] >= 0.6 * 72 and lay["bar_bottom"] >= 0.05 * 72


def test_blank_4x2_pdf_barcode_decodes():
    view = blank_view(Box(code="LPN10000042", state="BLANK", source="PREPRINT"))
    pdf = build_box_labels_pdf([view], [False], size="4x2")
    [stream] = reader.page_streams(pdf)
    rects = reader.filled_rects(stream)
    lay = layout_blank("LPN10000042")
    img = reader.rasterize(rects, 0, 0, lay["W"], lay["H"], 203)
    for frac in (0.2, 0.5, 0.8):
        y = lay["bar_bottom"] + (lay["bar_top"] - lay["bar_bottom"]) * frac
        row_px = round((lay["H"] - y) * 203 / 72.0)
        assert reader.decode_code128_row([img.getpixel((x, row_px)) for x in range(img.width)]) == "LPN10000042"
    assert not re.search(rb"TOTAL", pdf)


@pytest.mark.skipif(not __import__("shutil").which("node"), reason="node is not installed")
def test_blank_labels_decode_with_the_app_scanner(tmp_path):
    """Both blank layouts, read back from the PDF and through the vendored zxing-wasm (the app's camera reader)."""
    import json
    import subprocess
    from tests.conftest import ROOT
    from app.label_sheets import AVERY_6240 as S
    for size, code in (("4x2", "LPN10000099"), ("6240", "LPN10009999")):
        pdf = build_box_labels_pdf([blank_view(Box(code=code, state="BLANK", source="PREPRINT"))], [False], size=size)
        [stream] = reader.page_streams(pdf)
        if size == "4x2":
            lay = layout_blank(code)
            img = reader.rasterize(reader.filled_rects(stream), 0, 0, lay["W"], lay["H"], 203)
        else:
            x0, y0 = S.origin(1)
            img = reader.rasterize(reader.filled_rects(stream), x0, y0, S.label_w, S.label_h, 300)
        f = tmp_path / f"blank_{size}.png"
        img.save(f)
        r = subprocess.run(["node", "tests/js/decode_png.js", str(f)], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert json.loads(r.stdout.strip()) == {"text": code, "format": "Code 128"}, size
