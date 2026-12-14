"""Map / Count by box (PR D): scanned boxes are never added twice (same spot = nothing, other spot = move, MISSING =
found), the Boxes field makes new boxes, Count marks unscanned boxes MISSING and moves boxes found from elsewhere.
Part 2 only, nothing deleted, every stock change a movement and every box change an event by the logged-in user."""
import pytest
from sqlalchemy import text

from app.models import Box, BoxEvent, BoxLine, InventoryItem, StockMovement
from tests import test_boxes as box_tests
from tests import test_stock_scan as stock_scan_tests

spots = stock_scan_tests.spots          # fixture: R3-S5-L2, R3-GF-L1, W-SB-L2, R-RECV, R9-S9-L9 (off)
p2 = stock_scan_tests.p2
label, one = box_tests.label, box_tests.one
HERE, OTHER = "R3-S5-L2", "R3-GF-L1"


def preview(client, kind, body):
    r = client.post(f"/api/stock-scan/{kind}/preview", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def apply(client, kind, body, plan=None):
    plan = plan or preview(client, kind, body)
    return client.post(f"/api/stock-scan/{kind}/apply", json={**body, "plan_hash": plan["plan_hash"]})


def labelled(client, item_id, *qtys):
    _, r = label(client, {"code": HERE, "boxes": [one(item_id, q) for q in qtys]})
    assert r.status_code == 200, r.text
    return r.json()["boxes"]


def box(db, code):
    db.expire_all()
    return db.query(Box).filter(Box.code == code).one()


def lines_of(db, code, current=True):
    b = box(db, code)
    q = db.query(BoxLine).filter(BoxLine.box_id == b.id)
    if current:
        q = q.filter(BoxLine.replaced_at.is_(None))
    return q.order_by(BoxLine.line_no).all()


def events(db, code):
    return [e.event for e in db.query(BoxEvent).filter(BoxEvent.box_id == box(db, code).id).order_by(BoxEvent.id)]


def moves(db, item_id):
    db.expire_all()
    return [(m.movement_type, m.change_amount, m.quantity_after, m.staff_name)
            for m in db.query(StockMovement).filter(StockMovement.item_id == item_id).order_by(StockMovement.id)]


def qty(db, item_id):
    db.expire_all()
    i = db.get(InventoryItem, item_id)
    return i.quantity, i.is_active


def count_body(code, counts, boxes=(), found=()):
    return {"code": code, "counts": [{"item_id": i, "counted": n} for i, n in counts], "boxes": list(boxes),
            "found": list(found)}


# ------------------------------------------------------------------------------------------------ Map: Boxes field
def test_map_boxes_field_makes_new_boxes_and_loose_pieces(manager, db, spots):
    body = {"code": HERE, "lines": [{"style": "VDX-1", "color": "pink", "size": "m", "pcs_per_box": 6, "boxes": 3,
                                     "quantity": 20}]}
    plan = preview(manager, "map", body)
    ln = plan["lines"][0]
    assert plan["can_apply"] and plan["new_boxes"] == 3 and (ln["boxes"], ln["loose"], ln["after"]) == (3, 2, 20)
    r = apply(manager, "map", body, plan)
    assert r.status_code == 200, r.text
    assert r.json()["new_boxes"] == ["LPN10000001", "LPN10000002", "LPN10000003"]
    row = InventoryItem.__table__
    item = db.query(InventoryItem).filter(row.c.style == "VDX-1").one()
    assert (item.quantity, item.pcs_per_box, item.location_id) == (20, 6, spots[HERE])
    assert moves(db, item.id) == [("NEW_ENTRY", 20, 20, "Mgrtest Person")]
    for code in r.json()["new_boxes"]:
        assert [(x.item_id, x.style, x.color, x.size, x.qty) for x in lines_of(db, code)] == [
            (item.id, "VDX-1", "PINK", "M", 6)]
        assert events(db, code) == ["MAPPED"] and box(db, code).location_id == spots[HERE]
    look = manager.get("/api/locations/lookup", params={"q": HERE}).json()
    assert look["pieces_in_boxes"] == 18 and len(look["boxes"]) == 3 and look["items"][0]["in_boxes"] == 18
    view = manager.get("/api/stock-scan/location", params={"code": HERE, "mode": "map"}).json()
    assert view["rows"][0]["in_boxes"] == 18 and len(view["boxes"]) == 3
    blind = manager.get("/api/stock-scan/location", params={"code": HERE, "mode": "count"}).json()
    assert "boxes" not in blind and "quantity" not in blind["rows"][0] and "in_boxes" not in blind["rows"][0]


def test_map_boxes_field_adds_to_the_same_row(manager, db, spots):
    a = p2(db, "VDA", 4, pcs=6)
    r = apply(manager, "map", {"code": HERE, "lines": [{"style": "VDA", "color": "BLACK", "pcs_per_box": 6,
                                                         "boxes": 2, "quantity": 12}]})
    assert r.status_code == 200, r.text
    assert qty(db, a) == (16, True) and moves(db, a)[-1][:3] == ("STOCK_IN", 12, 16)
    assert [x.item_id for c in r.json()["new_boxes"] for x in lines_of(db, c)] == [a, a]


@pytest.mark.parametrize("line,error", [
    ({"style": "VDA", "boxes": 2, "quantity": 12}, "Boxes needs Pcs/box"),
    ({"style": "VDA", "boxes": 2, "pcs_per_box": 6, "quantity": 11}, "less than 2 boxes x 6 pcs = 12"),
    ({"style": "VDA", "boxes": "two", "pcs_per_box": 6, "quantity": 12}, "Boxes must be"),
    ({"style": "VDA", "boxes": 0, "pcs_per_box": 6, "quantity": 12}, "Boxes must be"),
])
def test_map_boxes_field_errors(manager, db, spots, line, error):
    plan = preview(manager, "map", {"code": HERE, "lines": [line]})
    assert not plan["can_apply"] and any(error in e for e in plan["lines"][0]["errors"])


# ------------------------------------------------------------------------------------------------ Map: scanned boxes
def test_map_box_already_here_changes_nothing(manager, db, spots):
    a = p2(db, "VDA", 16)
    [code] = labelled(manager, a, 8)
    plan = preview(manager, "map", {"code": HERE, "boxes": [code.lower()]})
    assert plan["boxes"][0]["action"] == "ALREADY_HERE" and not plan["can_apply"]
    assert apply(manager, "map", {"code": HERE, "boxes": [code]}, plan).status_code == 409
    assert qty(db, a) == (16, True) and events(db, code) == ["LABELLED"]


def test_map_box_from_another_spot_is_a_move(manager, db, spots):
    a = p2(db, "VDA", 20, pcs=8)
    [code] = labelled(manager, a, 8)
    before_moves = db.query(StockMovement).count()
    body = {"code": OTHER, "boxes": [code], "note": "restock"}
    plan = preview(manager, "map", body)
    b = plan["boxes"][0]
    assert (b["action"], b["from"], b["pieces"], plan["pieces_moved"], plan["pieces_added"]) == (
        "MOVE", HERE, 8, 8, 0)
    r = apply(manager, "map", body, plan)
    assert r.status_code == 200, r.text
    new = db.query(InventoryItem).filter(InventoryItem.location_id == spots[OTHER]).one()
    assert qty(db, a) == (12, True) and (new.quantity, new.pcs_per_box, new.style) == (8, 8, "VDA")
    assert moves(db, a)[-1] == ("MOVE_OUT", -8, 12, "Mgrtest Person")
    assert moves(db, new.id) == [("MOVE_IN", 8, 8, "Mgrtest Person")]
    assert db.query(StockMovement).count() == before_moves + 2
    assert box(db, code).location_id == spots[OTHER] and box(db, code).state == "IN_STOCK"
    assert [x.item_id for x in lines_of(db, code)] == [new.id]                       # re-linked to the row there
    old = [x for x in lines_of(db, code, current=False) if x.replaced_at is not None]
    assert [x.item_id for x in old] == [a] and old[0].replaced_by is not None        # never edited, only replaced
    ev = db.query(BoxEvent).filter(BoxEvent.event == "MOVED").one()
    assert (ev.from_location_id, ev.to_location_id) == (spots[HERE], spots[OTHER]) and "restock" in ev.note
    assert manager.get("/api/boxes/lookup", params={"q": code}).json()["check"] == []

    # moving it back adds to the original row (same item and pack size)
    r = apply(manager, "map", {"code": HERE, "boxes": [code]})
    assert r.status_code == 200, r.text
    assert qty(db, a) == (20, True) and qty(db, new.id) == (0, False)                # emptied row hidden
    assert [m[0] for m in moves(db, new.id)] == ["MOVE_IN", "MOVE_OUT", "DEACTIVATE"]
    assert [x.item_id for x in lines_of(db, code)] == [a]


def test_map_move_refused_when_the_old_row_has_fewer_pieces(manager, db, spots):
    a = p2(db, "VDA", 20)
    [code] = labelled(manager, a, 8)
    db.execute(text("UPDATE inventory_items SET quantity = 5 WHERE id = :i"), {"i": a})
    db.commit()
    plan = preview(manager, "map", {"code": OTHER, "boxes": [code]})
    assert not plan["can_apply"] and "has only 5 pcs" in plan["boxes"][0]["errors"][0]


def test_map_two_boxes_from_one_row_cannot_take_more_than_it_has(manager, db, spots):
    a = p2(db, "VDA", 16)
    c1, c2 = labelled(manager, a, 8, 8)
    db.execute(text("UPDATE inventory_items SET quantity = 12 WHERE id = :i"), {"i": a})
    db.commit()
    plan = preview(manager, "map", {"code": OTHER, "boxes": [c1, c2]})
    assert not plan["can_apply"] and all("box(es) say 16" in b["errors"][0] for b in plan["boxes"])


def test_map_refuses_empty_unknown_and_twice_scanned_boxes(manager, db, spots):
    a = p2(db, "VDA", 16)
    c1, c2 = labelled(manager, a, 8, 8)
    db.execute(text("UPDATE boxes SET state = 'EMPTY', location_id = NULL WHERE code = :c"), {"c": c2})
    db.commit()
    plan = preview(manager, "map", {"code": OTHER, "boxes": [c1, c1, c2, "LPN10009999", "R3-S5-L2"]})
    errs = [b["errors"][0] if b["errors"] else "" for b in plan["boxes"]]
    assert errs[0] == "" and "twice" in errs[1] and "EMPTY" in errs[2] and "Unknown" in errs[3]
    assert "not a box number" in errs[4] and not plan["can_apply"]


def test_map_missing_box_found_adds_its_pieces_back(manager, db, spots):
    a = p2(db, "VDA", 16, pcs=8)
    c1, c2 = labelled(manager, a, 8, 8)
    r = apply(manager, "count", count_body(HERE, [(a, 0)], boxes=[c1]))   # c2 not scanned -> MISSING, row 16 -> 8
    assert r.status_code == 200, r.text
    assert qty(db, a) == (8, True) and box(db, c2).state == "MISSING" and events(db, c2)[-1] == "MISSING"
    plan = preview(manager, "map", {"code": HERE, "boxes": [c2]})
    assert plan["boxes"][0]["action"] == "FOUND" and plan["pieces_added"] == 8
    r = apply(manager, "map", {"code": HERE, "boxes": [c2]}, plan)
    assert r.status_code == 200, r.text
    assert qty(db, a) == (16, True) and moves(db, a)[-1][:3] == ("STOCK_IN", 8, 16)
    assert box(db, c2).state == "IN_STOCK" and events(db, c2)[-1] == "FOUND"


def test_map_box_into_a_row_with_another_pack_size_is_refused(manager, db, spots):
    a = p2(db, "VDA", 8, pcs=8)
    [code] = labelled(manager, a, 8)
    p2(db, "VDA", 4, pcs=6, row="3", sec="FRONT", lvl="1")     # same item at the other spot, other pack size
    plan = preview(manager, "map", {"code": OTHER, "boxes": [code]})
    assert not plan["can_apply"] and "pcs/box 6" in plan["boxes"][0]["errors"][0]


def test_map_by_box_stale_preview_is_refused(manager, db, spots):
    a = p2(db, "VDA", 20)
    [code] = labelled(manager, a, 8)
    plan = preview(manager, "map", {"code": OTHER, "boxes": [code]})
    assert apply(manager, "map", {"code": HERE, "lines": [{"style": "VDA", "color": "BLACK", "quantity": 1}]}
                 ).status_code == 200                           # the old row changed after the preview
    r = apply(manager, "map", {"code": OTHER, "boxes": [code]}, plan)
    assert r.status_code == 409 and "changed since your preview" in r.json()["detail"]
    assert box(db, code).location_id == spots[HERE] and qty(db, a) == (21, True)


# ------------------------------------------------------------------------------------------------ Count by box
def test_count_all_boxes_scanned_and_loose_matches(manager, db, spots):
    a = p2(db, "VDA", 20)
    c1, c2 = labelled(manager, a, 8, 8)
    plan = preview(manager, "count", count_body(HERE, [(a, 4)], boxes=[c1, c2]))
    ln = plan["lines"][0]
    assert (ln["loose"], ln["in_boxes"], ln["counted"], ln["diff"], ln["action"]) == (4, 16, 20, 0, "NO_CHANGE")
    assert plan["ok"] and plan["changes"] == 0 and plan["confirm_only"] and plan["can_apply"]
    assert plan["not_scanned"] == []
    n_moves = db.query(StockMovement).count()
    r = apply(manager, "count", count_body(HERE, [(a, 4)], boxes=[c1, c2]), plan)          # "Confirm count"
    assert r.status_code == 200, r.text
    assert r.json()["confirmed"] and r.json()["boxes_counted"] == 2
    assert db.query(StockMovement).count() == n_moves and qty(db, a) == (20, True)          # no stock movement
    for c in (c1, c2):
        ev = db.query(BoxEvent).filter(BoxEvent.box_id == box(db, c).id).order_by(BoxEvent.id.desc()).first()
        assert ev.event == "COUNTED" and "confirmed, no change" in ev.note and ev.to_location_id == spots[HERE]


def test_count_with_no_box_and_no_change_has_nothing_to_record(manager, db, spots):
    a = p2(db, "VDA", 20)
    plan = preview(manager, "count", count_body(HERE, [(a, 20)]))
    assert plan["ok"] and not plan["confirm_only"] and not plan["can_apply"]
    assert apply(manager, "count", count_body(HERE, [(a, 20)]), plan).status_code == 409


def test_count_unscanned_box_goes_missing_and_rows_go_down(manager, db, spots):
    a = p2(db, "VDA", 20)
    c1, c2 = labelled(manager, a, 8, 8)
    body = count_body(HERE, [(a, 4)], boxes=[c1], found=[])
    plan = preview(manager, "count", body)
    assert [b["code"] for b in plan["not_scanned"]] == [c2] and plan["not_scanned"][0]["pieces"] == 8
    ln = plan["lines"][0]
    assert (ln["counted"], ln["diff"], ln["goes_down"], ln["big"]) == (12, -8, True, False) and plan["can_apply"]
    r = apply(manager, "count", body, plan)
    assert r.status_code == 200, r.text
    assert r.json()["boxes_missing"] == [c2]
    assert qty(db, a) == (12, True) and moves(db, a)[-1] == ("SET_EXACT", -8, 12, "Mgrtest Person")
    assert box(db, c2).state == "MISSING" and box(db, c2).location_id == spots[HERE]
    assert events(db, c1)[-1] == "COUNTED" and events(db, c2)[-1] == "MISSING"
    look = manager.get("/api/locations/lookup", params={"q": HERE}).json()
    assert look["pieces_in_boxes"] == 8 and {b["code"]: b["state"] for b in look["boxes"]} == {
        c1: "IN_STOCK", c2: "MISSING"}


def test_count_missing_big_box_needs_an_admin(manager, admin, db, spots):
    a = p2(db, "VDA", 30)
    c1, c2 = labelled(manager, a, 24, 6)
    body = count_body(HERE, [(a, 0)], boxes=[c2])
    plan = preview(manager, "count", body)
    assert plan["needs_admin"] and not plan["can_apply"] and plan["lines"][0]["diff"] == -24
    r = apply(manager, "count", body, plan)
    assert r.status_code == 403 and qty(db, a) == (30, True) and box(db, c1).state == "IN_STOCK"
    r = apply(admin, "count", body)
    assert r.status_code == 200, r.text
    assert qty(db, a) == (6, True) and box(db, c1).state == "MISSING"


def test_count_box_found_from_elsewhere_is_moved_not_a_difference(manager, db, spots):
    a = p2(db, "VDA", 20, pcs=8)
    [code] = labelled(manager, a, 16)
    b = p2(db, "VDA", 3, pcs=8, row="3", sec="FRONT", lvl="1")     # same item already at the other spot
    body = count_body(OTHER, [(b, 3)], boxes=[code])
    plan = preview(manager, "count", body)
    ln = plan["lines"][0]
    assert plan["boxes"][0]["action"] == "MOVE" and plan["boxes"][0]["from"] == HERE
    assert (ln["before"], ln["boxes_in"], ln["counted"], ln["diff"], ln["action"]) == (3, 16, 19, 0, "NO_CHANGE")
    assert plan["can_apply"] and not plan["needs_admin"] and plan["changes"] == 1
    r = apply(manager, "count", body, plan)
    assert r.status_code == 200, r.text
    assert qty(db, a) == (4, True) and qty(db, b) == (19, True)
    assert moves(db, a)[-1][:3] == ("MOVE_OUT", -16, 4) and moves(db, b)[-1][:3] == ("MOVE_IN", 16, 19)
    assert box(db, code).location_id == spots[OTHER] and events(db, code)[-1] == "MOVED"
    assert [x.item_id for x in lines_of(db, code)] == [b]


def test_count_missing_box_found_comes_back_then_loose_difference(manager, db, spots):
    a = p2(db, "VDA", 16, pcs=8)
    c1, c2 = labelled(manager, a, 8, 8)
    assert apply(manager, "count", count_body(HERE, [(a, 0)], boxes=[c1])).status_code == 200   # c2 missing, 8 left
    body = count_body(HERE, [(a, 2)], boxes=[c1, c2])
    plan = preview(manager, "count", body)
    ln = plan["lines"][0]
    assert plan["boxes"][1]["action"] == "FOUND"
    assert (ln["before"], ln["boxes_in"], ln["counted"], ln["diff"], ln["action"]) == (8, 8, 18, 2, "SET")
    r = apply(manager, "count", body, plan)
    assert r.status_code == 200, r.text
    assert [m[:3] for m in moves(db, a)[-2:]] == [("STOCK_IN", 8, 16), ("SET_EXACT", 2, 18)]
    assert box(db, c2).state == "IN_STOCK" and events(db, c2)[-1] == "FOUND"


def test_count_box_whose_row_is_gone_makes_a_found_row(manager, admin, db, spots):
    a = p2(db, "VDA", 8, pcs=8)
    [code] = labelled(manager, a, 8)
    db.execute(text("UPDATE inventory_items SET is_active = false WHERE id = :i"), {"i": a})
    db.commit()
    body = count_body(HERE, [], boxes=[code])
    plan = preview(manager, "count", body)
    ln = plan["lines"][0]
    assert (ln["kind"], ln["counted"], ln["diff"], ln["action"]) == ("FOUND", 8, 8, "NEW_ROW") and plan["can_apply"]
    r = apply(manager, "count", body, plan)
    assert r.status_code == 200, r.text
    new = db.query(InventoryItem).filter(InventoryItem.is_active.is_(True)).one()
    assert new.id != a and new.quantity == 8 and moves(db, new.id)[0][:3] == ("NEW_ENTRY", 8, 8)
    assert [x.item_id for x in lines_of(db, code)] == [new.id] and events(db, code)[-1] == "COUNTED"


def test_count_found_loose_joins_a_new_row_from_a_moved_box(manager, db, spots):
    a = p2(db, "VDA", 8, pcs=8)
    [code] = labelled(manager, a, 8)
    body = count_body(OTHER, [], boxes=[code], found=[{"style": "VDA", "color": "BLACK", "quantity": 3}])
    plan = preview(manager, "count", body)
    [ln] = plan["lines"]
    assert (ln["kind"], ln["boxes_in"], ln["loose"], ln["counted"], ln["diff"]) == ("FOUND", 8, 3, 11, 3)
    r = apply(manager, "count", body, plan)
    assert r.status_code == 200, r.text
    new = db.query(InventoryItem).filter(InventoryItem.location_id == spots[OTHER]).one()
    assert [m[:3] for m in moves(db, new.id)] == [("MOVE_IN", 8, 8), ("SET_EXACT", 3, 11)]
    assert qty(db, a) == (0, False) and moves(db, a)[-1][:3] == ("DEACTIVATE", 0, 0)   # emptied row hidden


def test_count_by_box_stale_preview_is_refused(manager, db, spots):
    a = p2(db, "VDA", 20)
    c1, c2 = labelled(manager, a, 8, 8)
    body = count_body(HERE, [(a, 4)], boxes=[c1])
    plan = preview(manager, "count", body)
    assert apply(manager, "map", {"code": OTHER, "boxes": [c2]}).status_code == 200   # c2 moved away meanwhile
    r = apply(manager, "count", body, plan)
    assert r.status_code == 409 and box(db, c2).location_id == spots[OTHER]


def test_box_history_is_append_only_after_moves(manager, db, spots):
    a = p2(db, "VDA", 20)
    [code] = labelled(manager, a, 8)
    assert apply(manager, "map", {"code": OTHER, "boxes": [code]}).status_code == 200
    b = box(db, code)
    with pytest.raises(Exception):
        db.execute(text("DELETE FROM box_events WHERE box_id = :b"), {"b": b.id})
    db.rollback()
    with pytest.raises(Exception):
        db.execute(text("UPDATE box_lines SET qty = 1 WHERE box_id = :b"), {"b": b.id})
    db.rollback()
    assert events(db, code) == ["LABELLED", "MOVED"]


def test_box_linked_to_a_non_part2_row_is_refused(manager, db, spots):
    a = p2(db, "VDA", 8)
    [code] = labelled(manager, a, 8)
    db.execute(text("UPDATE inventory_items SET warehouse_part = 'PART_1' WHERE id = :i"), {"i": a})
    db.commit()
    for kind, body in [("map", {"code": OTHER, "boxes": [code]}), ("count", count_body(OTHER, [], boxes=[code]))]:
        plan = preview(manager, kind, body)
        assert "not Part 2" in plan["boxes"][0]["errors"][0], kind
        assert apply(manager, kind, body, plan).status_code == 409
    assert qty(db, a) == (8, True) and box(db, code).location_id == spots[HERE]
