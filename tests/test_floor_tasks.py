"""Floor app F3: "+ Add box" (a BLANK box + what is in it -> WAITING, FILLED event, no stock yet) and Map (WAITING boxes
-> a spot: STOCK_IN into the spot's rows, boxes IN_STOCK there, MAPPED events, all or nothing). Floor workers (STAFF)
may use these two; every change is recorded with the user. Dashboard: "Waiting to be mapped: N pcs in M boxes"."""
import threading
import time

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app import box_stock
from app.boxes import fill_blank_box
from app.database import SessionLocal
from app.models import Box, BoxEvent, BoxLine, InventoryItem, StockMovement, WarehouseUser
from tests import test_box_stock as bs
from tests.conftest import make_user

spots = bs.spots
p2, labelled, HERE, OTHER = bs.p2, bs.labelled, bs.HERE, bs.OTHER
STAFF_NAME = "Stafftest Person"


def blanks(manager, n):
    r = manager.post("/api/boxes/blank", json={"count": n})
    assert r.status_code == 200, r.text
    return r.json()["codes"]


def fill(client, code, *lines):
    return client.post("/api/floor/add-box", json={"code": code, "lines": [
        {"style": s, "color": c, "size": z, "qty": q} for s, c, z, q in lines]})


def filled(client, code, *lines):
    r = fill(client, code, *lines)
    assert r.status_code == 200, r.text
    return r.json()


def map_preview(client, spot, codes):
    r = client.post("/api/floor/map/preview", json={"code": spot, "boxes": codes})
    assert r.status_code == 200, r.text
    return r.json()


def map_apply(client, spot, codes, plan=None):
    plan = plan or map_preview(client, spot, codes)
    return client.post("/api/floor/map/apply", json={"code": spot, "boxes": codes, "plan_hash": plan["plan_hash"]})


def box(db, code):
    db.expire_all()
    return db.query(Box).filter(Box.code == code).one()


def lines_of(db, code, current=True):
    b = box(db, code)
    q = db.query(BoxLine).filter(BoxLine.box_id == b.id)
    if current:
        q = q.filter(BoxLine.replaced_at.is_(None))
    return [(ln.style, ln.color, ln.size, ln.qty, ln.item_id) for ln in q.order_by(BoxLine.line_no)]


def events(db, code):
    b = box(db, code)
    return [(e.event, e.created_by) for e in db.query(BoxEvent).filter(BoxEvent.box_id == b.id).order_by(BoxEvent.id)]


def stock(db):
    """Stock rows and movements (a WAITING box changes neither)."""
    db.expire_all()
    rows = [(i.id, i.quantity, i.is_active, i.location_id) for i in db.query(InventoryItem).order_by(InventoryItem.id)]
    return rows, db.query(StockMovement).count()


def user_id(db, username):
    return db.query(WarehouseUser).filter(WarehouseUser.username == username).one().id


def total_units(client):
    return client.get("/api/stats").json()["total_units"]


# ================================================================================================ access
def test_staff_may_add_box_and_map_but_still_not_the_supervisor_screens(staff, manager, anon, db, spots):
    [code] = blanks(manager, 1)
    for path, body in (("/api/floor/add-box", {"code": code, "lines": []}),
                       ("/api/floor/map/preview", {"code": HERE, "boxes": [code]}),
                       ("/api/floor/map/apply", {"code": HERE, "boxes": [code], "plan_hash": "x"})):
        assert anon.post(path, json=body).status_code == 401
    assert anon.get("/api/floor/spot", params={"code": HERE}).status_code == 401
    assert staff.get("/api/floor/spot", params={"code": HERE}).status_code == 200
    filled(staff, code, ("VDA", "BLACK", "M", 6))
    assert map_apply(staff, HERE, [code]).status_code == 200
    # STAFF are allowed these two flows only: the office Map / Count, Move, Label boxes and blank labels stay supervisor
    assert staff.post("/api/stock-scan/map/preview", json={"code": HERE, "lines": []}).status_code == 403
    assert staff.post("/api/move/preview", json={"code": HERE, "boxes": [code]}).status_code == 403
    assert staff.post("/api/boxes/blank", json={"count": 1}).status_code == 403


def test_other_roles_are_not_floor_workers(db, spots, manager):
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.conftest import PASSWORD
    make_user(db, "visitor", role="VIEWER")
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "visitor", "password": PASSWORD}).status_code == 200
    [code] = blanks(manager, 1)
    assert fill(c, code, ("VDA", "BLACK", "M", 6)).status_code == 403
    assert c.get("/api/floor/spot", params={"code": HERE}).status_code == 403
    assert c.post("/api/floor/map/preview", json={"code": HERE, "boxes": [code]}).status_code == 403
    assert box(db, code).state == "BLANK"


# ================================================================================================ add box
def test_add_box_fills_a_blank_box_waiting_no_stock_change(staff, manager, db, spots):
    p2(db, "VDA", 20)
    [code] = blanks(manager, 1)
    before = stock(db)
    out = filled(staff, code.lower(), ("vdaw-045", " pink ", "m", 6), ("VDAW-045", "PINK", "L", "4"),
                 ("EHX  1", "BLUE", "OS", 2))
    assert (out["code"], out["pieces"]) == (code, 12) and out["summary"]["mixed"]
    b = box(db, code)
    assert (b.state, b.location_id, b.updated_by) == ("WAITING", None, user_id(db, "stafftest"))
    assert lines_of(db, code) == [("VDAW-045", "PINK", "M", 6, None), ("VDAW-045", "PINK", "L", 4, None),
                                  ("EHX 1", "BLUE", "OS", 2, None)]
    assert events(db, code)[-1] == ("FILLED", user_id(db, "stafftest"))
    note = db.query(BoxEvent).filter(BoxEvent.event == "FILLED").one().note
    assert note.startswith("Filled (12 pcs): MIXED")
    assert stock(db) == before                                  # decision B: not stock until mapped
    look = staff.get("/api/boxes/lookup", params={"q": code}).json()
    assert (look["state"], look["location"], look["filled_by"]) == ("WAITING", None, STAFF_NAME) and look["filled_at"]
    stats = staff.get("/api/stats").json()
    assert (stats["waiting_boxes"], stats["waiting_pieces"], stats["total_units"]) == (1, 12, 20)


@pytest.mark.parametrize("line,error", [
    (("", "BLACK", "M", 6), "Style is empty"),
    (("VDA", "", "M", 6), "Color is empty"),
    (("VDA", "BLACK", " ", 6), "Size is empty"),
    (("VDA", "BLACK", "M", 0), "pcs must be a whole number"),
    (("VDA", "BLACK", "M", -3), "pcs must be a whole number"),
    (("VDA", "BLACK", "M", "abc"), "pcs must be a whole number"),
    (("VDA", "BLACK", "M", 2.5), "pcs must be a whole number"),
    (("VDA", "BLACK", "M", None), "pcs must be a whole number"),
    (("VDA", "BLACK", "M", 100001), "pcs must be a whole number"),
    (("TB1WJBK", "BLACK", "M", 6), "Allbirds"),
])
def test_add_box_bad_lines_change_nothing(staff, manager, db, spots, line, error):
    [code] = blanks(manager, 1)
    r = fill(staff, code, ("VDA", "RED", "S", 3), line)
    assert r.status_code == 400 and error in r.json()["detail"] and "Line 2" in r.json()["detail"], r.text
    assert box(db, code).state == "BLANK" and lines_of(db, code) == [] and [e for e, _ in events(db, code)] == [
        "BLANK_CREATED"]


def test_add_box_no_lines_and_twice_listed_lines_are_refused(staff, manager, db, spots):
    [code] = blanks(manager, 1)
    assert fill(staff, code).status_code == 400
    r = fill(staff, code, ("VDA", "RED", "S", 3), ("vda", "red", "s", 2))
    assert r.status_code == 400 and "listed twice" in r.json()["detail"]
    assert box(db, code).state == "BLANK"


@pytest.mark.parametrize("raw", ["R3-S5-L2", "hello", "012345678905", "LPN123"])
def test_add_box_not_an_alexander_box_label(staff, db, raw):
    r = fill(staff, raw, ("VDA", "RED", "S", 3))
    assert r.status_code == 400 and "Not an Alexander box label" in r.json()["detail"]


def test_add_box_refuses_boxes_that_are_not_blank_with_their_state(staff, manager, db, spots):
    a = p2(db, "VDA", 20)
    [shelf] = labelled(manager, a, 8)
    done, void = blanks(manager, 2)
    filled(staff, done, ("VDA", "RED", "S", 3))
    assert manager.post("/api/boxes/void", json={"codes": [void], "reason": "torn"}).status_code == 200
    before, n_events = stock(db), db.query(BoxEvent).count()
    for code, words in ((done, "already filled (waiting to be mapped)"), (shelf, f"already in stock at {HERE}"),
                        (void, "a voided label")):
        r = fill(staff, code, ("VDB", "BLUE", "M", 9))
        assert r.status_code == 409 and words in r.json()["detail"] and "Nothing was saved" in r.json()["detail"], r.text
    assert fill(staff, "LPN99999999", ("VDB", "BLUE", "M", 9)).status_code == 404
    assert stock(db) == before and db.query(BoxEvent).count() == n_events
    assert lines_of(db, done) == [("VDA", "RED", "S", 3, None)]


def test_two_workers_can_never_fill_the_same_blank_label(staff, manager, db, spots):
    """Worker A holds the box row lock (saving); worker B's save waits for it, then sees WAITING and is refused."""
    [code] = blanks(manager, 1)
    a_session = SessionLocal()
    try:
        a_box = a_session.query(Box).filter(Box.code == code).with_for_update().one()   # A is saving
        result = {}

        def worker_b():
            result["r"] = fill(staff, code, ("VDB", "BLUE", "M", 9))

        t = threading.Thread(target=worker_b)
        t.start()
        time.sleep(0.8)
        assert t.is_alive(), "B must wait for A's lock"
        fill_blank_box(a_session, a_box.code, [{"style": "VDA", "color": "RED", "size": "S", "qty": 3}],
                       user_id(a_session, "mgrtest"))
        a_session.commit()
        t.join(timeout=15)
        assert not t.is_alive()
    finally:
        a_session.close()
    r = result["r"]
    assert r.status_code == 409 and "already filled" in r.json()["detail"], r.text
    assert lines_of(db, code) == [("VDA", "RED", "S", 3, None)]
    assert [e for e, _ in events(db, code)] == ["BLANK_CREATED", "FILLED"]


# ================================================================================================ map: the spot
def test_map_spot_shows_what_is_there_and_refuses_unusable_spots(staff, manager, db, spots):
    a = p2(db, "VDA", 20)
    labelled(manager, a, 8)
    here = staff.get("/api/floor/spot", params={"code": "r3-s5-l2"}).json()
    assert (here["code"], here["pieces"], here["boxes"], here["empty"]) == (HERE, 20, 1, False)
    other = staff.get("/api/floor/spot", params={"code": OTHER}).json()
    assert (other["pieces"], other["boxes"], other["empty"]) == (0, 0, True)
    for code, status, words in (("R99-S1-L1", 404, "not found"), ("R9-S9-L9", 409, "deactivated"),
                                ("R-RECV", 409, "special spot")):
        r = staff.get("/api/floor/spot", params={"code": code})
        assert r.status_code == status and words in r.json()["detail"], r.text
        r = staff.post("/api/floor/map/preview", json={"code": code, "boxes": ["LPN10000001"]})
        assert r.status_code == status


# ================================================================================================ map: apply
def test_map_waiting_boxes_into_the_spot_rows_with_movements(staff, manager, db, spots):
    a = p2(db, "VDA", 20, color="BLACK", size="M")                    # same style/color/size here -> that row
    w1, w2 = blanks(manager, 2)
    filled(staff, w1, ("VDA", "BLACK", "M", 6))
    filled(staff, w2, ("VDA", "BLACK", "M", 2), ("VDB", "RED", "L", 4))   # VDB is new here -> one new row
    units = total_units(staff)
    n_lines = db.query(BoxLine).count()

    plan = map_preview(staff, HERE, [w1, w2])
    assert plan["can_apply"] and plan["pieces_added"] == 12 and plan["errors"] == 0
    assert [(b["code"], b["action"], b["pieces"]) for b in plan["boxes"]] == [(w1, "MAPPED", 6), (w2, "MAPPED", 6)]
    assert stock(db)[1] == 0                                           # the preview changes nothing
    r = map_apply(staff, HERE, [w1, w2], plan)
    assert r.status_code == 200, r.text
    assert (r.json()["boxes_mapped"], r.json()["pieces_added"], r.json()["code"]) == (2, 12, HERE)

    db.expire_all()
    row_a = db.get(InventoryItem, a)
    new = db.query(InventoryItem).filter(InventoryItem.style == "VDB").all()
    assert row_a.quantity == 28 and len(new) == 1
    vdb = new[0]
    assert (vdb.quantity, vdb.color, vdb.size, vdb.warehouse_part, vdb.location_id, vdb.is_active) == (
        4, "RED", "L", "PART_2", spots[HERE], True)
    mv = db.query(StockMovement).order_by(StockMovement.id).all()
    assert [(m.item_id, m.movement_type, m.change_amount, m.staff_name) for m in mv] == [
        (a, "STOCK_IN", 6, STAFF_NAME), (a, "STOCK_IN", 2, STAFF_NAME), (vdb.id, "NEW_ENTRY", 4, STAFF_NAME)]
    assert all(m.reason.startswith(f"Floor map {HERE}, box LPN") and "mapped" in m.reason for m in mv)
    assert sum(m.change_amount for m in mv) == 12 and total_units(staff) == units + 12
    for code, links in ((w1, [a]), (w2, [a, vdb.id])):
        b = box(db, code)
        assert (b.state, b.location_id, b.updated_by) == ("IN_STOCK", spots[HERE], user_id(db, "stafftest"))
        assert [ln[4] for ln in lines_of(db, code)] == links           # lines linked to the stock rows
        assert events(db, code)[-1] == ("MAPPED", user_id(db, "stafftest"))
    assert db.query(BoxLine).count() == n_lines + 3                    # old lines kept (replaced), never deleted
    assert db.query(BoxLine).filter(BoxLine.replaced_at.isnot(None)).count() == 3
    stats = staff.get("/api/stats").json()
    assert (stats["waiting_boxes"], stats["waiting_pieces"]) == (0, 0)
    look = staff.get("/api/locations/lookup", params={"q": HERE}).json()
    assert {b["code"] for b in look["boxes"]} == {w1, w2}


def test_two_waiting_boxes_of_a_new_item_make_one_row(staff, manager, db, spots):
    w1, w2 = blanks(manager, 2)
    filled(staff, w1, ("VDC", "GREEN", "S", 5))
    filled(staff, w2, ("VDC", "GREEN", "S", 7))
    assert map_apply(staff, OTHER, [w1, w2]).status_code == 200
    db.expire_all()
    rows = db.query(InventoryItem).filter(InventoryItem.style == "VDC").all()
    assert [(r.quantity, r.location_id) for r in rows] == [(12, spots[OTHER])]


def test_map_refuses_every_box_that_is_not_waiting_and_changes_nothing(staff, manager, db, spots):
    a = p2(db, "VDA", 20)
    here_box, other_box = labelled(manager, a, 8, 8)
    moved = manager.post("/api/move/preview", json={"code": OTHER, "boxes": [other_box]}).json()
    assert manager.post("/api/move/apply", json={"code": OTHER, "boxes": [other_box],
                                                 "plan_hash": moved["plan_hash"]}).status_code == 200
    blank, waiting, void = blanks(manager, 3)
    filled(staff, waiting, ("VDA", "BLACK", "OS", 3))
    manager.post("/api/boxes/void", json={"codes": [void], "reason": "lost"})
    before, n_events = stock(db), db.query(BoxEvent).count()
    codes = [here_box, other_box, blank, void, "LPN99999999", waiting, waiting, "R3-S5-L2"]
    plan = map_preview(staff, HERE, codes)
    assert not plan["can_apply"]
    why = {i: " ".join(b["errors"]) for i, b in enumerate(plan["boxes"])}
    assert "already in stock at this spot" in why[0]
    assert f"already in stock at {OTHER}" in why[1] and "Move" in why[1]
    assert "blank label" in why[2] and "voided" in why[3] and "Unknown box" in why[4]
    assert why[5] == "" and "Scanned twice" in why[6] and "not a box number" in why[7]
    r = staff.post("/api/floor/map/apply", json={"code": HERE, "boxes": codes, "plan_hash": plan["plan_hash"]})
    assert r.status_code == 409 and "Nothing was changed" in r.json()["detail"]
    assert stock(db) == before and db.query(BoxEvent).count() == n_events
    assert box(db, waiting).state == "WAITING"


def test_missing_box_is_refused_on_the_floor(staff, manager, db, spots):
    a = p2(db, "VDA", 8)
    [b] = labelled(manager, a, 8)
    db.execute(text("UPDATE boxes SET state = 'MISSING', updated_at = now(), updated_by = created_by WHERE code = :c"),
               {"c": b})
    db.commit()
    plan = map_preview(staff, OTHER, [b])
    assert not plan["can_apply"] and "MISSING" in " ".join(plan["boxes"][0]["errors"])


def test_map_is_all_or_nothing_when_a_later_step_fails(staff, manager, db, spots, monkeypatch):
    a = p2(db, "VDA", 20, size="M")
    w1, w2 = blanks(manager, 2)
    filled(staff, w1, ("VDA", "BLACK", "M", 6))
    filled(staff, w2, ("VDA", "BLACK", "M", 4))
    plan = map_preview(staff, HERE, [w1, w2])
    before, n_events = stock(db), db.query(BoxEvent).count()
    real, calls = box_stock._Writer.box, []

    def second_box_fails(self, op, note):
        calls.append(op["box_id"])
        if len(calls) == 2:
            raise HTTPException(status_code=409, detail="simulated failure. Nothing was changed.")
        return real(self, op, note)

    monkeypatch.setattr(box_stock._Writer, "box", second_box_fails)
    r = map_apply(staff, HERE, [w1, w2], plan)
    assert r.status_code == 409 and len(calls) == 2
    assert stock(db) == before and db.query(BoxEvent).count() == n_events     # the first box's changes rolled back
    assert box(db, w1).state == box(db, w2).state == "WAITING"
    assert db.get(InventoryItem, a).quantity == 20


def test_map_stale_preview_is_refused(staff, manager, db, spots):
    w1, w2 = blanks(manager, 2)
    filled(staff, w1, ("VDA", "BLACK", "M", 6))
    filled(staff, w2, ("VDA", "BLACK", "M", 4))
    plan = map_preview(staff, HERE, [w1, w2])
    assert map_apply(manager, OTHER, [w2]).status_code == 200           # someone else maps w2 first
    before = stock(db)
    r = map_apply(staff, HERE, [w1, w2], plan)
    assert r.status_code == 409 and "Preview again" in r.json()["detail"]
    assert stock(db) == before and box(db, w1).state == "WAITING"
    assert box(db, w2).location_id == spots[OTHER]


def test_map_into_a_spot_with_several_pack_sizes_asks_a_person(staff, manager, db, spots):
    p2(db, "VDA", 16, pcs=8)
    p2(db, "VDA", 12, pcs=6)
    [w] = blanks(manager, 1)
    filled(staff, w, ("VDA", "BLACK", "OS", 6))
    plan = map_preview(staff, HERE, [w])
    assert not plan["can_apply"] and "several pack sizes" in " ".join(plan["boxes"][0]["errors"])


def test_waiting_box_shows_who_filled_it_and_office_screens_still_refuse_it(staff, manager, db, spots):
    a = p2(db, "VDA", 20)
    [w] = blanks(manager, 1)
    filled(staff, w, ("VDA", "BLACK", "OS", 6))
    look = manager.get("/api/boxes/lookup", params={"q": w}).json()
    assert look["filled_by"] == STAFF_NAME and look["state"] == "WAITING"
    plan = bs.preview(manager, "map", {"code": HERE, "lines": [], "boxes": [w]})
    assert not plan["can_apply"] and "floor app" in " ".join(plan["boxes"][0]["errors"])
    plan = bs.preview(manager, "count", bs.count_body(HERE, [(a, 20)], boxes=[w]))
    assert not plan["can_apply"]


def test_dashboard_shows_waiting_to_be_mapped_next_to_total_stock(staff):
    html = staff.get("/").text
    i, j = html.find('id="currentStyleTotalQty"'), html.find('id="waitingToMap"')
    assert 0 < i < j and "Waiting to be mapped" in html and "/static/app.js?v=37.2" in html
    stats = staff.get("/api/stats").json()
    assert (stats["waiting_boxes"], stats["waiting_pieces"]) == (0, 0)


# ================================================================================================ batch fill
GRID = ["XS", "S", "M", "L", "XL", "2XL", "3XL"]


def fill_many(client, codes, lines):
    return client.post("/api/floor/add-box", json={"codes": codes, "lines": [
        {"style": s, "color": c, "size": z, "qty": q} for s, c, z, q in lines]})


def test_batch_of_10_with_the_size_grid_same_contents_in_every_box(staff, manager, db, spots):
    p2(db, "VDA", 20)
    codes = blanks(manager, 10)
    grid = [("VDAW-045", "PINK", size, qty) for size, qty in zip(GRID, (1, 2, 3, 3, 2, 1, 1))]   # 13 pcs per box
    before, n_lines = stock(db), db.query(BoxLine).count()
    r = fill_many(staff, [c.lower() for c in codes], grid)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["count"], out["pieces_per_box"], out["total"], out["codes"]) == (10, 13, 130, codes)
    staff_id = user_id(db, "stafftest")
    expected = [(s, c, z, q, None) for s, c, z, q in grid]
    for code in codes:
        b = box(db, code)
        assert (b.state, b.location_id, b.updated_by) == ("WAITING", None, staff_id)
        assert lines_of(db, code) == expected                          # identical lines in every box
        assert events(db, code) == [("BLANK_CREATED", user_id(db, "mgrtest")), ("FILLED", staff_id)]
    notes = [e.note for e in db.query(BoxEvent).filter(BoxEvent.event == "FILLED")]
    assert len(notes) == 10 and all(n.startswith("Filled (13 pcs, 1 of 10 filled together): VDAW-045 PINK") for n in notes)
    assert db.query(BoxLine).count() == n_lines + 70
    assert stock(db) == before                                         # not stock until mapped
    stats = staff.get("/api/stats").json()
    assert (stats["waiting_boxes"], stats["waiting_pieces"], stats["total_units"]) == (10, 130, 20)


def test_batch_with_mixed_lines(staff, manager, db, spots):
    codes = blanks(manager, 3)
    lines = [("VDA", "BLACK", "M", 6), ("VDA", "BLACK", "L", 2), ("EHX", "BLUE", "S", 4)]
    out = fill_many(staff, codes, lines).json()
    assert (out["count"], out["pieces_per_box"], out["total"], out["summary"]["mixed"]) == (3, 12, 36, True)
    for code in codes:
        assert lines_of(db, code) == [(s, c, z, q, None) for s, c, z, q in lines]


@pytest.mark.parametrize("bad", ["void", "filled", "in_stock", "unknown", "twice", "not_a_label"])
def test_one_bad_label_in_a_batch_saves_nothing_and_names_it(staff, manager, db, spots, bad):
    a = p2(db, "VDA", 20)
    [shelf] = labelled(manager, a, 8)
    good = blanks(manager, 9)
    spare, filled_one = blanks(manager, 2)
    filled(staff, filled_one, ("VDA", "RED", "S", 1))
    manager.post("/api/boxes/void", json={"codes": [spare], "reason": "torn"})
    culprit, status, words = {
        "void": (spare, 409, "a voided label"),
        "filled": (filled_one, 409, "already filled"),
        "in_stock": (shelf, 409, f"already in stock at {HERE}"),
        "unknown": ("LPN99999999", 404, "Not in the system"),
        "twice": (good[3], 400, "Scanned twice"),
        "not_a_label": ("R3-S5-L2", 400, "Not an Alexander box label"),
    }[bad]
    codes = good[:5] + [culprit] + good[5:]
    before, n_events, n_lines = stock(db), db.query(BoxEvent).count(), db.query(BoxLine).count()
    r = fill_many(staff, codes, [("VDB", "BLUE", "M", 9)])
    assert r.status_code == status, r.text
    d = r.json()["detail"]
    assert culprit in d and words in d and "Nothing was saved" in d, d
    db.expire_all()
    assert {box(db, c).state for c in good} == {"BLANK"}
    assert stock(db) == before and db.query(BoxEvent).count() == n_events and db.query(BoxLine).count() == n_lines


def test_batch_needs_a_label_and_good_contents(staff, manager, db, spots):
    codes = blanks(manager, 2)
    r = fill_many(staff, [], [("VDA", "RED", "S", 1)])
    assert r.status_code == 400 and "at least one blank box label" in r.json()["detail"]
    r = fill_many(staff, codes, [("VDA", "RED", "S", 1), ("VDA", "", "M", 0)])
    assert r.status_code == 400 and "Line 2" in r.json()["detail"]
    assert {box(db, c).state for c in codes} == {"BLANK"}


def test_batch_concurrency_a_box_filled_meanwhile_refuses_the_whole_batch(staff, manager, db, spots):
    """Worker A is saving box 5; worker B's batch of 10 (with box 5) waits for A, then is refused as a whole."""
    codes = blanks(manager, 10)
    a_session = SessionLocal()
    result = {}
    try:
        a_session.query(Box).filter(Box.code == codes[4]).with_for_update().one()
        t = threading.Thread(target=lambda: result.setdefault("r", fill_many(staff, codes, [("VDB", "BLUE", "M", 9)])))
        t.start()
        time.sleep(0.8)
        assert t.is_alive(), "B must wait for A's lock"
        fill_blank_box(a_session, codes[4], [{"style": "VDA", "color": "RED", "size": "S", "qty": 3}],
                       user_id(a_session, "mgrtest"))
        a_session.commit()
        t.join(timeout=15)
        assert not t.is_alive()
    finally:
        a_session.close()
    r = result["r"]
    assert r.status_code == 409 and codes[4] in r.json()["detail"] and "already filled" in r.json()["detail"]
    assert lines_of(db, codes[4]) == [("VDA", "RED", "S", 3, None)]
    assert {box(db, c).state for c in codes if c != codes[4]} == {"BLANK"}


def test_map_many_boxes_in_one_confirm_totals_match(staff, manager, db, spots):
    codes = blanks(manager, 10)
    grid = [("VDE", "GREY", size, qty) for size, qty in zip(GRID, (1, 1, 2, 2, 1, 1, 1))]        # 9 pcs per box
    assert fill_many(staff, codes, grid).status_code == 200
    units = total_units(staff)
    plan = map_preview(staff, HERE, codes)
    assert plan["can_apply"] and plan["pieces_added"] == 90 and len(plan["boxes"]) == 10
    r = map_apply(staff, HERE, codes, plan)
    assert r.status_code == 200 and (r.json()["boxes_mapped"], r.json()["pieces_added"]) == (10, 90), r.text
    db.expire_all()
    rows = db.query(InventoryItem).filter(InventoryItem.style == "VDE").order_by(InventoryItem.id).all()
    assert [(i.size, i.quantity) for i in rows] == [(s, q * 10) for _, _, s, q in grid]      # one row per size
    assert total_units(staff) == units + 90
    assert sum(m.change_amount for m in db.query(StockMovement)) == 90
    assert {box(db, c).state for c in codes} == {"IN_STOCK"}
    stats = staff.get("/api/stats").json()
    assert (stats["waiting_boxes"], stats["waiting_pieces"]) == (0, 0)
