"""Floor app F4: Take out (whole boxes or some pcs, reason + order #, STOCK_OUT, boxes EMPTY / lines reduced, TAKE_OUT
review flag over 10 pcs for Damaged / Return to vendor / Correction), Recount (blind; the worker's count applies;
unscanned boxes MISSING, scanned missing boxes found; RECOUNT review flag when the line differences add up to more than
10 pcs) and Move, for floor workers. Review flags on the Dashboard, "Reviewed" by ADMIN / MANAGER only, never deleted."""
import threading
import time

import pytest
from sqlalchemy import text

from app.database import SessionLocal
from app.floor_stock import _plan_take_out, apply_take_out
from app.models import Box, BoxEvent, BoxLine, InventoryItem, ReviewFlag, StockMovement
from tests import test_box_stock as bs
from tests import test_floor_tasks as ft
from tests.conftest import PASSWORD, make_user

spots = bs.spots
p2, labelled, HERE, OTHER = bs.p2, bs.labelled, bs.HERE, bs.OTHER
blanks, filled, map_apply, box, lines_of, user_id = ft.blanks, ft.filled, ft.map_apply, ft.box, ft.lines_of, ft.user_id
STAFF_NAME = ft.STAFF_NAME


def take(client, codes, reason="PICKED", order="SO-1", some=None):
    items = [{"code": c, "lines": (some or {}).get(c)} for c in codes]
    return {"items": items, "reason": reason, "order": order}


def take_preview(client, body):
    r = client.post("/api/floor/take-out/preview", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def take_apply(client, body, plan=None):
    plan = plan or take_preview(client, body)
    return client.post("/api/floor/take-out/apply", json={**body, "plan_hash": plan["plan_hash"]})


def rc_body(code, counts, boxes=(), found=()):
    return {"code": code, "counts": [{"item_id": i, "counted": n} for i, n in counts], "boxes": list(boxes),
            "found": list(found)}


def rc_apply(client, body):
    p = client.post("/api/floor/recount/preview", json=body)
    assert p.status_code == 200, p.text
    return client.post("/api/floor/recount/apply", json={**body, "plan_hash": p.json()["plan_hash"]})


def moves(db, item_id=None):
    db.expire_all()
    q = db.query(StockMovement)
    if item_id:
        q = q.filter(StockMovement.item_id == item_id)
    return [(m.item_id, m.movement_type, m.change_amount, m.staff_name) for m in q.order_by(StockMovement.id)]


def qty(db, item_id):
    db.expire_all()
    i = db.get(InventoryItem, item_id)
    return i.quantity, i.is_active


def everything(db):
    db.expire_all()
    return (sorted((i.id, i.quantity, i.is_active) for i in db.query(InventoryItem)),
            db.query(StockMovement).count(), db.query(BoxEvent).count(), db.query(BoxLine).count(),
            sorted((b.code, b.state, b.location_id) for b in db.query(Box)), db.query(ReviewFlag).count())


def events(db, code):
    b = box(db, code)
    return [(e.event, e.note) for e in db.query(BoxEvent).filter(BoxEvent.box_id == b.id).order_by(BoxEvent.id)]


# ================================================================================================ access
def test_floor_workers_only_and_reviewed_is_for_supervisors(staff, anon, manager, db, spots):
    paths = [("post", "/api/floor/take-out/preview", take(None, ["LPN10000001"])),
             ("post", "/api/floor/take-out/apply", {**take(None, ["LPN10000001"]), "plan_hash": "x"}),
             ("get", "/api/floor/recount/spot?code=" + HERE, None),
             ("post", "/api/floor/recount/preview", rc_body(HERE, [])),
             ("post", "/api/floor/recount/apply", {**rc_body(HERE, []), "plan_hash": "x"}),
             ("post", "/api/floor/move/preview", {"code": OTHER, "boxes": ["LPN10000001"]}),
             ("post", "/api/floor/move/apply", {"code": OTHER, "boxes": ["LPN10000001"], "plan_hash": "x"})]
    from fastapi.testclient import TestClient

    from app.main import app
    make_user(db, "visitor", role="VIEWER")
    viewer = TestClient(app)
    assert viewer.post("/api/auth/login", json={"username": "visitor", "password": PASSWORD}).status_code == 200
    for method, path, body in paths:
        call = (lambda c: getattr(c, method)(path, json=body)) if body is not None else (lambda c: c.get(path))
        assert call(anon).status_code == 401, path
        assert call(viewer).status_code == 403, path
    assert staff.get("/api/floor/recount/spot", params={"code": HERE}).status_code == 200
    assert anon.get("/api/review-flags").status_code == 401
    assert staff.get("/api/review-flags").json() == {"count": 0, "flags": []}
    assert staff.post("/api/review-flags/1/reviewed", json={}).status_code == 403
    assert manager.post("/api/review-flags/1/reviewed", json={}).status_code == 404


# ================================================================================================ take out
def test_take_out_whole_boxes_for_an_order(staff, manager, db, spots):
    a = p2(db, "VDA", 20)
    b1, b2 = labelled(manager, a, 8, 8)
    units = ft.total_units(staff)
    body = take(staff, [b1, b2], "PICKED", "  SO-123 ")
    plan = take_preview(staff, body)
    assert (plan["can_apply"], plan["box_count"], plan["pieces"], plan["needs_review"]) == (True, 2, 16, False)
    assert [(b["code"], b["whole"], b["pieces"], b["spot"]) for b in plan["boxes"]] == [(b1, True, 8, HERE),
                                                                                         (b2, True, 8, HERE)]
    r = take_apply(staff, body, plan)
    assert r.status_code == 200, r.text
    assert (r.json()["boxes"], r.json()["pieces"], r.json()["order"], r.json()["emptied"]) == (2, 16, "SO-123", [b1, b2])
    assert qty(db, a) == (4, True)
    assert moves(db, a) == [(a, "STOCK_OUT", -8, STAFF_NAME), (a, "STOCK_OUT", -8, STAFF_NAME)]
    reasons = [m.reason for m in db.query(StockMovement)]
    assert all(x.startswith(f"Take out {HERE}: Picked for order, order SO-123, box LPN") for x in reasons)
    for code in (b1, b2):
        b = box(db, code)
        assert (b.state, b.location_id, b.updated_by) == ("EMPTY", spots[HERE], user_id(db, "stafftest"))
        assert lines_of(db, code) == [] and len(lines_of(db, code, current=False)) == 1     # kept, marked replaced
        assert events(db, code)[-1][0] == "EMPTIED" and "Picked for order, order SO-123" in events(db, code)[-1][1]
    assert ft.total_units(staff) == units - 16
    assert db.query(ReviewFlag).count() == 0


def test_take_out_last_pieces_hides_the_row_with_a_movement(staff, manager, db, spots):
    a = p2(db, "VDA", 8)
    [b] = labelled(manager, a, 8)
    assert take_apply(staff, take(staff, [b], "CORRECTION", "")).status_code == 200
    assert qty(db, a) == (0, False)
    assert [m[1] for m in moves(db, a)] == ["STOCK_OUT", "DEACTIVATE"]


def test_take_out_by_spot_lists_every_box_in_stock_there(staff, manager, db, spots):
    a = p2(db, "VDA", 30)
    codes = labelled(manager, a, 8, 8, 8)
    spot = staff.get("/api/floor/spot", params={"code": HERE}).json()
    assert [(b["code"], b["pieces"]) for b in spot["box_list"]] == [(c, 8) for c in codes]


def test_take_out_some_pcs_reduces_the_box_lines(staff, manager, db, spots):
    [w] = blanks(manager, 1)
    filled(staff, w, ("VDA", "BLACK", "M", 6), ("VDA", "BLACK", "L", 4))
    assert map_apply(staff, HERE, [w]).status_code == 200
    rows = {i.size: i.id for i in db.query(InventoryItem).filter(InventoryItem.style == "VDA")}
    body = take(staff, [w], "DAMAGED", "", some={w: [{"line_no": 3, "qty": 2}]})   # lines 3, 4 after mapping
    plan = take_preview(staff, body)
    assert plan["can_apply"] and plan["boxes"][0]["whole"] is False and plan["pieces"] == 2, plan
    assert take_apply(staff, body, plan).status_code == 200
    b = box(db, w)
    assert (b.state, b.location_id) == ("IN_STOCK", spots[HERE])
    assert lines_of(db, w) == [("VDA", "BLACK", "M", 4, rows["M"]), ("VDA", "BLACK", "L", 4, rows["L"])]
    assert qty(db, rows["M"]) == (4, True) and qty(db, rows["L"]) == (4, True)
    assert events(db, w)[-1][0] == "CONTENTS_CHANGED" and "Damaged" in events(db, w)[-1][1]
    # more than the box has: refused; all of it: the whole box (EMPTY)
    too_many = take_preview(staff, take(staff, [w], "DAMAGED", "", some={w: [{"line_no": 5, "qty": 5}]}))
    assert not too_many["can_apply"] and "only 4 pcs are in this box" in " ".join(too_many["boxes"][0]["errors"])
    all_of_it = take(staff, [w], "DAMAGED", "", some={w: [{"line_no": 5, "qty": 4}, {"line_no": 6, "qty": 4}]})
    plan = take_preview(staff, all_of_it)
    assert plan["boxes"][0]["whole"] is True
    assert take_apply(staff, all_of_it, plan).status_code == 200 and box(db, w).state == "EMPTY"


@pytest.mark.parametrize("reason,order,words", [
    (None, "", "Choose a reason"), ("LOST", "", "Choose a reason"),
    ("PICKED", "", "needs the order #"), ("PICKED", "   ", "needs the order #"), ("PICKED", "x" * 51, "too long"),
])
def test_take_out_needs_a_reason_and_the_order_for_picked(staff, manager, db, spots, reason, order, words):
    a = p2(db, "VDA", 8)
    [b] = labelled(manager, a, 8)
    r = staff.post("/api/floor/take-out/preview", json=take(staff, [b], reason, order))
    assert r.status_code == 400 and words in r.json()["detail"]


def test_take_out_refuses_boxes_not_in_stock_and_changes_nothing(staff, manager, db, spots):
    a = p2(db, "VDA", 30)
    good, missing = labelled(manager, a, 8, 8)
    db.execute(text("UPDATE boxes SET state = 'MISSING' WHERE code = :c"), {"c": missing})
    db.commit()
    blank, waiting, void = blanks(manager, 3)
    filled(staff, waiting, ("VDA", "RED", "S", 2))
    manager.post("/api/boxes/void", json={"codes": [void], "reason": "lost"})
    [emptied] = labelled(manager, a, 4)
    assert take_apply(staff, take(staff, [emptied], "CORRECTION", "")).status_code == 200
    before = everything(db)
    codes = [good, missing, blank, waiting, void, emptied, "LPN99999999", good, "R3-S5-L2"]
    plan = take_preview(staff, take(staff, codes, "CORRECTION", ""))
    assert not plan["can_apply"]
    why = [" ".join(b["errors"]) for b in plan["boxes"]]
    assert why[0] == "" and "MISSING" in why[1] and "blank label" in why[2] and "waiting to be mapped" in why[3]
    assert "voided" in why[4] and "already EMPTY" in why[5] and "Unknown box" in why[6]
    assert "Scanned twice" in why[7] and "not a box number" in why[8]
    r = staff.post("/api/floor/take-out/apply", json={**take(staff, codes, "CORRECTION", ""),
                                                     "plan_hash": plan["plan_hash"]})
    assert r.status_code == 409 and "Nothing was changed" in r.json()["detail"]
    assert everything(db) == before


def test_take_out_never_below_zero(staff, manager, db, spots):
    a = p2(db, "VDA", 16)
    b1, b2 = labelled(manager, a, 8, 8)
    db.execute(text("UPDATE inventory_items SET quantity = 12 WHERE id = :i"), {"i": a})   # someone counted less
    db.commit()
    before = everything(db)
    plan = take_preview(staff, take(staff, [b1, b2], "CORRECTION", ""))
    assert not plan["can_apply"] and "has only 12 pcs" in " ".join(plan["boxes"][1]["errors"])
    assert take_apply(staff, take(staff, [b1], "CORRECTION", "")).status_code == 200
    assert qty(db, a) == (4, True) and everything(db) != before


@pytest.mark.parametrize("reason,pcs,flagged", [("DAMAGED", 16, True), ("RTV", 11, True), ("CORRECTION", 16, True),
                                                ("PICKED", 16, False), ("DAMAGED", 10, False)])
def test_take_out_review_flag_over_10_pcs_never_blocks(staff, manager, db, spots, reason, pcs, flagged):
    a = p2(db, "VDA", 40)
    codes = labelled(manager, a, *([8, 8] if pcs == 16 else [pcs]))
    r = take_apply(staff, take(staff, codes, reason, "SO-9" if reason == "PICKED" else ""))
    assert r.status_code == 200 and r.json()["review_flags"] == int(flagged)
    flags = staff.get("/api/review-flags").json()
    assert flags["count"] == int(flagged)
    if flagged:
        f = flags["flags"][0]
        assert (f["kind"], f["spot"], f["expected"], f["counted"], f["difference"], f["by"]) == (
            "TAKE_OUT", HERE, 40, 40 - pcs, pcs, STAFF_NAME)
        assert {ln["box"] for ln in f["lines"]} == set(codes)


def test_take_out_stale_preview_and_concurrency_on_the_same_box(staff, manager, db, spots):
    a = p2(db, "VDA", 16)
    b1, b2 = labelled(manager, a, 8, 8)
    body = take(staff, [b1, b2], "CORRECTION", "")
    plan = take_preview(staff, body)
    # worker A takes b2 out first, holding its locks while B (staff) applies the same box
    a_session = SessionLocal()
    result = {}
    try:
        a_plan = _plan_take_out(a_session, [{"code": b2, "lines": None}], "DAMAGED", "")
        apply_take_out(a_session, [{"code": b2, "lines": None}], "DAMAGED", "", a_plan["plan_hash"], "Worker A",
                       user_id(a_session, "mgrtest"))
        t = threading.Thread(target=lambda: result.setdefault("r", take_apply(staff, body, plan)))
        t.start()
        time.sleep(0.8)
        assert t.is_alive(), "B must wait for A's locks"
        a_session.commit()
        t.join(timeout=15)
        assert not t.is_alive()
    finally:
        a_session.close()
    assert result["r"].status_code == 409 and "Nothing was changed" in result["r"].json()["detail"]
    assert box(db, b1).state == "IN_STOCK" and box(db, b2).state == "EMPTY"       # B changed nothing (all or nothing)
    assert qty(db, a) == (8, True)
    assert [m[2] for m in moves(db, a)] == [-8]                                     # taken out once


def test_take_out_refuses_allbirds_stock(staff, manager, db, spots):
    a = p2(db, "VDA", 8)
    [b] = labelled(manager, a, 8)
    db.execute(text("UPDATE inventory_items SET style = 'TB1WJBK' WHERE id = :i"), {"i": a})   # an Allbirds style
    db.commit()
    plan = take_preview(staff, take(staff, [b], "CORRECTION", ""))
    assert not plan["can_apply"] and "Allbirds" in " ".join(plan["boxes"][0]["errors"])


# ================================================================================================ recount
def test_recount_is_blind_until_after_it_is_applied(staff, manager, db, spots):
    a = p2(db, "VDA", 20)
    labelled(manager, a, 8)
    view = staff.get("/api/floor/recount/spot", params={"code": HERE}).json()
    assert [r["id"] for r in view["rows"]] == [a]
    assert "quantity" not in view["rows"][0] and "pieces" not in view and "boxes" not in view
    p = staff.post("/api/floor/recount/preview", json=rc_body(HERE, [(a, 12)])).json()
    flat = repr(p)
    assert "before" not in flat and "counted" not in flat and "diff" not in flat and "pieces" not in flat
    assert p["ok"] and p["changes"] > 0 and p["not_scanned"] == 1


def test_recount_unscanned_box_goes_missing_worker_count_applies(staff, manager, db, spots):
    a = p2(db, "VDA", 20)
    b1, b2 = labelled(manager, a, 8, 8)
    r = rc_apply(staff, rc_body(HERE, [(a, 4)], boxes=[b1]))           # 4 loose + b1 8 = 12; b2 not seen
    assert r.status_code == 200, r.text
    d = r.json()
    assert (d["boxes_missing"], d["difference"], d["review_flag"]) == ([b2], 8, False)
    assert qty(db, a) == (12, True)
    assert moves(db, a) == [(a, "SET_EXACT", -8, STAFF_NAME)]
    assert db.query(StockMovement).one().reason.startswith(f"Recount {HERE}")
    assert box(db, b2).state == "MISSING" and box(db, b1).state == "IN_STOCK"
    assert events(db, b2)[-1][0] == "MISSING" and events(db, b1)[-1][0] == "COUNTED"
    # the missing box turns up at the next recount: found, back in stock here
    r = rc_apply(staff, rc_body(HERE, [(a, 4)], boxes=[b1, b2]))
    assert r.status_code == 200 and r.json()["boxes_found"] == 1
    assert box(db, b2).state == "IN_STOCK" and qty(db, a) == (20, True)


def test_recount_big_difference_applies_and_flags_for_review(staff, manager, admin, db, spots):
    a = p2(db, "VDA", 20)
    labelled(manager, a, 8)
    r = rc_apply(staff, rc_body(HERE, [(a, 0)]))       # nothing seen: 20 -> 0, the box missing
    assert r.status_code == 200 and (r.json()["difference"], r.json()["review_flag"]) == (20, True)
    assert qty(db, a) == (0, False)                      # applied at once (no manager limit on the floor)
    flags = staff.get("/api/review-flags").json()
    assert flags["count"] == 1
    f = flags["flags"][0]
    assert (f["kind"], f["spot"], f["expected"], f["counted"], f["difference"], f["by"]) == (
        "RECOUNT", HERE, 20, 0, 20, STAFF_NAME)
    assert {"style": "VDA", "color": "BLACK", "size": "OS", "expected": 20, "counted": 0, "diff": -20} in f["lines"]
    assert any(ln.get("missing") for ln in f["lines"])
    # Reviewed: managers and admins only, once; the flag stays in the database
    assert staff.post(f"/api/review-flags/{f['id']}/reviewed", json={"note": "x"}).status_code == 403
    r = manager.post(f"/api/review-flags/{f['id']}/reviewed", json={"note": "  checked   the shelf "})
    assert r.status_code == 200 and (r.json()["reviewed_by"], r.json()["review_note"]) == ("Mgrtest Person",
                                                                                          "checked the shelf")
    assert admin.post(f"/api/review-flags/{f['id']}/reviewed", json={}).status_code == 409
    assert staff.get("/api/review-flags").json()["count"] == 0
    db.expire_all()
    assert db.query(ReviewFlag).count() == 1


def test_recount_flag_uses_the_sum_of_line_differences(staff, db, spots):
    a = p2(db, "VDA", 20)
    c = p2(db, "VDB", 10)
    r = rc_apply(staff, rc_body(HERE, [(a, 28), (c, 2)]))   # +8 and -8: net 0, but 16 pcs differ
    assert r.status_code == 200 and (r.json()["difference"], r.json()["review_flag"]) == (16, True)
    r = rc_apply(staff, rc_body(HERE, [(a, 33), (c, 0)]))   # +5 and -2: 7, no flag
    assert r.status_code == 200 and (r.json()["difference"], r.json()["review_flag"]) == (7, False)
    db.expire_all()
    assert db.query(ReviewFlag).count() == 1


def test_recount_that_matches(staff, manager, db, spots):
    a = p2(db, "VDA", 20)
    [b] = labelled(manager, a, 8)
    p = staff.post("/api/floor/recount/preview", json=rc_body(OTHER, [])).json()
    assert p["ok"] and p["changes"] == 0 and not p["confirm_only"]          # empty spot: nothing to record
    before = everything(db)
    r = rc_apply(staff, rc_body(HERE, [(a, 12)], boxes=[b]))                 # 12 loose + 8 = 20: matches
    assert r.status_code == 200 and r.json()["confirmed"] and r.json()["review_flag"] is False
    after = everything(db)
    assert after[0] == before[0] and after[1] == before[1] and after[2] == before[2] + 1    # one COUNTED event
    assert events(db, b)[-1][0] == "COUNTED"


def test_recount_refuses_unusable_spots_and_boxes(staff, manager, db, spots):
    for code in ("R-RECV", "R9-S9-L9", "R99-S1-L1"):
        assert staff.get("/api/floor/recount/spot", params={"code": code}).status_code in (404, 409)
    a = p2(db, "VDA", 20)
    [w] = blanks(manager, 1)
    filled(staff, w, ("VDA", "BLACK", "OS", 2))
    p = staff.post("/api/floor/recount/preview", json=rc_body(HERE, [(a, 20)], boxes=[w])).json()
    assert not p["ok"] and "waiting to be mapped" in " ".join(p["boxes"][0]["errors"])


# ================================================================================================ move
def test_move_boxes_to_a_new_spot(staff, manager, db, spots):
    a = p2(db, "VDA", 16)
    b1, b2 = labelled(manager, a, 8, 8)
    p = staff.post("/api/floor/move/preview", json={"code": OTHER, "boxes": [b1, b2]}).json()
    assert p["can_apply"] and p["pieces_moved"] == 16
    r = staff.post("/api/floor/move/apply", json={"code": OTHER, "boxes": [b1, b2], "plan_hash": p["plan_hash"]})
    assert r.status_code == 200 and r.json()["boxes_moved"] == 2, r.text
    assert qty(db, a) == (0, False)
    new = db.query(InventoryItem).filter(InventoryItem.location_id == spots[OTHER]).one()
    assert new.quantity == 16
    assert [m[1:] for m in moves(db)] == [("MOVE_OUT", -8, STAFF_NAME), ("MOVE_IN", 8, STAFF_NAME),
                                          ("MOVE_OUT", -8, STAFF_NAME), ("DEACTIVATE", 0, STAFF_NAME),
                                          ("MOVE_IN", 8, STAFF_NAME)]
    for code in (b1, b2):
        assert box(db, code).location_id == spots[OTHER] and events(db, code)[-1][0] == "MOVED"


def test_move_refuses_boxes_not_in_stock(staff, manager, db, spots):
    a = p2(db, "VDA", 16)
    [b] = labelled(manager, a, 8)
    [w] = blanks(manager, 1)
    filled(staff, w, ("VDA", "BLACK", "OS", 2))
    before = everything(db)
    p = staff.post("/api/floor/move/preview", json={"code": OTHER, "boxes": [b, w]}).json()
    assert not p["can_apply"] and "waiting to be mapped" in " ".join(p["boxes"][1]["errors"])
    r = staff.post("/api/floor/move/apply", json={"code": OTHER, "boxes": [b, w], "plan_hash": p["plan_hash"]})
    assert r.status_code == 409 and everything(db) == before


# ================================================================================================ dashboard
def test_dashboard_has_the_review_panel(staff):
    html = staff.get("/").text
    assert 'id="reviewFlagsPanel"' in html and 'id="reviewFlagsList"' in html
    assert "/static/review_flags.js?v=1" in html
