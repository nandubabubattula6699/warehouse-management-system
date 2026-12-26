"""Office report "Activity" (/activity): read-only, ADMIN / MANAGER only, California days, filters, totals that match the
stock_movements table exactly, paging, the .xlsx download."""
import io
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import text

from app import activity
from app.main import app
from app.models import (Box, BoxEvent, FloorDevice, InventoryItem, Location, LocationChange, ReviewFlag, StockMovement,
                        UserSession)
from tests import test_floor_f4 as f4
from tests import test_floor_tasks as ft
from tests.conftest import PASSWORD, make_user

spots = ft.spots
HERE, OTHER = ft.HERE, ft.OTHER
UTC = timezone.utc
API = ["/api/activity/summary", "/api/activity/spots", "/api/activity/boxes", "/api/activity/movements",
       "/api/activity/people", "/api/activity.xlsx"]


def rng(d1, d2=None, **extra):
    return {"preset": "range", "from": d1, "to": d2 or d1, **extra}


def get(client, path, **params):
    r = client.get(path, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def item(db, style="VDA", part="PART_2", qty=50, location_id=None, color="BLACK", size="M"):
    if part == "PART_1":
        it = InventoryItem(style=style, brand="ALLBIRDS", line="3", section="5", level="2", warehouse_part="PART_1",
                           location="Line 3 • Sec 5 • Lvl 2", location_code="L3-S5-L2", quantity=qty)
    else:
        it = InventoryItem(style=style, brand="VON DUTCH", color=color, size=size, warehouse_part="PART_2",
                           location="Row 3 • Sec 5 • Lvl 2", quantity=qty, location_id=location_id)
    db.add(it)
    db.commit()
    return it.id


def move(db, item_id, qty, at, staff="Someone", mtype=None, reason=None):
    """A movement at a UTC time (stock_movements keeps UTC without a zone)."""
    it = db.get(InventoryItem, item_id)
    db.add(StockMovement(item_id=item_id, style=it.style, change_amount=qty, quantity_after=max(0, qty),
                         movement_type=mtype or ("STOCK_IN" if qty > 0 else "STOCK_OUT"), reason=reason,
                         staff_name=staff, created_at=at))
    db.commit()


def ats(rows):
    return [r["at"] for r in rows]


def tables(db):
    db.expire_all()
    return {t: db.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in (
        "inventory_items", "stock_movements", "boxes", "box_lines", "box_events", "locations", "location_changes",
        "review_flags", "warehouse_users")}


# ================================================================================================ access
def test_only_admin_and_manager_with_an_office_login(anon, staff, manager, admin, db):
    others = []
    for name, role in (("lead1", "PART_1_LEAD"), ("lead2", "PART_2_LEAD"), ("viewer", "VIEWER")):
        make_user(db, name, role=role)
        c = TestClient(app)
        assert c.post("/api/auth/login", json={"username": name, "password": PASSWORD}).status_code == 200
        others.append(c)
    for path in API:
        assert anon.get(path).status_code == 401, path
        for c in [staff, *others]:
            assert c.get(path).status_code == 403, path
        assert manager.get(path).status_code == 200, path
        assert admin.get(path).status_code == 200, path
    assert manager.get("/api/activity/nothing").status_code == 404
    page = anon.get("/activity", follow_redirects=False)
    assert (page.status_code, page.headers["location"]) == (302, "/login?next=/activity")
    assert staff.get("/activity", follow_redirects=False).headers["location"] == "/"
    assert others[0].get("/activity", follow_redirects=False).headers["location"] == "/"
    r = manager.get("/activity")
    assert r.status_code == 200 and 'id="tiles"' in r.text


def test_a_floor_pin_session_of_a_manager_is_refused(admin, db):
    """Badge / PIN sign-ins are for floor work only, whatever the role."""
    from tests import test_floor_signin as fs
    phone = fs.new_phone("Phone 1")
    u = make_user(db, "floormgr", role="MANAGER")
    assert fs.by_pin(phone, u.id, fs.make_pin(admin, u.id)).status_code == 200
    for path in API:
        assert phone.get(path).status_code == 403, path
    assert phone.get("/activity", follow_redirects=False).status_code == 302


# ================================================================================================ California days
def test_presets_are_california_calendar_days():
    today = date(2026, 12, 26)
    assert activity.resolve_dates("today", today)[1:] == (today, today)
    assert activity.resolve_dates("yesterday", today)[1:] == (date(2026, 12, 25), date(2026, 12, 25))
    assert activity.resolve_dates("7d", today)[1:] == (date(2026, 12, 20), today)
    assert activity.resolve_dates("range", today, "2026-01-01", "2026-01-31")[1:] == (date(2026, 1, 1),
                                                                                       date(2026, 1, 31))
    for bad in (("week", None, None), ("range", "2026-02-01", "2026-01-01"), ("range", "2026-01-01", None),
                ("range", "2025-01-01", "2026-01-02"), ("range", "1/1/2026", "2026-01-02")):
        with pytest.raises(HTTPException):
            activity.resolve_dates(bad[0], today, bad[1], bad[2])


def test_today_is_the_california_date_of_the_database_clock(manager, db):
    la_today = db.execute(text("SELECT (now() AT TIME ZONE 'America/Los_Angeles')::date")).scalar()
    f = get(manager, "/api/activity/summary")["filters"]
    assert (f["from"], f["to"], f["preset"], f["time_zone"]) == (la_today.isoformat(), la_today.isoformat(), "today",
                                                                 "America/Los_Angeles")
    y = get(manager, "/api/activity/summary", preset="yesterday")["filters"]
    assert y["from"] == (la_today - timedelta(days=1)).isoformat()
    assert manager.get("/api/activity/summary", params=rng("2026-02-01", "2026-01-01")).status_code == 400


def test_day_boundaries_around_california_midnight(manager, db):
    """26 Dec 2026 in California = 08:00 UTC on the 26th up to 08:00 UTC on the 27th (winter, UTC-8)."""
    a = item(db, "BOUND")
    for at in (datetime(2026, 12, 26, 7, 59, 59), datetime(2026, 12, 26, 8, 0, 0),
               datetime(2026, 12, 27, 7, 59, 59), datetime(2026, 12, 27, 8, 0, 0)):
        move(db, a, 1, at)
    rows = get(manager, "/api/activity/movements", **rng("2026-12-26"))["rows"]
    assert ats(rows) == ["2026-12-26 23:59:59", "2026-12-26 00:00:00"]
    assert ats(get(manager, "/api/activity/movements", **rng("2026-12-25"))["rows"]) == ["2026-12-25 23:59:59"]
    assert ats(get(manager, "/api/activity/movements", **rng("2026-12-27"))["rows"]) == ["2026-12-27 00:00:00"]
    assert get(manager, "/api/activity/movements", **rng("2026-12-25", "2026-12-27"))["total"] == 4


def test_summer_time_day_is_23_hours_and_boxes_use_the_same_days(manager, db, spots):
    """8 Mar 2026 (clocks go forward): 08:00 UTC on the 8th up to 07:00 UTC on the 9th. box_events are timestamptz."""
    a = item(db, "DST")
    for at in (datetime(2026, 3, 8, 7, 59, 59), datetime(2026, 3, 8, 8, 0), datetime(2026, 3, 9, 6, 59, 59),
               datetime(2026, 3, 9, 7, 0)):
        move(db, a, 1, at)
    assert ats(get(manager, "/api/activity/movements", **rng("2026-03-08"))["rows"]) == ["2026-03-08 23:59:59",
                                                                                       "2026-03-08 00:00:00"]
    uid = make_user(db, "boxer").id
    b = Box(code="LPN10000001", number=10000001, source="SHELF", state="IN_STOCK", location_id=spots[HERE],
            created_by=uid)
    db.add(b)
    db.commit()
    for at in (datetime(2026, 3, 8, 7, 59, 59, tzinfo=UTC), datetime(2026, 3, 9, 6, 59, 59, tzinfo=UTC),
               datetime(2026, 3, 9, 7, 0, tzinfo=UTC)):
        db.add(BoxEvent(box_id=b.id, event="COUNTED", to_location_id=spots[HERE], created_by=uid, created_at=at))
    db.commit()
    rows = get(manager, "/api/activity/boxes", **rng("2026-03-08"))["rows"]
    assert [(r["at"], r["event"], r["to"]) for r in rows] == [("2026-03-08 23:59:59", "Counted", HERE)]


# ================================================================================================ filters
def test_filters_user_spot_row_style_and_device(manager, db, spots):
    ann, bob = make_user(db, "ann", full_name="Ann A"), make_user(db, "bob", full_name="Bob B")
    extra = Location(code="R31-S1-L1", location_type="STORAGE", area="SHELF", row_no=31, section_no=1, level_no=1,
                     created_by=ann.id)
    db.add(extra)
    db.commit()
    here, ground, r31 = (item(db, "VDAW-045", location_id=spots[HERE]), item(db, "VDSW-100", location_id=spots[OTHER]),
                         item(db, "VDAW-999", location_id=extra.id))
    t0 = datetime(2025, 6, 2, 17, 0)                       # 10:00 in California (summer)
    move(db, here, 5, t0, "Ann A")
    move(db, ground, -2, t0 + timedelta(minutes=1), "Ann A")
    move(db, r31, 7, t0 + timedelta(minutes=2), "Bob B")
    phone = FloorDevice(name="line1-zebra", token_hash="ab" * 32, created_by=ann.id)
    db.add(phone)
    db.commit()
    s = datetime(2025, 6, 2, 16, 55, tzinfo=UTC)
    db.add(UserSession(user_id=ann.id, kind="FLOOR", method="PIN", floor_device_id=phone.id, token_hash="cd" * 32,
                       created_at=s, last_seen_at=s + timedelta(minutes=10), expires_at=s + timedelta(hours=1),
                       device="Android · Chrome"))
    db.add(UserSession(user_id=bob.id, kind="OFFICE", method="PASSWORD", token_hash="ef" * 32, created_at=s,
                       last_seen_at=s + timedelta(minutes=10), expires_at=s + timedelta(days=1),
                       device="Windows PC · Edge"))
    db.add(UserSession(user_id=bob.id, kind="OFFICE", method="PASSWORD", token_hash="01" * 32, created_at=s,
                       last_seen_at=s + timedelta(minutes=10), expires_at=s + timedelta(days=1), device="iPhone · Safari"))
    db.commit()
    move(db, here, 1, t0 + timedelta(hours=3), "Ann A")    # no sign-in open then: no device

    def styles(**f):
        return [r["style"] for r in get(manager, "/api/activity/movements", **rng("2025-06-02", **f))["rows"]]
    assert styles() == ["VDAW-045", "VDAW-999", "VDSW-100", "VDAW-045"]
    assert styles(user=ann.id) == ["VDAW-045", "VDSW-100", "VDAW-045"]
    assert styles(user=bob.id) == ["VDAW-999"]
    assert styles(spot="R3") == ["VDAW-045", "VDSW-100", "VDAW-045"]          # R3-S5-L2 and R3-GF-L1, not R31
    assert styles(spot="r3-s5-l2") == ["VDAW-045", "VDAW-045"]
    assert styles(spot="R31") == ["VDAW-999"]
    assert styles(style="vdaw") == ["VDAW-045", "VDAW-999", "VDAW-045"]
    assert styles(style="VDAW-045") == ["VDAW-045", "VDAW-045"]
    assert styles(style="%") == []                                            # a literal %, not a wildcard
    assert styles(device="line1-zebra") == ["VDSW-100", "VDAW-045"]
    assert styles(device=activity.AMBIGUOUS) == ["VDAW-999"]
    assert styles(user=ann.id, spot="R3-GF-L1", device="line1-zebra") == ["VDSW-100"]
    rows = get(manager, "/api/activity/movements", **rng("2025-06-02"))["rows"]
    assert [r["device"] for r in rows] == [None, activity.AMBIGUOUS, "line1-zebra", "line1-zebra"]
    opts = get(manager, "/api/activity/summary", **rng("2025-06-02"))["options"]
    assert {"line1-zebra", "Windows PC · Edge", "iPhone · Safari", activity.AMBIGUOUS} <= set(opts["devices"])
    assert {"Ann A", "Bob B"} <= {u["name"] for u in opts["users"]}
    for bad in ({"spot": "R3%"}, {"spot": "R3'--"}, {"user": "x"}, {"user": "999999"}):
        assert manager.get("/api/activity/movements", params=rng("2025-06-02", **bad)).status_code == 400


def test_part1_allbirds_rows_are_included_read_only(manager, db):
    a = item(db, "TB1WJBK", part="PART_1")
    move(db, a, -3, datetime(2025, 6, 2, 18, 0), "Picker", "QR_PICK")
    before = tables(db)
    rows = get(manager, "/api/activity/movements", **rng("2025-06-02"))["rows"]
    assert [(r["style"], r["part"], r["spot"], r["qty"], r["type"]) for r in rows] == [
        ("TB1WJBK", "PART_1", "L3-S5-L2", -3, "QR_PICK")]
    assert get(manager, "/api/activity/summary", **rng("2025-06-02"))["tiles"]["taken_out"]["other_stock_out"] == 3
    assert tables(db) == before


def test_spot_changes_section(manager, db):
    uid = make_user(db, "spotter", full_name="Spot Person").id
    loc = Location(code="R93-S1-L1", location_type="STORAGE", area="SHELF", row_no=93, section_no=1, level_no=1,
                   created_by=uid)
    db.add(loc)
    db.commit()
    t = datetime(2025, 6, 2, 18, 0, tzinfo=UTC)
    for i, action in enumerate(("CREATE", "DEACTIVATE", "REACTIVATE")):
        db.add(LocationChange(location_id=loc.id, action=action, source=f"test {action}", changed_by=uid,
                              changed_at=t + timedelta(minutes=i)))
    db.commit()
    r = get(manager, "/api/activity/spots", **rng("2025-06-02"))
    assert [(x["action"], x["spot"], x["who"], x["reason"], x["at"]) for x in r["rows"]] == [
        ("Switched on", "R93-S1-L1", "Spot Person", "test REACTIVATE", "2025-06-02 11:02:00"),
        ("Switched off", "R93-S1-L1", "Spot Person", "test DEACTIVATE", "2025-06-02 11:01:00"),
        ("Added", "R93-S1-L1", "Spot Person", "test CREATE", "2025-06-02 11:00:00")]
    assert r["totals"] == {"Added": 1, "Switched off": 1, "Switched on": 1}
    tiles = get(manager, "/api/activity/summary", **rng("2025-06-02"))["tiles"]["spots"]
    assert tiles == {"added": 1, "switched_off": 1, "switched_on": 1}
    assert get(manager, "/api/activity/spots", **rng("2025-06-02", spot="R93"))["total"] == 3
    assert get(manager, "/api/activity/spots", **rng("2025-06-02", spot="R9"))["total"] == 0
    assert get(manager, "/api/activity/spots", **rng("2025-06-02", style="VDA"))["total"] == 0   # no style


# ================================================================================================ real floor work
@pytest.fixture
def floor_day(staff, manager, db, spots):
    """A day of floor work through the real endpoints: fill, map, take out, move, recount (with a review flag)."""
    codes = ft.blanks(manager, 4)
    ft.filled(staff, codes[0], ("VDAW-045", "PINK", "M", 6), ("VDAW-045", "PINK", "L", 4))
    ft.filled(staff, codes[1], ("VDAW-045", "PINK", "M", 6))
    ft.filled(staff, codes[2], ("VDSW-100", "BLUE", "S", 12))
    assert ft.map_apply(staff, HERE, codes[:3]).status_code == 200
    r = f4.take_apply(staff, f4.take(staff, [codes[1]], "DAMAGED", ""))
    assert r.status_code == 200, r.text
    r = f4.take_apply(staff, f4.take(staff, [codes[0]], "PICKED", "SO-9"))
    assert r.status_code == 200, r.text
    r = staff.post("/api/floor/move/preview", json={"code": OTHER, "boxes": [codes[2]]})
    assert r.status_code == 200, r.text
    r = staff.post("/api/floor/move/apply", json={"code": OTHER, "boxes": [codes[2]], "plan_hash": r.json()["plan_hash"]})
    assert r.status_code == 200, r.text
    db.expire_all()
    row = db.query(InventoryItem).filter(InventoryItem.location_id == spots[OTHER], InventoryItem.is_active).one()
    r = f4.rc_apply(staff, f4.rc_body(OTHER, [(row.id, 0)], boxes=[]))   # box not scanned -> missing, 12 pcs off
    assert r.status_code == 200, r.text
    return codes


def la_range(db):
    d = db.execute(text("SELECT (now() AT TIME ZONE 'America/Los_Angeles')::date")).scalar()
    return rng((d - timedelta(days=1)).isoformat(), (d + timedelta(days=1)).isoformat())


def test_totals_match_the_movements_table_exactly(manager, db, floor_day):
    f = la_range(db)
    r = get(manager, "/api/activity/movements", size=200, **f)
    db.expire_all()
    allm = db.query(StockMovement).all()
    assert r["total"] == len(allm) == len(r["rows"]) > 0
    t = r["totals"]
    assert t["all"] == {"movements": len(allm), "pcs_in": sum(m.change_amount for m in allm if m.change_amount > 0),
                        "pcs_out": -sum(m.change_amount for m in allm if m.change_amount < 0),
                        "net": sum(m.change_amount for m in allm)}
    by_type = {}
    for m in allm:
        g = by_type.setdefault(m.movement_type, [0, 0, 0])
        g[0] += 1
        g[1 if m.change_amount > 0 else 2] += abs(m.change_amount)
    assert {g["key"]: [g["movements"], g["pcs_in"], g["pcs_out"]] for g in t["by_type"]} == by_type
    by_style = {}
    for m in allm:
        by_style[m.style] = by_style.get(m.style, 0) + m.change_amount
    assert {g["key"]: g["net"] for g in t["by_style"]} == by_style
    assert sum(g["movements"] for g in t["by_spot"]) == len(allm)
    assert sorted(x["qty"] for x in r["rows"]) == sorted(m.change_amount for m in allm)
    assert all(x["who"] == ft.STAFF_NAME for x in r["rows"])
    # paging: two pages together are the first rows of the full list, newest first, nothing twice
    p1 = get(manager, "/api/activity/movements", size=3, page=1, **f)["rows"]
    p2 = get(manager, "/api/activity/movements", size=3, page=2, **f)["rows"]
    every = get(manager, "/api/activity/movements", size=200, **f)["rows"]
    assert p1 + p2 == every[:6]
    assert ats(every) == sorted(ats(every), reverse=True)


def test_summary_tiles_for_a_day_of_floor_work(manager, db, floor_day):
    tiles = get(manager, "/api/activity/summary", **la_range(db))["tiles"]
    assert tiles["blank_labels"] == {"printed": 0, "reprinted": 0}
    assert tiles["filled"] == {"events": 3, "boxes": 3, "pcs": 28}
    assert tiles["mapped"] == {"events": 3, "boxes": 3, "pcs": 28}
    assert tiles["taken_out"]["by_reason"] == {"Picked for order": 10, "Damaged": 6, "Return to vendor": 0,
                                               "Correction": 0}
    assert (tiles["taken_out"]["pcs"], tiles["taken_out"]["boxes_emptied"]) == (16, 2)
    assert tiles["moved"] == {"events": 1, "boxes": 1, "pcs": 12}
    assert tiles["recounts"] == {"count": 1, "difference_pcs": 12, "boxes_missing": 1, "boxes_found": 0}
    assert tiles["review_flags"] == {"opened": 1, "reviewed": 0}
    db.expire_all()
    taken = -sum(m.change_amount for m in db.query(StockMovement).filter(StockMovement.movement_type == "STOCK_OUT"))
    assert taken == tiles["taken_out"]["pcs"]


def test_boxes_section_shows_contents_reason_and_order(manager, db, floor_day):
    codes = floor_day
    r = get(manager, "/api/activity/boxes", size=200, **la_range(db))
    by = {(x["box"], x["code"]): x for x in r["rows"]}
    filled = by[(codes[0], "FILLED")]
    assert (filled["event"], filled["pcs"], filled["contents"]) == ("Filled", 10,
                                                                    "VDAW-045 PINK M x 6, VDAW-045 PINK L x 4")
    assert (by[(codes[0], "MAPPED")]["to"], by[(codes[0], "MAPPED")]["pcs"]) == (HERE, 10)
    out = by[(codes[0], "EMPTIED")]
    assert (out["event"], out["pcs"], out["reason"], out["order"], out["from"]) == ("Taken out (whole box)", 10,
                                                                                   "Picked for order", "SO-9", HERE)
    dmg = by[(codes[1], "EMPTIED")]
    assert (dmg["reason"], dmg["order"], dmg["pcs"]) == ("Damaged", None, 6)
    mv = by[(codes[2], "MOVED")]
    assert (mv["from"], mv["to"], mv["pcs"]) == (HERE, OTHER, 12)
    assert by[(codes[2], "MISSING")]["to"] == OTHER
    assert all(x["who"] == ft.STAFF_NAME for x in r["rows"] if x["code"] != "BLANK_CREATED")
    assert r["totals"]["Filled"] == {"events": 3, "boxes": 3, "pcs": 28}
    assert r["total"] == len(r["rows"])
    vdsw = get(manager, "/api/activity/boxes", size=200, style="VDSW", **la_range(db))["rows"]
    assert {x["box"] for x in vdsw} == {codes[2]}
    rows = get(manager, "/api/activity/boxes", size=200, spot=OTHER, **la_range(db))["rows"]
    assert {(x["box"], x["code"]) for x in rows} == {(codes[2], "MOVED"), (codes[2], "MISSING")}


def test_people_section(manager, db, floor_day):
    r = get(manager, "/api/activity/people", **la_range(db))
    rows = {x["who"]: x for x in r["rows"]}
    db.expire_all()
    mine = db.query(StockMovement).filter(StockMovement.staff_name == ft.STAFF_NAME).all()
    staff = rows[ft.STAFF_NAME]
    assert staff["movements"] == len(mine)
    assert staff["pcs_moved"] == -sum(m.change_amount for m in mine if m.movement_type == "MOVE_OUT")
    assert staff["pcs_in"] == sum(m.change_amount for m in mine if m.change_amount > 0 and m.movement_type != "MOVE_IN")
    assert staff["pcs_out"] == -sum(m.change_amount for m in mine
                                    if m.change_amount < 0 and m.movement_type != "MOVE_OUT")
    assert staff["flags"] == 1 and staff["box_events"] > 0
    assert staff["devices"] == ["Unknown device"]           # the test client's office login (no browser name)
    mgr = rows["Mgrtest Person"]                            # made the blank labels
    assert (mgr["box_events"], mgr["movements"]) == (4, 0)
    assert r["totals"]["actions"] == sum(x["actions"] for x in r["rows"])
    assert r["totals"]["people"] == r["total"] == len(r["rows"])


def test_review_flag_reviewed_counts_on_the_reviewers_day(manager, db, floor_day):
    flag = db.query(ReviewFlag).one()
    assert manager.post(f"/api/review-flags/{flag.id}/reviewed", json={"note": "ok"}).status_code == 200
    tiles = get(manager, "/api/activity/summary", **la_range(db))["tiles"]
    assert tiles["review_flags"] == {"opened": 1, "reviewed": 1}
    people = {x["who"]: x for x in get(manager, "/api/activity/people", **la_range(db))["rows"]}
    assert people["Mgrtest Person"]["flags"] == 1


# ================================================================================================ download + read-only
def test_xlsx_has_the_sheets_and_the_same_numbers(manager, db, floor_day):
    r = manager.get("/api/activity.xlsx", params=la_range(db))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml")
    assert r.headers["content-disposition"].startswith('attachment; filename="activity_')
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Summary", "Spots", "Boxes", "Movements", "People"]
    summary = {row[0]: row[1] for row in wb["Summary"].iter_rows(values_only=True) if row and row[0]}
    assert (summary["Boxes filled"], summary["Pcs filled"], summary["Pcs taken out (total)"]) == (3, 28, 16)
    assert summary["Time zone"] == "America/Los_Angeles"
    db.expire_all()
    n = db.query(StockMovement).count()
    mrows = list(wb["Movements"].iter_rows(values_only=True))
    assert mrows[0][:3] == ("When (PT)", "Type", "Spot")
    data = mrows[1:1 + n]
    assert len(data) == n and all(isinstance(x[7], int) for x in data)
    assert sum(x[7] for x in data) == sum(m.change_amount for m in db.query(StockMovement))
    assert ("All movements", "Movements", "Pcs in", "Pcs out", "Net") in [r[:5] for r in mrows]
    people = list(wb["People"].iter_rows(values_only=True))
    assert people[0][0] == "Who" and any(p and p[0] == ft.STAFF_NAME for p in people)
    boxes = list(wb["Boxes"].iter_rows(values_only=True))
    assert any(b and b[1] == "Taken out (whole box)" and b[9] == "Picked for order" and b[10] == "SO-9" for b in boxes)
    assert manager.get("/api/activity.xlsx", params={**la_range(db), "user": "999999"}).status_code == 400
    styl = load_workbook(io.BytesIO(manager.get("/api/activity.xlsx", params={**la_range(db), "style": "VDSW"}).content))
    srows = []
    for x in styl["Movements"].iter_rows(min_row=2, values_only=True):
        if not x or x[0] is None:
            break
        srows.append(x)
    assert srows and all(x[4].startswith("VDSW") for x in srows)


def test_the_report_changes_nothing(manager, db, floor_day):
    before = tables(db)
    f = la_range(db)
    for path in API:
        assert manager.get(path, params=f).status_code == 200
    for section in activity.SECTIONS:
        assert manager.get(f"/api/activity/{section}", params={**f, "page": 3}).status_code == 200
    assert tables(db) == before
    src = open(activity.__file__, encoding="utf-8").read().upper()
    for word in ("INSERT ", "UPDATE ", "DELETE ", "TRUNCATE", "DB.ADD", "COMMIT", "ALTER "):
        assert word not in src, word


def test_empty_period_has_zero_tiles(manager):
    t = get(manager, "/api/activity/summary", **rng("2001-01-01"))["tiles"]
    assert t["filled"] == {"events": 0, "boxes": 0, "pcs": 0}
    assert t["taken_out"]["pcs"] == 0 and t["recounts"]["count"] == 0
    for section in activity.SECTIONS:
        assert get(manager, f"/api/activity/{section}", **rng("2001-01-01"))["rows"] == []


def test_dashboard_links_to_activity_for_supervisors():
    html = open("app/static/index.html", encoding="utf-8").read()
    i = html.index('id="headerActivityBtn"')
    tag = html[html.rindex("<a", 0, i):html.index(">", i)]
    assert 'href="/activity"' in tag and "supervisor-control" in tag and "hidden" in tag
    assert html.index('title="Stock Movement Audit Trail"') < i            # next to Audit


@pytest.mark.skipif(not __import__("shutil").which("node"), reason="node is not installed")
def test_activity_page_helpers_js():
    import subprocess

    from tests.conftest import ROOT
    r = subprocess.run(["node", "--test", "tests/js/activity.test.js"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
