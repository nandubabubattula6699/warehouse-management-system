"""Floor sign-in (F5): set-up phones, worker badges and PINs. Plan: docs/plans/floor-app.md. Sessions: app/sessions.py.

  GET  /api/floor/sign-in/options   is this phone set up? If yes: its name and the workers who have a PIN (id + name)
  POST /api/floor/sign-in/badge     { code }           a scanned badge -> floor session
  POST /api/floor/sign-in/pin       { user_id, pin }   name + 4-digit PIN -> floor session; 5 wrong -> locked 15 min
  POST /api/floor/device/setup      { username, password, name }   an ADMIN sets this phone up, once (no session is made)
  POST /api/floor/heartbeat         the worker is tapping / typing: keeps the 30 minutes going

A phone that is not set up gets no names and cannot try a badge or a PIN. Badge codes only ever travel in a request body,
never in a URL. A badge is "W" + 20 random digits (about 66 bits); only its SHA-256 is stored, so a lost or worn badge is
replaced by a new code (the old one stops working).
"""
import re
import secrets
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import sessions
from app.auth import FLOOR_ROLES, check_password, hash_password, require_user, verify_password
from app.database import get_db
from app.models import FloorDevice, UserSession, WarehouseUser, WorkerBadge, WorkerPin

router = APIRouter()

DEVICE_COOKIE_NAME = "wh_floor_device"
DEVICE_COOKIE_AGE = 400 * 24 * 3600          # the longest browsers allow; renewed each time the sign-in screen opens
BADGE_RE = re.compile(r"W[0-9]{20}")
PIN_RE = re.compile(r"[0-9]{4}")
MAX_WRONG_PINS = 5
PIN_LOCK = timedelta(minutes=15)
EASY_PINS = {str(d) * 4 for d in range(10)} | {"1234", "4321", "0123", "2580"}


# ------------------------------------------------------------------------------------------------- set-up phones
def current_device(request: Request, db: Session) -> Optional[FloorDevice]:
    token = request.cookies.get(DEVICE_COOKIE_NAME)
    if not token:
        return None
    return db.query(FloorDevice).filter(FloorDevice.token_hash == sessions.hash_token(token),
                                        FloorDevice.ended_at.is_(None)).first()


def _require_device(request: Request, db: Session) -> FloorDevice:
    device = current_device(request, db)
    if not device:
        raise HTTPException(status_code=403, detail="This phone is not set up for floor sign-in. Ask an admin.")
    return device


def _set_device_cookie(request: Request, response: Response, token: str) -> None:
    response.set_cookie(key=DEVICE_COOKIE_NAME, value=token, httponly=True, max_age=DEVICE_COOKIE_AGE, samesite="lax",
                        secure=sessions.is_https(request))


def display_name(user: WarehouseUser) -> str:
    return (user.full_name or "").strip() or user.username


def session_info(user: WarehouseUser, s: UserSession) -> dict:
    return {"user": {"id": user.id, "name": display_name(user), "role": user.role}, "kind": s.kind,
            "idle_minutes": int(sessions.FLOOR_IDLE.total_seconds() // 60) if s.kind == "FLOOR" else None}


class BadgePayload(BaseModel):
    code: str = Field(..., max_length=200)


class PinPayload(BaseModel):
    user_id: int
    pin: str = Field(..., max_length=20)


class DeviceSetupPayload(BaseModel):
    username: str = Field(..., max_length=200)
    password: str = Field(..., max_length=200)
    name: str = Field(..., max_length=60)


@router.get("/api/floor/sign-in/options")
def sign_in_options(request: Request, response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    device = current_device(request, db)
    if not device:
        return {"device": None, "workers": []}
    _set_device_cookie(request, response, request.cookies[DEVICE_COOKIE_NAME])
    users = (db.query(WarehouseUser).join(WorkerPin, WorkerPin.user_id == WarehouseUser.id)
             .filter(WorkerPin.ended_at.is_(None), WarehouseUser.is_approved == 1, WarehouseUser.role.in_(FLOOR_ROLES))
             .all())
    names = [display_name(u) for u in users]
    # Two workers with the same name: the username tells them apart (a PIN tried on the wrong one would lock them).
    workers = [{"id": u.id, "name": n if names.count(n) == 1 else f"{n} (@{u.username})"}
               for u, n in zip(users, names)]
    return {"device": {"name": device.name}, "workers": sorted(workers, key=lambda w: w["name"].lower())}


@router.post("/api/floor/device/setup")
def device_setup(payload: DeviceSetupPayload, request: Request, response: Response, db: Session = Depends(get_db)):
    name = " ".join(payload.name.split())
    if not name:
        raise HTTPException(status_code=400, detail="Give the phone a name, for example Phone 1.")
    already = current_device(request, db)
    if already:
        raise HTTPException(status_code=409, detail=f"This phone is already set up as {already.name}.")
    admin = check_password(db, request, payload.username, payload.password, method="DEVICE_SETUP")
    if (admin.role or "").upper() != "ADMIN":
        sessions.record_failure(db, request, "DEVICE_SETUP", "NOT_ALLOWED", admin.id)
        raise HTTPException(status_code=403, detail="Only an admin can set up a phone.")
    token = secrets.token_hex(32)
    db.add(FloorDevice(name=name, token_hash=sessions.hash_token(token), created_at=sessions.now(), created_by=admin.id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"There is already a phone named {name}. Use another name, or remove "
                                                    "the old one first (office: Sessions, Phones).")
    _set_device_cookie(request, response, token)
    return {"status": "ok", "device": {"name": name}}


# ------------------------------------------------------------------------------------------------- sign in
def _may_work_on_the_floor(db: Session, request: Request, user: Optional[WarehouseUser], method: str,
                           device: FloorDevice) -> None:
    reason = None
    if not user:
        reason = "UNKNOWN_USER"
    elif user.is_approved != 1:
        reason = "NOT_APPROVED"
    elif (user.role or "").upper() not in FLOOR_ROLES:
        reason = "NOT_ALLOWED"
    if reason:
        sessions.record_failure(db, request, method, reason, user.id if user else None, device.id)
        raise HTTPException(status_code=403, detail="You have no floor access. Ask an admin.")


@router.post("/api/floor/sign-in/badge")
def sign_in_badge(payload: BadgePayload, request: Request, response: Response, db: Session = Depends(get_db)):
    device = _require_device(request, db)
    code = payload.code.strip().upper()
    if not BADGE_RE.fullmatch(code):
        raise HTTPException(status_code=400, detail="That is not a worker badge.")
    badge = db.query(WorkerBadge).filter(WorkerBadge.code_hash == sessions.hash_token(code)).first()
    if not badge:
        sessions.record_failure(db, request, "BADGE", "UNKNOWN_BADGE", None, device.id)
        raise HTTPException(status_code=401, detail="This badge is not known. Ask an admin for a new one, or use your PIN.")
    user = sessions.lock_user(db, badge.user_id)
    db.refresh(badge)                                # ended while we waited for the lock?
    if badge.ended_at is not None:
        sessions.record_failure(db, request, "BADGE", "BADGE_ENDED", badge.user_id, device.id)
        raise HTTPException(status_code=401, detail="This badge no longer works. Use your new badge or your PIN.")
    _may_work_on_the_floor(db, request, user, "BADGE", device)
    s = sessions.start(db, request, response, user, "BADGE", badge_id=badge.id, floor_device_id=device.id)
    info = session_info(user, s)
    db.commit()
    return {"status": "ok", **info}


def _locked(until: datetime) -> HTTPException:
    minutes = max(1, int(-(-(until - sessions.now()).total_seconds() // 60)))
    return HTTPException(status_code=423, detail=f"Too many wrong PINs. Try again in {minutes} min, scan your badge, or "
                                                 "ask an admin for a new PIN.")


@router.post("/api/floor/sign-in/pin")
def sign_in_pin(payload: PinPayload, request: Request, response: Response, db: Session = Depends(get_db)):
    device = _require_device(request, db)
    if not PIN_RE.fullmatch(payload.pin):
        raise HTTPException(status_code=400, detail="A PIN is 4 digits.")
    user = sessions.lock_user(db, payload.user_id) if 0 < payload.user_id < 2**31 else None
    _may_work_on_the_floor(db, request, user, "PIN", device)
    # The row stays locked until the count is saved: many guesses sent at once still get only 5 tries.
    pin = (db.query(WorkerPin).filter(WorkerPin.user_id == user.id, WorkerPin.ended_at.is_(None))
           .with_for_update().populate_existing().first())
    if not pin:
        sessions.record_failure(db, request, "PIN", "NO_PIN", user.id, device.id)
        raise HTTPException(status_code=401, detail="You have no PIN yet. Ask an admin.")
    t = sessions.now()
    if pin.locked_until and pin.locked_until > t:
        until = pin.locked_until
        sessions.record_failure(db, request, "PIN", "PIN_LOCKED", user.id, device.id)
        raise _locked(until)
    if pin.locked_until:                             # the 15 minutes are over: 5 new tries
        pin.failed_count, pin.locked_until = 0, None
    if not verify_password(payload.pin, pin.pin_hash):
        pin.failed_count += 1
        left = MAX_WRONG_PINS - pin.failed_count
        until = pin.locked_until = None if left else t + PIN_LOCK
        sessions.record_failure(db, request, "PIN", "WRONG_PIN", user.id, device.id)
        if until:
            raise _locked(until)
        raise HTTPException(status_code=401, detail=f"Wrong PIN. {left} {'try' if left == 1 else 'tries'} left.")
    pin.failed_count, pin.locked_until = 0, None
    s = sessions.start(db, request, response, user, "PIN", floor_device_id=device.id)
    info = session_info(user, s)
    db.commit()
    return {"status": "ok", **info}


@router.post("/api/floor/heartbeat", dependencies=[Depends(require_user)])
def heartbeat():
    return {"status": "ok"}


# ------------------------------------------------------------------------------------------------- badges and PINs
def new_badge_code() -> str:
    return "W" + "".join(str(secrets.randbelow(10)) for _ in range(20))


def new_pin() -> str:
    while True:
        pin = f"{secrets.randbelow(10000):04d}"
        if pin not in EASY_PINS:
            return pin


def _end_current(db: Session, model, user_id: int, reason: str, by: int):
    row = (db.query(model).filter(model.user_id == user_id, model.ended_at.is_(None))
           .with_for_update().populate_existing().first())
    if row:
        row.ended_at, row.ended_by, row.end_reason = sessions.now(), by, reason[:200]
        db.flush()
    return row


def end_badge(db: Session, user_id: int, reason: str, by: int) -> bool:
    """The badge stops working and whoever signed in with it is signed out. False = no active badge."""
    row = _end_current(db, WorkerBadge, user_id, reason, by)
    if row:
        sessions.end(db, UserSession.badge_id == row.id, "BADGE_ENDED", by)
    return bool(row)


def end_pin(db: Session, user_id: int, reason: str, by: int) -> bool:
    row = _end_current(db, WorkerPin, user_id, reason, by)
    if row:
        sessions.end(db, (UserSession.user_id == user_id) & (UserSession.method == "PIN"), "PIN_RESET", by)
    return bool(row)


def floor_worker(db: Session, user_id: int) -> WarehouseUser:
    """The user (locked), who must be able to have a badge / PIN."""
    user = sessions.lock_user(db, user_id) if 0 < user_id < 2**31 else None
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.is_approved != 1:
        raise HTTPException(status_code=409, detail=f"{display_name(user)} has no access. Approve the user first.")
    if (user.role or "").upper() not in FLOOR_ROLES:
        raise HTTPException(status_code=409, detail=f"{display_name(user)} ({user.role}) cannot use the floor app, so gets "
                                                    "no badge or PIN.")
    return user


def issue_badge(db: Session, user: WarehouseUser, reason: str, by: int) -> str:
    """A new badge; the current one (if any) is ended. Returns the code: it exists only on the printed label."""
    end_badge(db, user.id, reason, by)
    code = new_badge_code()
    db.add(WorkerBadge(user_id=user.id, code_hash=sessions.hash_token(code), created_at=sessions.now(), created_by=by))
    db.flush()
    return code


def reset_pin(db: Session, user: WarehouseUser, by: int) -> str:
    """A new random PIN (shown once); the current one is ended, which also clears a lock."""
    end_pin(db, user.id, "New PIN", by)
    pin = new_pin()
    db.add(WorkerPin(user_id=user.id, pin_hash=hash_password(pin), created_at=sessions.now(), created_by=by))
    db.flush()
    return pin


def end_all_access(db: Session, user_id: int, by: int) -> None:
    """Access revoked: every session, the badge and the PIN end. Granting access again needs a new badge and PIN."""
    sessions.end_all(db, user_id, "ACCESS_REVOKED", by)
    end_badge(db, user_id, "Access revoked", by)
    end_pin(db, user_id, "Access revoked", by)
