"""Floor app F5: set-up phones, badges, PINs, sessions (app/sessions.py, app/floor_auth.py, app/sessions_api.py)."""
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import sessions
from app.auth import require_admin, require_supervisor
from app.badge_labels import build_badges_pdf, layout
from app.floor_auth import DEVICE_COOKIE_NAME, EASY_PINS, new_badge_code, new_pin
from app.label_sheets import AVERY_6240
from app.main import app
from app.models import (FloorDevice, InventoryItem, SignInFailure, StockMovement, UserSession, WarehouseUser, WorkerBadge,
                        WorkerPin)
from tests import label_pdf_reader as reader
from tests.conftest import PASSWORD, make_user, sub_path_params

COOKIE = sessions.SESSION_COOKIE_NAME


@pytest.fixture
def clock(monkeypatch):
    """Move the app's clock: clock(minutes=31)."""
    offset = [timedelta()]
    monkeypatch.setattr(sessions, "now", lambda: datetime.now(timezone.utc) + offset[0])

    def forward(**kw):
        offset[0] += timedelta(**kw)
    return forward


@pytest.fixture
def phone(admin):
    return new_phone("Phone 1")


def new_phone(name):
    c = TestClient(app)
    r = c.post("/api/floor/device/setup", json={"username": "admintest", "password": PASSWORD, "name": name})
    assert r.status_code == 200, r.text
    return c


def make_badge(admin, uid, monkeypatch=None, **kw):
    """Print a badge through the API; the code exists only on the label, so it is captured from the generator."""
    import app.floor_auth as fa
    codes, real = [], fa.new_badge_code
    fa.new_badge_code = lambda: codes.append(real()) or codes[-1]
    try:
        r = admin.post("/api/admin/badges.pdf", json={"user_ids": [uid], **kw})
    finally:
        fa.new_badge_code = real
    assert r.status_code == 200, r.text
    return codes[0]


def make_pin(admin, uid):
    r = admin.post(f"/api/admin/users/{uid}/pin/reset")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store", r.text
    return r.json()["pin"]


def wrong(pin):
    return "0000" if pin != "0000" else "1111"


def by_badge(c, code):
    return c.post("/api/floor/sign-in/badge", json={"code": code})


def by_pin(c, uid, pin):
    return c.post("/api/floor/sign-in/pin", json={"user_id": uid, "pin": pin})


def reasons(db):
    db.expire_all()
    return [(f.method, f.reason) for f in db.query(SignInFailure).order_by(SignInFailure.id)]


def ends(db, uid):
    db.expire_all()
    return [s.end_reason for s in db.query(UserSession).filter_by(user_id=uid).order_by(UserSession.id)]


def alive(c):
    return c.get("/api/auth/me").status_code == 200


def login(username):
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


# ------------------------------------------------------------------------------------------------- sessions
def test_two_devices_logout_ends_only_one(db):
    u = make_user(db, "ana")
    a, b = login("ana"), login("ana")
    assert alive(a) and alive(b)
    assert a.post("/api/auth/logout").status_code == 200
    assert not alive(a) and alive(b)
    assert ends(db, u.id) == ["LOGOUT", None]


def test_only_the_hash_of_the_token_is_stored_and_the_old_token_is_dead(db):
    u = make_user(db, "ana")
    db.execute(text("UPDATE warehouse_users SET session_token = 'old-token'"))
    db.commit()
    old = TestClient(app, cookies={COOKIE: "old-token"})
    assert not alive(old)                                           # everyone logs in once after the deploy
    c = login("ana")
    token = c.cookies[COOKIE]
    row = db.query(UserSession).filter_by(user_id=u.id).one()
    assert row.token_hash == sessions.hash_token(token) != token
    assert not alive(TestClient(app, cookies={COOKIE: row.token_hash}))
    db.expire_all()
    assert db.get(WarehouseUser, u.id).session_token is None


def test_office_session_ends_after_14_days_on_the_server(db, clock):
    make_user(db, "ana")
    c = login("ana")
    clock(days=13, hours=23)
    assert alive(c)
    clock(hours=2)                                                  # activity does not extend an office login
    assert not alive(c)


def test_a_new_login_in_the_same_browser_replaces_the_session(db):
    a, b = make_user(db, "ana"), make_user(db, "bo")
    c = login("ana")
    assert c.post("/api/auth/login", json={"username": "bo", "password": PASSWORD}).status_code == 200
    assert c.get("/api/auth/me").json()["user"]["username"] == "bo"
    assert ends(db, a.id) == ["SWITCHED"] and ends(db, b.id) == [None]


def test_cookie_flags_and_client_info(db):
    make_user(db, "ana")
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": "ana", "password": PASSWORD}, headers={
        "X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.7, 10.0.0.1",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/130.0 Safari/537.36"})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    row = db.query(UserSession).one()
    assert (row.ip, row.device) == ("203.0.113.7", "Windows PC · Chrome")
    r = c.post("/api/auth/login", json={"username": "ana", "password": PASSWORD}, headers={"X-Forwarded-For": "<script>"})
    assert r.status_code == 200 and "secure" not in r.headers["set-cookie"].lower()    # local http keeps working


def test_failed_office_logins_are_recorded_without_what_was_typed(db):
    make_user(db, "ana")
    make_user(db, "new", approved=0)
    make_user(db, "gone", approved=-1)
    c = TestClient(app)
    for name, pw, status in (("ana", "Typed-Secret-1", 401), ("nobody", "Typed-Secret-1", 401), ("new", PASSWORD, 403),
                             ("gone", PASSWORD, 403)):
        assert c.post("/api/auth/login", json={"username": name, "password": pw}).status_code == status
    assert reasons(db) == [("PASSWORD", r) for r in ("WRONG_PASSWORD", "UNKNOWN_USER", "NOT_APPROVED", "NOT_APPROVED")]
    rows = str(db.execute(text("SELECT * FROM sign_in_failures")).fetchall())
    assert "Typed-Secret-1" not in rows and "nobody" not in rows
    assert db.query(UserSession).count() == 0


# ------------------------------------------------------------------------------------------------- phones
def test_a_phone_that_is_not_set_up_gets_nothing(anon, admin, db):
    u = make_user(db, "ana")
    code, pin = make_badge(admin, u.id), make_pin(admin, u.id)
    assert anon.get("/api/floor/sign-in/options").json() == {"device": None, "workers": []}
    assert by_badge(anon, code).status_code == 403 and by_pin(anon, u.id, pin).status_code == 403
    for _ in range(6):
        by_pin(anon, u.id, wrong(pin))                              # nobody outside can lock a worker out
    assert db.query(WorkerPin).one().failed_count == 0
    fake = TestClient(app, cookies={DEVICE_COOKIE_NAME: "made-up"})
    assert by_badge(fake, code).status_code == 403


def test_only_an_admin_sets_a_phone_up_and_no_office_session_is_made(admin, manager, db):
    c = TestClient(app)

    def setup(username, password=PASSWORD, name="Phone 1"):
        return c.post("/api/floor/device/setup", json={"username": username, "password": password, "name": name})
    assert setup("mgrtest").status_code == 403
    assert setup("admintest", "wrong").status_code == 401
    assert setup("nobody").status_code == 401
    assert setup("admintest", name="   ").status_code == 400
    assert reasons(db) == [("DEVICE_SETUP", r) for r in ("NOT_ALLOWED", "WRONG_PASSWORD", "UNKNOWN_USER")]
    assert db.query(FloorDevice).count() == 0
    r = setup("admintest", name="  Phone   1 ")
    assert r.status_code == 200 and r.json()["device"] == {"name": "Phone 1"}
    assert COOKIE not in c.cookies and not alive(c)                 # the phone is not logged in as the admin
    row = db.query(FloorDevice).one()
    assert row.token_hash == sessions.hash_token(c.cookies[DEVICE_COOKIE_NAME])
    assert setup("admintest", name="Phone 2").status_code == 409    # already set up
    other = TestClient(app).post("/api/floor/device/setup",
                                 json={"username": "admintest", "password": PASSWORD, "name": "phone 1"})
    assert other.status_code == 409 and "already a phone" in other.json()["detail"]


def test_removing_a_phone_signs_everybody_out_on_it(admin, phone, db):
    u = make_user(db, "ana")
    code = make_badge(admin, u.id)
    second = new_phone("Phone 2")
    assert by_badge(phone, code).status_code == 200 and by_badge(second, code).status_code == 200
    pid = db.query(FloorDevice).filter_by(name="Phone 1").one().id
    assert admin.post(f"/api/admin/floor-devices/{pid}/remove", json={"reason": " "}).status_code == 400
    r = admin.post(f"/api/admin/floor-devices/{pid}/remove", json={"reason": "lost"})
    assert r.status_code == 200 and r.json()["signed_out"] == 1
    assert not alive(phone) and alive(second)
    assert by_badge(phone, code).status_code == 403
    assert phone.get("/api/floor/sign-in/options").json()["device"] is None
    assert admin.post(f"/api/admin/floor-devices/{pid}/remove", json={"reason": "again"}).status_code == 409
    assert admin.post("/api/admin/floor-devices/999/remove", json={"reason": "x"}).status_code == 404


def test_name_list_shows_only_floor_workers_with_a_pin(admin, phone, db):
    a = make_user(db, "ana", full_name="Ana Lee")
    b = make_user(db, "ana2", full_name="Ana Lee")
    make_user(db, "nopin")
    gone = make_user(db, "gone")
    for u in (a, b, gone):
        make_pin(admin, u.id)
    admin.post(f"/api/admin/users/{gone.id}/status", json={"is_approved": -1})
    lead = make_user(db, "lead", role="PART_1_LEAD")
    r = admin.post(f"/api/admin/users/{lead.id}/pin/reset")
    assert r.status_code == 409 and "cannot use the floor app" in r.json()["detail"]
    data = phone.get("/api/floor/sign-in/options")
    assert data.headers["cache-control"] == "no-store"
    assert data.json() == {"device": {"name": "Phone 1"},
                           "workers": [{"id": a.id, "name": "Ana Lee (@ana)"}, {"id": b.id, "name": "Ana Lee (@ana2)"}]}


# ------------------------------------------------------------------------------------------------- badges
def test_badge_signs_in_and_every_action_carries_the_workers_name(admin, phone, db):
    u = make_user(db, "ana", full_name="Ana Lee")
    code = make_badge(admin, u.id)
    r = by_badge(phone, f"  {code.lower()} ")
    assert r.status_code == 200, r.text
    assert r.json()["user"]["name"] == "Ana Lee" and r.json()["idle_minutes"] == 30
    me = phone.get("/api/auth/me").json()
    assert (me["user"]["username"], me["session_kind"], me["idle_minutes"]) == ("ana", "FLOOR", 30)
    s = db.query(UserSession).filter_by(user_id=u.id).one()
    assert (s.kind, s.method) == ("FLOOR", "BADGE") and s.badge_id and s.floor_device_id

    # a real floor flow (Add box + Map) under the badge session: recorded under the worker's name
    loc = db.execute(text("INSERT INTO locations (code, location_type, area, row_no, section_no, level_no, created_by) "
                          "VALUES ('R91-S1-L1', 'STORAGE', 'SHELF', 91, 1, 1, :u) RETURNING code"), {"u": u.id}).scalar()
    db.commit()
    r = admin.post("/api/boxes/blank", json={"count": 1})
    assert r.status_code == 200, r.text
    box = db.execute(text("SELECT code FROM boxes")).scalar()
    lines = [{"style": "VDX-1", "color": "BLACK", "size": "M", "qty": 6}]
    assert phone.post("/api/floor/add-box", json={"codes": [box], "lines": lines}).status_code == 200
    p = phone.post("/api/floor/map/preview", json={"code": loc, "boxes": [box]}).json()
    r = phone.post("/api/floor/map/apply", json={"code": loc, "boxes": [box], "plan_hash": p["plan_hash"]})
    assert r.status_code == 200, r.text
    db.expire_all()
    m = db.query(StockMovement).one()
    assert m.staff_name == "Ana Lee" and m.change_amount == 6
    who = db.execute(text("SELECT DISTINCT created_by FROM box_events WHERE event IN ('FILLED', 'MAPPED')")).fetchall()
    assert who == [(u.id,)]


def test_badge_code_is_random_and_only_its_hash_is_stored(admin, db):
    codes = {new_badge_code() for _ in range(300)}
    assert len(codes) == 300 and all(re.fullmatch(r"W\d{20}", c) for c in codes)
    u = make_user(db, "ana")
    code = make_badge(admin, u.id)
    row = db.query(WorkerBadge).one()
    assert row.code_hash == sessions.hash_token(code)
    assert code not in str(db.execute(text("SELECT * FROM worker_badges")).fetchall())
    r = admin.get("/api/admin/floor-access")
    assert code not in r.text and row.code_hash not in r.text


def test_reprint_makes_a_new_badge_and_kills_the_old_one(admin, phone, db):
    u = make_user(db, "ana", full_name="Ana Lee")
    old = make_badge(admin, u.id)
    assert by_badge(phone, old).status_code == 200
    r = admin.post("/api/admin/badges.pdf", json={"user_ids": [u.id]})
    assert r.status_code == 409 and "Ana Lee" in r.json()["detail"] and alive(phone)       # must be said explicitly
    new = make_badge(admin, u.id, replace=True, reason="worn")
    assert new != old and not alive(phone)
    r = by_badge(phone, old)
    assert r.status_code == 401 and "no longer works" in r.json()["detail"]
    assert by_badge(phone, new).status_code == 200
    db.expire_all()
    first = db.query(WorkerBadge).order_by(WorkerBadge.id).first()
    assert first.end_reason == "Reprinted: worn" and first.ended_by and ends(db, u.id) == ["BADGE_ENDED", None]
    assert reasons(db) == [("BADGE", "BADGE_ENDED")]


def test_revoked_unknown_and_malformed_badges(admin, phone, db):
    u = make_user(db, "ana")
    code, pin = make_badge(admin, u.id), make_pin(admin, u.id)
    office = login("ana")
    assert by_badge(phone, code).status_code == 200
    assert admin.post(f"/api/admin/users/{u.id}/badge/revoke", json={}).status_code == 400
    assert admin.post(f"/api/admin/users/{u.id}/badge/revoke", json={"reason": "lost"}).status_code == 200
    assert not alive(phone) and alive(office)                       # only what the badge opened
    assert by_badge(phone, code).status_code == 401
    assert admin.post(f"/api/admin/users/{u.id}/badge/revoke", json={"reason": "lost"}).status_code == 409
    r = by_badge(phone, "W" + "9" * 20)
    assert r.status_code == 401 and "9999" not in r.text
    assert by_badge(phone, "LPN10000001").status_code == 400
    assert by_pin(phone, u.id, pin).status_code == 200              # the PIN is separate
    assert reasons(db) == [("BADGE", "BADGE_ENDED"), ("BADGE", "UNKNOWN_BADGE")]


def test_badge_of_a_worker_who_became_a_lead_is_refused(admin, phone, db):
    u = make_user(db, "ana")
    code, pin = make_badge(admin, u.id), make_pin(admin, u.id)
    db.execute(text("UPDATE warehouse_users SET role = 'PART_2_LEAD' WHERE id = :i"), {"i": u.id})
    db.commit()
    assert by_badge(phone, code).status_code == 403 and by_pin(phone, u.id, pin).status_code == 403
    assert by_pin(phone, 999999, "1234").status_code == 403
    assert reasons(db) == [("BADGE", "NOT_ALLOWED"), ("PIN", "NOT_ALLOWED"), ("PIN", "UNKNOWN_USER")]
    assert admin.post("/api/admin/badges.pdf", json={"user_ids": [u.id], "replace": True}).status_code == 409


# ------------------------------------------------------------------------------------------------- PINs
def test_pin_signs_in_is_hashed_and_shown_once(admin, phone, db):
    u = make_user(db, "ana")
    pin = make_pin(admin, u.id)
    assert re.fullmatch(r"\d{4}", pin) and pin not in EASY_PINS
    assert all(new_pin() not in EASY_PINS for _ in range(200))
    row = db.query(WorkerPin).one()
    assert row.pin_hash != pin and len(row.pin_hash) > 64
    assert "pin" not in {k for w in admin.get("/api/admin/floor-access").json()["workers"] for k in w}
    assert by_pin(phone, u.id, pin).status_code == 200
    s = db.query(UserSession).filter_by(user_id=u.id).one()
    assert (s.kind, s.method, s.badge_id) == ("FLOOR", "PIN", None)
    for bad in ("123", "12345", "12a4", ""):
        assert by_pin(phone, u.id, bad).status_code == 400


def test_five_wrong_pins_lock_for_15_minutes_and_the_badge_still_works(admin, phone, db, clock):
    u = make_user(db, "ana")
    code, pin = make_badge(admin, u.id), make_pin(admin, u.id)
    for left in (4, 3, 2, 1):
        r = by_pin(phone, u.id, wrong(pin))
        assert r.status_code == 401 and f"{left} {'try' if left == 1 else 'tries'} left" in r.json()["detail"]
    assert by_pin(phone, u.id, wrong(pin)).status_code == 423
    r = by_pin(phone, u.id, pin)                                    # even the right PIN
    assert r.status_code == 423 and "15 min" in r.json()["detail"]
    assert admin.get("/api/admin/floor-access").json()["workers"][1]["pin_locked_until"]
    assert by_badge(phone, code).status_code == 200
    clock(minutes=14)
    assert by_pin(phone, u.id, pin).status_code == 423
    clock(minutes=2)
    assert by_pin(phone, u.id, wrong(pin)).status_code == 401       # 5 new tries
    assert by_pin(phone, u.id, pin).status_code == 200
    db.expire_all()
    assert db.query(WorkerPin).one().failed_count == 0
    assert reasons(db).count(("PIN", "WRONG_PIN")) == 6 and reasons(db).count(("PIN", "PIN_LOCKED")) == 2


def test_parallel_guesses_still_get_only_five_tries(admin, phone, db):
    u = make_user(db, "ana")
    pin = make_pin(admin, u.id)
    token = phone.cookies[DEVICE_COOKIE_NAME]

    def guess(_):
        return by_pin(TestClient(app, cookies={DEVICE_COOKIE_NAME: token}), u.id, wrong(pin)).status_code
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(guess, range(16)))
    assert got.count(401) == 4 and got.count(423) == 12
    assert reasons(db).count(("PIN", "WRONG_PIN")) == 5


def test_new_pin_clears_the_lock_and_ends_pin_sessions(admin, phone, db):
    u = make_user(db, "ana")
    pin = make_pin(admin, u.id)
    second = new_phone("Phone 2")
    assert by_pin(second, u.id, pin).status_code == 200
    for _ in range(5):
        by_pin(phone, u.id, wrong(pin))
    new = make_pin(admin, u.id)
    assert not alive(second) and ends(db, u.id) == ["PIN_RESET"]
    if new != pin:
        assert by_pin(phone, u.id, pin).status_code == 401
    assert by_pin(phone, u.id, new).status_code == 200


# ------------------------------------------------------------------------------------------------- floor sessions
def test_floor_session_ends_after_30_minutes_idle_or_12_hours(admin, phone, db, clock):
    u = make_user(db, "ana")
    code = make_badge(admin, u.id)
    assert by_badge(phone, code).status_code == 200
    clock(minutes=29)
    assert phone.post("/api/floor/heartbeat").status_code == 200    # activity: 30 more minutes
    clock(minutes=29)
    assert alive(phone)
    clock(minutes=31)
    assert not alive(phone)
    assert by_badge(phone, code).status_code == 200
    for _ in range(35):                                             # busy all day: 11 h 40
        clock(minutes=20)
        assert alive(phone)
    clock(minutes=21)
    assert not alive(phone)                                         # 12 h is the end
    assert ends(db, u.id) == [None, None]                           # timed out, nobody ended them


def test_floor_session_is_refused_on_every_manager_and_admin_route_and_page(admin, phone, db):
    """Even an ADMIN's badge gives floor rights only."""
    me = db.query(WarehouseUser).filter_by(username="admintest").one()
    assert by_badge(phone, make_badge(admin, me.id)).status_code == 200

    def guarded(dep):
        return dep.call in (require_admin, require_supervisor) or any(guarded(d) for d in dep.dependencies)
    checked = 0
    for r in app.routes:
        if isinstance(r, APIRoute) and guarded(r.dependant):
            for method in r.methods - {"HEAD", "OPTIONS"}:
                resp = phone.request(method, sub_path_params(r.path), json={})
                assert resp.status_code == 403, f"{method} {r.path} -> {resp.status_code}"
                checked += 1
    assert checked >= 30
    for page in ("/locations", "/scan-test", "/stock-scan", "/admin/gender", "/manage", "/boxes", "/move", "/sessions"):
        r = phone.get(page, follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"].startswith("/login"), page
    assert phone.get("/", follow_redirects=False).headers["location"] == "/floor"
    assert phone.get("/login", follow_redirects=False).status_code == 200          # can switch to the office login
    assert phone.get("/api/styles").status_code == 200                             # reading stays


def test_office_login_still_opens_the_floor(manager):
    me = manager.get("/api/auth/me").json()
    assert (me["session_kind"], me["idle_minutes"]) == ("OFFICE", None)
    assert manager.post("/api/floor/heartbeat").status_code == 200


def test_switching_worker_on_a_phone(admin, phone, db):
    a, b = make_user(db, "ana"), make_user(db, "bo")
    ca, cb = make_badge(admin, a.id), make_badge(admin, b.id)
    by_badge(phone, ca)
    old_cookie = phone.cookies[COOKIE]
    assert by_badge(phone, cb).status_code == 200
    assert phone.get("/api/auth/me").json()["user"]["username"] == "bo"
    assert not alive(TestClient(app, cookies={COOKIE: old_cookie})) and ends(db, a.id) == ["SWITCHED"]


# ------------------------------------------------------------------------------------------------- admin screen
def test_revoking_access_ends_sessions_badge_and_pin(admin, phone, db):
    u = make_user(db, "ana")
    code, pin = make_badge(admin, u.id), make_pin(admin, u.id)
    office = login("ana")
    by_badge(phone, code)
    assert admin.post(f"/api/admin/users/{u.id}/status", json={"is_approved": -1}).status_code == 200
    assert not alive(office) and not alive(phone)
    assert ends(db, u.id) == ["ACCESS_REVOKED", "ACCESS_REVOKED"]
    admin.post(f"/api/admin/users/{u.id}/status", json={"is_approved": 1})          # access again: new badge and PIN
    assert by_badge(phone, code).status_code == 401 and by_pin(phone, u.id, pin).status_code == 401
    assert login("ana")


def test_sign_out_one_device_and_everywhere(admin, db):
    u = make_user(db, "ana")
    a, b, c = login("ana"), login("ana"), login("ana")
    mine = [s for s in admin.get("/api/admin/sessions").json()["sessions"] if s["user_id"] == u.id]
    assert len(mine) == 3 and all(s["state"] == "ACTIVE" and s["device"] and s["last_active"] for s in mine)
    first = min(s["id"] for s in mine)
    assert admin.post(f"/api/admin/sessions/{first}/end").status_code == 200
    assert not alive(a) and alive(b) and alive(c)
    assert admin.post(f"/api/admin/sessions/{first}/end").status_code == 409
    assert admin.post("/api/admin/sessions/999999/end").status_code == 404
    assert admin.post(f"/api/admin/users/{u.id}/sessions/end-all").json()["ended"] == 2
    assert not alive(b) and not alive(c) and alive(admin)
    history = [s for s in admin.get("/api/admin/sessions/history").json()["sessions"] if s["user_id"] == u.id]
    assert [s["state"] for s in history] == ["SIGNED_OUT_ALL", "SIGNED_OUT_ALL", "SIGNED_OUT"]
    assert all(s["ended_by"] == "Admintest Person" for s in history)
    assert admin.post("/api/admin/users/999/sessions/end-all").status_code == 404


def test_history_and_failures_page_by_100_and_show_timed_out(admin, db, clock):
    u = make_user(db, "ana")
    db.execute(text("INSERT INTO user_sessions (user_id, kind, method, token_hash, created_at, last_seen_at, expires_at, device)"
                    " SELECT :u, 'OFFICE', 'PASSWORD', lpad(to_hex(n), 64, '0'), now() - interval '20 days', now() - "
                    "interval '19 days', now() - interval '6 days', 'x' FROM generate_series(1, 150) n"), {"u": u.id})
    db.execute(text("INSERT INTO sign_in_failures (method, reason, device) SELECT 'BADGE', 'UNKNOWN_BADGE', 'x' "
                    "FROM generate_series(1, 101)"))
    db.commit()
    for url, key, total in (("/api/admin/sessions/history", "sessions", 151), ("/api/admin/sign-in-failures", "failures", 101)):
        first = admin.get(url).json()
        rest = admin.get(url, params={"before": first["next_before"]}).json()
        ids = [x["id"] for x in first[key] + rest[key]]
        assert len(first[key]) == 100 and rest["next_before"] is None
        assert len(set(ids)) == total and ids == sorted(ids, reverse=True)
    assert admin.get("/api/admin/sessions/history").json()["sessions"][0]["state"] == "TIMED_OUT"
    assert len(admin.get("/api/admin/sessions").json()["sessions"]) == 1           # timed out is not active


def test_admin_screen_is_admin_only(admin, manager, staff, anon):
    assert admin.get("/sessions").status_code == 200
    assert manager.get("/sessions", follow_redirects=False).headers["location"] == "/"
    assert anon.get("/sessions", follow_redirects=False).headers["location"] == "/login?next=/sessions"
    for c in (manager, staff):
        assert c.get("/api/admin/sessions").status_code == 403
        assert c.post("/api/admin/badges.pdf", json={"user_ids": [1]}).status_code == 403
        assert c.post("/api/admin/users/1/pin/reset").status_code == 403


def test_user_with_history_cannot_be_deleted_and_online_status_uses_sessions(admin, db):
    u, fresh = make_user(db, "ana"), make_user(db, "fresh")
    login("ana")
    row = next(x for x in admin.get("/api/admin/users").json() if x["id"] == u.id)
    assert row["is_online"] is True and row["last_seen_at"]
    r = admin.delete(f"/api/admin/users/{u.id}")
    assert r.status_code == 409 and "Revoke" in r.json()["detail"]
    assert admin.delete(f"/api/admin/users/{fresh.id}").status_code == 200


def test_create_admin_password_reset_ends_the_sessions(db, monkeypatch):
    from scripts import create_admin
    u = make_user(db, "boss", role="ADMIN")
    c = login("boss")
    monkeypatch.setattr(sys, "argv", ["create_admin.py", "boss", "Boss"])
    monkeypatch.setenv("ADMIN_PASSWORD", "Another-Good-Pass-7")
    assert create_admin.main() == 0
    assert not alive(c) and ends(db, u.id) == ["PASSWORD_RESET"]


# ------------------------------------------------------------------------------------------------- the printed badge
def _bars(pdf, w, h, x0=0.0, y0=0.0, page=0, dpi=203):
    rects = [r for r in reader.filled_rects(reader.page_streams(pdf)[page]) if x0 <= r[0] < x0 + w and y0 <= r[1] < y0 + h]
    img = reader.rasterize(rects, x0, y0, w, h, dpi)
    mid = (min(r[1] for r in rects) + max(r[1] + r[3] for r in rects)) / 2
    y = round((y0 + h - mid) * dpi / 72.0)
    return [img.getpixel((x, y)) for x in range(img.width)], max(r[3] for r in rects)


@pytest.mark.parametrize("name", ["Ana Lee", "Maximiliano Fernandez de la Cruz-Villanueva y Gonzalez"])
def test_4x2_badge_reads_back_and_never_prints_the_code_as_text(name):
    codes = [new_badge_code() for _ in range(5)]
    pdf = build_badges_pdf([(name, c) for c in codes])
    assert pdf.count(b"/MediaBox [ 0 0 288 144 ]") == 5
    for i, code in enumerate(codes):
        lay = layout(name, code)
        row, height = _bars(pdf, lay["W"], lay["H"], page=i)
        assert reader.decode_code128_row(row) == code
        assert min(reader.quiet_zone_modules(row, lay["bar_width"] * 203 / 72.0)) >= 9.5 and height >= 36
        assert not any(code in t or code[1:] in t for t, *_ in lay["items"])
        assert lay["bar_top"] < min(y for *_, y in lay["items"])


@pytest.mark.parametrize("dpi", [300, 600])
def test_6240_badge_fits_and_reads_back(dpi):
    S = AVERY_6240
    codes = [new_badge_code() for _ in range(12)]
    pdf = build_badges_pdf([("Ana Lee", c) for c in codes], size="6240", start=19)
    for i, code in enumerate(codes):
        x0, y0 = S.origin(19 + i)
        row, height = _bars(pdf, S.label_w, S.label_h, x0, y0, dpi=dpi)
        assert reader.decode_code128_row(row) == code
        assert min(reader.quiet_zone_modules(row, 0.0135 * dpi)) >= 9.5 and height >= 28


def test_badge_print_options_and_the_6240_warning(admin, db):
    a, b = make_user(db, "ana"), make_user(db, "bo")
    r = admin.post("/api/admin/badges.pdf", json={"user_ids": [a.id]})
    assert r.headers["content-type"] == "application/pdf" and r.headers["cache-control"] == "no-store"
    assert b"/MediaBox [ 0 0 288 144 ]" in r.content                                # 4x2 is the default
    for bad in ({"user_ids": [b.id], "size": "4x6"}, {"user_ids": []}, {"user_ids": [b.id], "start": 3},
                {"user_ids": [b.id], "size": "6240", "start": 31}):
        assert admin.post("/api/admin/badges.pdf", json=bad).status_code == 400, bad
    # one refused worker: nobody gets a badge
    lead = make_user(db, "lead", role="PART_1_LEAD")
    assert admin.post("/api/admin/badges.pdf", json={"user_ids": [b.id, lead.id]}).status_code == 409
    assert db.query(WorkerBadge).count() == 1
    assert admin.post("/api/admin/badges.pdf", json={"user_ids": [b.id], "size": "6240", "start": 5}).status_code == 200
    html = admin.get("/sessions").text
    assert '<option value="4x2" selected>' in html and "test-scan" in html and "tight" in html


def test_allbirds_rows_are_not_touched_by_signing_in(admin, phone, db):
    db.add(InventoryItem(style="A12501", warehouse_part="PART_1", location="Line 1", quantity=5))
    db.commit()
    before = db.execute(text("SELECT * FROM inventory_items")).fetchall()
    u = make_user(db, "ana")
    by_badge(phone, make_badge(admin, u.id))
    phone.post("/api/auth/logout")
    db.rollback()
    assert db.execute(text("SELECT * FROM inventory_items")).fetchall() == before
    assert db.query(StockMovement).count() == 0
