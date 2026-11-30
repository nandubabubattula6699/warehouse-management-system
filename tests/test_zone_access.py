"""Assigned zone is ENFORCED on every stock write (server-side), and admins can change an existing user's
role / zone in one save (recorded, user logged out once). ADMIN and ALL_ZONES behave as before."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app
from app.models import InventoryItem, StockMovement, UserAccessChange, WarehouseUser
from tests.conftest import PASSWORD, _logged_in, make_user

P1_ZONE, P2_ZONE = "PART_1_ALLBIRDS", "PART_2_VD_VALENTINO"


def _p1(db, qty=15, style="A11079"):
    i = InventoryItem(style=style, color="STANDARD", size="8", line="2", section="1", level="1",
                      location="Line 2 • Sec 1 • Lvl 1", warehouse_part="PART_1", brand="ALLBIRDS", quantity=qty)
    db.add(i)
    db.commit()
    return i


def _p2(db, qty=24, style="VDBP-039"):
    i = InventoryItem(style=style, color="CAMO", size="OS", row_pos="4", section="21", level="1", pcs_per_box=8,
                      location="Row 4 • Sec 21 • Lvl 1", warehouse_part="PART_2", brand="VON DUTCH", quantity=qty)
    db.add(i)
    db.commit()
    return i


def _state(db, item_id):
    """(quantity, is_active, number of movements) - must be unchanged after a refusal."""
    db.expire_all()
    i = db.get(InventoryItem, item_id)
    return i.quantity, i.is_active, db.query(StockMovement).filter_by(item_id=item_id).count()


@pytest.fixture
def p1mgr(db):
    return _logged_in(db, "ronaldo", "MANAGER", zone=P1_ZONE)


@pytest.fixture
def p2mgr(db):
    return _logged_in(db, "p2mgr", "MANAGER", zone=P2_ZONE)


def _edit(item, **over):
    body = {"style": item.style, "color": item.color, "size": item.size, "line": item.line, "section": item.section,
            "level": item.level, "row_pos": item.row_pos, "pcs_per_box": item.pcs_per_box, "quantity": item.quantity}
    body.update(over)
    return body


# ------------------------------------------------------------------ every write refuses the other Part

def test_part1_user_adjust_and_set_only_in_part1(p1mgr, db):
    a, b = _p1(db), _p2(db)
    assert p1mgr.post(f"/api/items/{a.id}/adjust", json={"change_amount": -1}).status_code == 200
    assert p1mgr.post(f"/api/items/{a.id}/set-quantity", json={"new_quantity": 10}).status_code == 200
    before = _state(db, b.id)
    r = p1mgr.post(f"/api/items/{b.id}/adjust", json={"change_amount": -1})
    assert r.status_code == 403 and "Part 1 (Allbirds)" in r.json()["detail"] and "Nothing was saved" in r.json()["detail"]
    assert p1mgr.post(f"/api/items/{b.id}/set-quantity", json={"new_quantity": 0}).status_code == 403
    assert _state(db, b.id) == before


def test_part2_user_is_refused_in_part1(p2mgr, db):
    a, b = _p1(db), _p2(db)
    before = _state(db, a.id)
    assert p2mgr.post(f"/api/items/{a.id}/adjust", json={"change_amount": 1}).status_code == 403
    assert p2mgr.put(f"/api/items/{a.id}", json=_edit(a, quantity=99)).status_code == 403
    assert _state(db, a.id) == before
    assert p2mgr.post(f"/api/items/{b.id}/adjust", json={"change_amount": 1}).status_code == 200


def test_edit_row_cannot_touch_or_move_into_other_part(p1mgr, db):
    a, b = _p1(db), _p2(db)
    assert p1mgr.put(f"/api/items/{a.id}", json=_edit(a, quantity=14)).status_code == 200
    before_a, before_b = _state(db, a.id), _state(db, b.id)
    # moving the Allbirds row to a Row (Part 2) is refused, and nothing of the edit is kept
    r = p1mgr.put(f"/api/items/{a.id}", json=_edit(a, line=None, row_pos="4", section="21", level="1"))
    assert r.status_code == 403
    assert p1mgr.put(f"/api/items/{b.id}", json=_edit(b, quantity=0)).status_code == 403
    db.expire_all()
    assert db.get(InventoryItem, a.id).line == "2" and db.get(InventoryItem, a.id).style == "A11079"
    assert _state(db, a.id) == before_a and _state(db, b.id) == before_b


def test_create_row_only_in_own_part(p1mgr, db):
    new = {"style": "A20000", "size": "9", "line": "3", "section": "2", "level": "1", "quantity": 5, "location": "x"}
    assert p1mgr.post("/api/items", json=new).status_code == 201
    assert p1mgr.post("/api/items", json={**new, "line": None, "row_pos": "5"}).status_code == 403
    assert db.query(InventoryItem).count() == 1
    mv = db.query(StockMovement).one()
    assert mv.staff_name == "Ronaldo Person"  # the logged-in user (was the fixed text "Manager")


@pytest.mark.parametrize("style", ["VDNEW-1", "VOSB-099", "EHBG-099"])
def test_vd_vo_ed_styles_are_refused_on_a_line_for_everyone(admin, manager, db, style):
    """Brand rule: VD / VO / ED styles are always Part 2. On a Line they are refused for EVERY user, admin included."""
    a = _p1(db)
    line = {"line": "3", "section": "2", "level": "1"}
    for client in (admin, manager):
        r = client.post("/api/items", json={"style": style, **line, "quantity": 1, "location": "x"})
        assert r.status_code == 400 and "cannot be placed on Line 3" in r.json()["detail"], r.text
        r = client.post("/api/receiving", json={"style": style, **line, "quantity": 1})
        assert r.status_code == 400
        r = client.post("/api/sheet-submit", json={"rows": [{"action": "IN", "style": style, **line, "quantity": 1}]})
        assert r.status_code == 400 and "Sheet not saved" in r.json()["detail"]
        assert client.put(f"/api/items/{a.id}", json=_edit(a, style=style)).status_code == 400
        r = client.post("/api/styles/rename", json={"old_style": "A11079", "new_style": style})
        assert r.status_code == 400
    assert db.query(InventoryItem).count() == 1 and _state(db, a.id)[2] == 0
    db.expire_all()
    assert db.get(InventoryItem, a.id).style == "A11079"
    # on a Row the same style is fine (Part 2)
    r = admin.post("/api/items", json={"style": style, "row_pos": "5", "section": "2", "level": "1", "quantity": 1,
                                       "location": "x"})
    assert r.status_code == 201 and r.json()["warehouse_part"] == "PART_2"


def test_sheet_records_the_logged_in_user_not_the_typed_name(p1mgr, db):
    row = {"action": "IN", "style": "A30000", "size": "9", "line": "6", "section": "3", "level": "2", "quantity": 7}
    r = p1mgr.post("/api/sheet-submit", json={"rows": [row], "staff_name": "Somebody Else"})
    assert r.status_code == 200, r.text
    assert db.query(StockMovement).one().staff_name == "Ronaldo Person"


def test_inbound_approval_records_the_logged_in_admin_not_the_typed_name(admin, db):
    from app.models import InboundShipment
    r = admin.post("/api/inbound/shipments", json={"items": [
        {"style": "A40000", "size": "9", "line": "4", "section": "2", "level": "1", "quantity": 6}]})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    r = admin.post(f"/api/inbound/shipments/{sid}/approve", json={"approved_by": "Somebody Else"})
    assert r.status_code == 200, r.text
    mv = db.query(StockMovement).one()
    assert (mv.movement_type, mv.staff_name) == ("INBOUND_SHIPMENT_APPROVED", "Admintest Person")
    db.expire_all()
    assert db.get(InboundShipment, sid).approved_by == "Admintest Person"


def test_inbound_vd_on_a_line_is_refused_when_staged(admin, db):
    r = admin.post("/api/inbound/shipments", json={"items": [
        {"style": "VDBP-050", "line": "4", "section": "2", "level": "1", "quantity": 6}]})
    assert r.status_code == 400 and "cannot be placed on Line 4" in r.json()["detail"]


# ------------------------------------------------------------------ receiving pages (Part 2 only)

def _receiving_write_routes():
    from fastapi.routing import APIRoute

    from app.receiving_api import router
    for r in router.routes:
        if isinstance(r, APIRoute):
            for m in sorted(r.methods & {"POST", "PUT", "PATCH", "DELETE"}):
                yield m, r.path


def test_every_receiving_change_is_refused_for_a_part1_user(p1mgr):
    routes = list(_receiving_write_routes())
    assert len(routes) >= 13, routes  # LPN issue/print/reprint/void, receipts, files, photo, boxes, finish, approve, ...
    for method, path in routes:
        r = p1mgr.request(method, path.replace("{code}", "LPN0000001").replace("{batch_id}", "1")
                          .replace("{receipt_id}", "1").replace("{box_id}", "1"), json={})
        assert r.status_code == 403, f"{method} {path} -> {r.status_code} {r.text[:200]}"
        assert "Receiving (Part 2)" in r.json()["detail"]


def test_part2_and_all_zone_users_can_still_use_receiving(p2mgr, manager, db):
    for client in (p2mgr, manager):
        r = client.post("/api/lpn/batches", json={"count": 2})
        assert r.status_code == 200, r.text
        r = client.post("/api/receipts", json={"po_number": "PO-1"})
        assert r.status_code != 403, r.text
    # reading stays open for a Part 1 user
    p1 = _logged_in(db, "p1reader", "MANAGER", zone=P1_ZONE)
    assert p1.get("/api/receipts").status_code == 200


def test_deactivate_and_reactivate_only_in_own_part(p1mgr, db):
    a, b = _p1(db, qty=0), _p2(db, qty=0)
    assert p1mgr.post(f"/api/items/{a.id}/deactivate").status_code == 200
    assert p1mgr.post(f"/api/items/{a.id}/reactivate").status_code == 200
    before = _state(db, b.id)
    assert p1mgr.post(f"/api/items/{b.id}/deactivate").status_code == 403
    assert _state(db, b.id) == before
    db.query(InventoryItem).filter_by(id=b.id).update({"is_active": False})
    db.commit()
    assert p1mgr.post(f"/api/items/{b.id}/reactivate").status_code == 403
    db.expire_all()
    assert db.get(InventoryItem, b.id).is_active is False


def test_sheet_with_one_other_part_line_is_refused_as_a_whole(p1mgr, db):
    a, b = _p1(db), _p2(db)
    before_a, before_b = _state(db, a.id), _state(db, b.id)
    rows = [
        {"action": "IN", "style": "A11079", "size": "8", "line": "2", "section": "1", "level": "1", "quantity": 5},
        {"action": "IN", "style": "A30000", "size": "9", "line": "6", "section": "3", "level": "2", "quantity": 7},
        {"action": "SET", "style": "VDBP-039", "color": "CAMO", "row_pos": "4", "section": "21", "level": "1",
         "pcs_per_box": 8, "quantity": 0},
    ]
    r = p1mgr.post("/api/sheet-submit", json={"rows": rows})
    assert r.status_code == 403 and "Row #3" in r.json()["detail"] and "Sheet not saved" in r.json()["detail"]
    assert _state(db, a.id) == before_a and _state(db, b.id) == before_b
    assert db.query(InventoryItem).filter_by(style="A30000").count() == 0  # line 2 was rolled back too
    # OUT on a Part 2 row is refused as well; a Part 1-only sheet goes through
    out = {"action": "OUT", "style": "VDBP-039", "color": "CAMO", "row_pos": "4", "section": "21", "level": "1",
           "quantity": 1}
    assert p1mgr.post("/api/sheet-submit", json={"rows": [out]}).status_code == 403
    assert p1mgr.post("/api/sheet-submit", json={"rows": rows[:2]}).status_code == 200
    assert _state(db, b.id) == before_b


def test_receiving_records_login_user_and_respects_zone(db):
    staff = _logged_in(db, "recv1", "STAFF", zone=P1_ZONE)
    r = staff.post("/api/receiving", json={"style": "A11079", "size": "8", "line": "2", "section": "1", "level": "1",
                                           "quantity": 15, "staff_name": "Somebody Else"})
    assert r.status_code == 200, r.text  # STAFF may still receive (for now)
    mv = db.query(StockMovement).filter_by(movement_type="RECEIVING").one()
    assert mv.staff_name == "Recv1 Person"
    r = staff.post("/api/receiving", json={"style": "VDBP-039", "color": "CAMO", "row_pos": "4", "section": "21",
                                           "level": "1", "quantity": 8})
    assert r.status_code == 403
    assert db.query(InventoryItem).filter_by(warehouse_part="PART_2").count() == 0


def test_rename_only_when_every_row_of_the_style_is_in_own_part(p1mgr, db):
    _p1(db, style="A11079")
    _p1(db, style="MIXED1")
    _p2(db, style="MIXED1")
    assert p1mgr.post("/api/styles/rename", json={"old_style": "A11079", "new_style": "A11080"}).status_code == 200
    assert p1mgr.post("/api/styles/rename", json={"old_style": "MIXED1", "new_style": "MIXED2"}).status_code == 403
    assert db.query(InventoryItem).filter_by(style="MIXED1").count() == 2


def test_unknown_zone_refuses_every_write(db):
    c = _logged_in(db, "oddzone", "MANAGER", zone="SOMETHING_OLD")
    a = _p1(db)
    r = c.post(f"/api/items/{a.id}/adjust", json={"change_amount": 1})
    assert r.status_code == 403 and "not recognised" in r.json()["detail"]


def test_all_zones_manager_and_zoned_admin_are_unchanged(manager, db):
    a, b = _p1(db), _p2(db)
    assert manager.post(f"/api/items/{a.id}/adjust", json={"change_amount": 1}).status_code == 200
    assert manager.post(f"/api/items/{b.id}/adjust", json={"change_amount": 1}).status_code == 200
    adm = _logged_in(db, "zonedadmin", "ADMIN", zone=P1_ZONE)  # ADMIN is never limited
    assert adm.post(f"/api/items/{b.id}/adjust", json={"change_amount": 1}).status_code == 200


def test_reading_is_not_limited_by_zone(p1mgr, db):
    _p2(db)
    assert p1mgr.get("/api/styles/VDBP-039").status_code == 200
    assert p1mgr.get("/api/export-csv").status_code == 200


# ------------------------------------------------------------------ admin changes role / zone of an existing user

def test_admin_changes_zone_in_one_save_recorded_and_logs_user_out(admin, db):
    ronaldo = make_user(db, "ronaldo", role="MANAGER")
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "ronaldo", "password": PASSWORD}).status_code == 200
    b = _p2(db)
    assert c.post(f"/api/items/{b.id}/adjust", json={"change_amount": 1}).status_code == 200  # ALL_ZONES today

    r = admin.post(f"/api/admin/users/{ronaldo.id}/access", json={"role": "MANAGER", "assigned_zone": P1_ZONE})
    assert r.status_code == 200 and r.json()["logged_out"] is True
    db.expire_all()
    u = db.get(WarehouseUser, ronaldo.id)
    assert (u.role, u.assigned_zone, u.session_token) == ("MANAGER", P1_ZONE, None)
    assert db.query(WarehouseUser).count() == 2  # no new account
    ch = db.query(UserAccessChange).one()
    adm = db.query(WarehouseUser).filter_by(username="admintest").one()
    assert (ch.user_id, ch.old_role, ch.new_role, ch.old_zone, ch.new_zone, ch.changed_by) == (
        ronaldo.id, "MANAGER", "MANAGER", "ALL_ZONES", P1_ZONE, adm.id)

    # the old session is gone; after logging in again the new limit applies at once
    assert c.post(f"/api/items/{b.id}/adjust", json={"change_amount": 1}).status_code == 401
    assert c.post("/api/auth/login", json={"username": "ronaldo", "password": PASSWORD}).status_code == 200
    assert c.post(f"/api/items/{b.id}/adjust", json={"change_amount": 1}).status_code == 403
    assert c.get("/api/auth/me").json()["user"]["assigned_zone"] == P1_ZONE


def test_saving_the_same_access_records_nothing(admin, db):
    u = make_user(db, "same", role="MANAGER")
    r = admin.post(f"/api/admin/users/{u.id}/access", json={"role": "MANAGER", "assigned_zone": "ALL_ZONES"})
    assert r.json()["status"] == "unchanged"
    assert db.query(UserAccessChange).count() == 0


def test_access_change_rules(admin, manager, db):
    u = make_user(db, "someone", role="STAFF")
    nandu = make_user(db, "nandu", role="ADMIN")
    me = db.query(WarehouseUser).filter_by(username="admintest").one()
    bad = [({"role": "BOSS", "assigned_zone": "ALL_ZONES"}, u.id, 400),
           ({"role": "STAFF", "assigned_zone": "PART_3"}, u.id, 400),
           ({"role": "MANAGER", "assigned_zone": "ALL_ZONES"}, nandu.id, 400),  # primary admin keeps ADMIN
           ({"role": "MANAGER", "assigned_zone": "ALL_ZONES"}, me.id, 400),     # so does the admin saving
           ({"role": "STAFF", "assigned_zone": "ALL_ZONES"}, 99999, 404)]
    for body, uid, code in bad:
        assert admin.post(f"/api/admin/users/{uid}/access", json=body).status_code == code, (body, uid)
    assert manager.post(f"/api/admin/users/{u.id}/access",
                        json={"role": "ADMIN", "assigned_zone": "ALL_ZONES"}).status_code == 403
    assert db.query(UserAccessChange).count() == 0


def test_create_user_rejects_unknown_role_or_zone(admin, db):
    base = {"full_name": "N", "username": "newbie", "password": PASSWORD}
    assert admin.post("/api/admin/users", json={**base, "role": "BOSS"}).status_code == 400
    assert admin.post("/api/admin/users", json={**base, "assigned_zone": "PART_3"}).status_code == 400
    r = admin.post("/api/admin/users", json={**base, "role": "manager", "assigned_zone": "part_1_allbirds"})
    assert r.status_code == 200
    u = db.query(WarehouseUser).filter_by(username="newbie").one()
    assert (u.role, u.assigned_zone) == ("MANAGER", P1_ZONE)


def test_user_with_recorded_access_change_cannot_be_deleted(admin, db):
    u = make_user(db, "changed", role="STAFF")
    assert admin.post(f"/api/admin/users/{u.id}/access",
                      json={"role": "STAFF", "assigned_zone": P2_ZONE}).status_code == 200
    r = admin.delete(f"/api/admin/users/{u.id}")
    assert r.status_code == 409 and "Revoke" in r.json()["detail"]
    with db.bind.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM warehouse_users WHERE username = 'changed'")).scalar() == 1
