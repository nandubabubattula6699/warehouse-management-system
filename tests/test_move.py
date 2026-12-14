"""Move screen (/move, PR E): scan boxes -> a new Part 2 spot. Same rules as a box moved by Map: MOVE_OUT from the old
row, MOVE_IN to the row at the new spot, box lines re-linked, MOVED event; all or nothing; a row left at 0 pcs is
hidden with a DEACTIVATE movement. Refused: special / switched-off spots, MISSING / EMPTY / unknown boxes, boxes
already there, non-Part-2 rows, an old row with fewer pieces than the box says, a stale preview."""
import pathlib
import shutil
import subprocess

import pytest
from sqlalchemy import text

from app.models import BoxEvent, InventoryItem, StockMovement
from tests.conftest import ROOT
from tests import test_box_stock as bs

spots = bs.spots
p2, labelled, box, lines_of, events, moves, qty = bs.p2, bs.labelled, bs.box, bs.lines_of, bs.events, bs.moves, bs.qty
HERE, OTHER = bs.HERE, bs.OTHER
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


def mv_preview(client, body):
    return client.post("/api/move/preview", json=body)


def mv(client, body, plan=None):
    plan = plan or mv_preview(client, body).json()
    return client.post("/api/move/apply", json={**body, "plan_hash": plan["plan_hash"]})


def state(db):
    db.expire_all()
    rows = [(i.id, i.quantity, i.is_active, i.location_id) for i in db.query(InventoryItem).order_by(InventoryItem.id)]
    return rows, db.query(StockMovement).count(), db.query(BoxEvent).count()


def test_admin_or_manager_only(staff, anon, manager, admin, db, spots):
    body = {"code": OTHER, "boxes": ["LPN10000001"]}
    assert staff.post("/api/move/preview", json=body).status_code == 403
    assert anon.post("/api/move/preview", json=body).status_code == 401
    assert staff.post("/api/move/apply", json={**body, "plan_hash": "x"}).status_code == 403
    assert staff.get("/move", follow_redirects=False).headers["location"] == "/"
    assert anon.get("/move", follow_redirects=False).headers["location"] == "/login?next=/move"
    page = manager.get("/move")
    assert page.status_code == 200 and "/static/move.js" in page.text and "/static/scanner.js" in page.text
    assert admin.get("/move").status_code == 200
    html = (pathlib.Path(ROOT) / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="headerMoveBtn" href="/move" class="supervisor-control hidden' in html


def test_move_one_box_lines_from_to_and_records(manager, db, spots):
    a = p2(db, "VDA", 20, pcs=8, size="M")
    [code] = labelled(manager, a, 8)
    body = {"code": OTHER, "boxes": [code.lower()], "note": "aisle swap"}
    plan = mv_preview(manager, body).json()
    assert plan["can_apply"] and plan["pieces_moved"] == 8
    [m] = plan["boxes"][0]["moves"]
    assert (m["style"], m["size"], m["qty"], m["from"], m["from_before"], m["from_after"], m["hides_row"]) == (
        "VDA", "M", 8, HERE, 20, 12, False)
    assert (m["to"], m["to_before"], m["to_after"], m["new_row"]) == (OTHER, 0, 8, True)
    r = mv(manager, body, plan)
    assert r.status_code == 200, r.text
    new = db.query(InventoryItem).filter(InventoryItem.location_id == spots[OTHER]).one()
    assert qty(db, a) == (12, True) and (new.quantity, new.pcs_per_box, new.size) == (8, 8, "M")
    assert moves(db, a)[-1] == ("MOVE_OUT", -8, 12, "Mgrtest Person")
    assert moves(db, new.id) == [("MOVE_IN", 8, 8, "Mgrtest Person")]
    reasons = [m.reason for m in db.query(StockMovement).filter(StockMovement.movement_type.in_(("MOVE_IN", "MOVE_OUT")))]
    assert all(x.startswith(f"Move {OTHER}") and "aisle swap" in x for x in reasons)
    assert box(db, code).location_id == spots[OTHER] and events(db, code) == ["LABELLED", "MOVED"]
    assert [x.item_id for x in lines_of(db, code)] == [new.id]
    ev = db.query(BoxEvent).filter(BoxEvent.event == "MOVED").one()
    assert (ev.from_location_id, ev.to_location_id) == (spots[HERE], spots[OTHER]) and "aisle swap" in ev.note


def test_move_last_box_hides_the_empty_row(manager, db, spots):
    a = p2(db, "VDA", 16, pcs=8)
    b = p2(db, "VDA", 2, pcs=8, row="3", sec="FRONT", lvl="1")         # same item already at the new spot
    c1, c2 = labelled(manager, a, 8, 8)
    plan = mv_preview(manager, {"code": OTHER, "boxes": [c1, c2]}).json()
    m1, m2 = plan["boxes"][0]["moves"][0], plan["boxes"][1]["moves"][0]
    assert (m1["from_after"], m2["from_after"], m2["hides_row"], m2["to_before"], m2["to_after"]) == (8, 0, True, 10, 18)
    r = mv(manager, {"code": OTHER, "boxes": [c1, c2]}, plan)
    assert r.status_code == 200, r.text
    assert qty(db, a) == (0, False) and qty(db, b) == (18, True)
    assert [x[0] for x in moves(db, a)][-3:] == ["MOVE_OUT", "MOVE_OUT", "DEACTIVATE"]


def test_move_is_all_or_nothing(manager, db, spots):
    a = p2(db, "VDA", 16)
    c1, c2 = labelled(manager, a, 8, 8)
    db.execute(text("UPDATE boxes SET state = 'MISSING' WHERE code = :c"), {"c": c2})
    db.commit()
    before = state(db)
    plan = mv_preview(manager, {"code": OTHER, "boxes": [c1, c2]}).json()
    assert not plan["can_apply"] and plan["boxes"][0]["errors"] == [] and "MISSING" in plan["boxes"][1]["errors"][0]
    assert mv(manager, {"code": OTHER, "boxes": [c1, c2]}, plan).status_code == 409
    assert state(db) == before


@pytest.mark.parametrize("setup,error", [
    ("UPDATE boxes SET state = 'EMPTY', location_id = NULL WHERE code = :c", "EMPTY"),
    ("UPDATE inventory_items SET quantity = 3 WHERE id = (SELECT item_id FROM box_lines LIMIT 1)", "has only 3 pcs"),
    ("UPDATE inventory_items SET warehouse_part = 'PART_1' WHERE id = (SELECT item_id FROM box_lines LIMIT 1)",
     "not Part 2"),
])
def test_move_refusals(manager, db, spots, setup, error):
    a = p2(db, "VDA", 16)
    [code] = labelled(manager, a, 8)
    db.execute(text(setup), {"c": code} if ":c" in setup else {})
    db.commit()
    before = state(db)
    plan = mv_preview(manager, {"code": OTHER, "boxes": [code]}).json()
    assert not plan["can_apply"] and error in plan["boxes"][0]["errors"][0]
    assert mv(manager, {"code": OTHER, "boxes": [code]}, plan).status_code == 409 and state(db) == before


def test_move_refuses_unknown_twice_and_already_there(manager, db, spots):
    a = p2(db, "VDA", 16)
    [code] = labelled(manager, a, 8)
    plan = mv_preview(manager, {"code": HERE, "boxes": [code, code, "LPN10009999"]}).json()
    errs = [b["errors"][0] for b in plan["boxes"]]
    assert "already at this spot" in errs[0] and "twice" in errs[1] and "Unknown" in errs[2] and not plan["can_apply"]
    assert mv_preview(manager, {"code": OTHER, "boxes": []}).status_code == 400


@pytest.mark.parametrize("spot,status", [("R-RECV", 409), ("R9-S9-L9", 409), ("R1-S1-L1", 404)])
def test_move_only_to_active_storage_spots(manager, db, spots, spot, status):
    a = p2(db, "VDA", 16)
    [code] = labelled(manager, a, 8)
    assert mv_preview(manager, {"code": spot, "boxes": [code]}).status_code == status


def test_move_stale_preview_is_refused(manager, db, spots):
    a = p2(db, "VDA", 16)
    [code] = labelled(manager, a, 8)
    plan = mv_preview(manager, {"code": OTHER, "boxes": [code]}).json()
    assert bs.apply(manager, "map", {"code": HERE, "lines": [{"style": "VDA", "color": "BLACK", "quantity": 1}]}
                    ).status_code == 200
    before = state(db)
    r = mv(manager, {"code": OTHER, "boxes": [code]}, plan)
    assert r.status_code == 409 and "changed since your preview" in r.json()["detail"] and state(db) == before


def test_move_back_and_forth_keeps_pieces(manager, db, spots):
    a = p2(db, "VDA", 8, pcs=8)
    [code] = labelled(manager, a, 8)
    assert mv(manager, {"code": OTHER, "boxes": [code]}).status_code == 200
    assert mv(manager, {"code": HERE, "boxes": [code]}).status_code == 200
    db.expire_all()
    active = db.query(InventoryItem).filter(InventoryItem.is_active.is_(True)).all()
    assert [(i.location_id, i.quantity) for i in active] == [(spots[HERE], 8)]        # one active row, 8 pcs
    assert events(db, code) == ["LABELLED", "MOVED", "MOVED"]


@needs_node
@pytest.mark.parametrize("name", ["move", "preview_cards"])
def test_page_helpers_js(name):
    r = subprocess.run(["node", "--test", f"tests/js/{name}.test.js"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
