"""Admin screen "Sessions" (/sessions): who is signed in where, login history, failed sign-ins, badges, PINs, phones.
ADMIN with an office login only. Nothing is deleted: signing out, revoking and removing are recorded (who, when, why).

  GET  /sessions                                  the page
  GET  /api/admin/sessions                        active sessions
  GET  /api/admin/sessions/history?before=        every session, newest first, 100 at a time
  GET  /api/admin/sign-in-failures?before=        refused sign-ins, newest first, 100 at a time
  POST /api/admin/sessions/{id}/end               Sign out (one device)
  POST /api/admin/users/{id}/sessions/end-all     Sign out everywhere
  GET  /api/admin/floor-access                    workers (badge / PIN state) and set-up phones
  POST /api/admin/badges.pdf                      new badges: created and printed in one step
  POST /api/admin/users/{id}/badge/revoke         { reason }
  POST /api/admin/users/{id}/pin/reset            a new random PIN, shown once
  POST /api/admin/floor-devices/{id}/remove       { reason }
"""
import os
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import sessions
from app.auth import FLOOR_ROLES, current_session, get_office_user, require_admin
from app.database import get_db
from app.floor_auth import display_name, end_badge, floor_worker, issue_badge, reset_pin
from app.models import FloorDevice, SignInFailure, UserSession, WarehouseUser, WorkerBadge, WorkerPin

router = APIRouter()
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
PAGE = 100


class ReasonPayload(BaseModel):
    reason: Optional[str] = Field(None, max_length=150)


class BadgesPayload(BaseModel):
    user_ids: List[int] = Field(default_factory=list, max_length=100)
    size: Optional[str] = Field(None, max_length=20)      # "4x2" (default) or "6240" (Avery sheet, tight: test first)
    start: Optional[Any] = None                           # Avery 6240: first label position 1-30
    replace: bool = False                                 # a worker already has a badge: the old one stops working
    reason: Optional[str] = Field(None, max_length=150)


@router.get("/sessions", include_in_schema=False)
def sessions_page(request: Request, db: Session = Depends(get_db)):
    user = get_office_user(request, db)
    if not user:
        return RedirectResponse(url="/login?next=/sessions", status_code=302)
    if user.role != "ADMIN":
        return RedirectResponse(url="/", status_code=302)
    return FileResponse(os.path.join(STATIC_DIR, "sessions.html"), headers={"Cache-Control": "no-cache"})


def _commit(db: Session, fn):
    try:
        result = fn()
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Someone changed this at the same moment. Nothing was changed; "
                                                    "reload and try again.")
    return result


def _iso(t):
    return t.isoformat() if t else None


def _names(db: Session) -> dict:
    return {u.id: display_name(u) for u in db.query(WarehouseUser)}


def _phones(db: Session) -> dict:
    return {d.id: d.name for d in db.query(FloorDevice)}


def _state(s: UserSession, t) -> str:
    if s.end_reason:
        return s.end_reason
    return "ACTIVE" if s.expires_at > t else "TIMED_OUT"


def _session_view(s: UserSession, names: dict, phones: dict, t, mine: Optional[int]) -> dict:
    state = _state(s, t)
    return {"id": s.id, "user_id": s.user_id, "user": names.get(s.user_id), "kind": s.kind, "method": s.method,
            "phone": phones.get(s.floor_device_id), "device": s.device, "user_agent": s.user_agent, "ip": s.ip,
            "signed_in": _iso(s.created_at), "last_active": _iso(s.last_seen_at), "expires": _iso(s.expires_at),
            "state": state, "ended": _iso(s.ended_at or (s.expires_at if state == "TIMED_OUT" else None)),
            "ended_by": names.get(s.ended_by), "this_device": s.id == mine}


# ------------------------------------------------------------------------------------------------- sessions
@router.get("/api/admin/sessions", dependencies=[Depends(require_admin)])
def active_sessions(request: Request, db: Session = Depends(get_db)):
    t = sessions.now()
    rows = (db.query(UserSession).filter(*sessions.active_filter(t))
            .order_by(UserSession.last_seen_at.desc(), UserSession.id.desc()).all())
    names, phones, mine = _names(db), _phones(db), current_session(request).id
    return {"sessions": [_session_view(s, names, phones, t, mine) for s in rows]}


def _older(q, model, before: Optional[int]):
    if before is not None:
        q = q.filter(model.id < before)
    rows = q.order_by(model.id.desc()).limit(PAGE + 1).all()
    return rows[:PAGE], (rows[PAGE - 1].id if len(rows) > PAGE else None)


@router.get("/api/admin/sessions/history", dependencies=[Depends(require_admin)])
def session_history(request: Request, before: Optional[int] = Query(None, ge=1, lt=2**63), db: Session = Depends(get_db)):
    rows, next_before = _older(db.query(UserSession), UserSession, before)
    names, phones, t, mine = _names(db), _phones(db), sessions.now(), current_session(request).id
    return {"sessions": [_session_view(s, names, phones, t, mine) for s in rows], "next_before": next_before}


@router.get("/api/admin/sign-in-failures", dependencies=[Depends(require_admin)])
def sign_in_failures(before: Optional[int] = Query(None, ge=1, lt=2**63), db: Session = Depends(get_db)):
    rows, next_before = _older(db.query(SignInFailure), SignInFailure, before)
    names, phones = _names(db), _phones(db)
    return {"failures": [{"id": f.id, "at": _iso(f.created_at), "method": f.method, "reason": f.reason,
                          "user": names.get(f.user_id), "phone": phones.get(f.floor_device_id), "device": f.device,
                          "ip": f.ip} for f in rows], "next_before": next_before}


@router.post("/api/admin/sessions/{session_id}/end")
def end_session(session_id: int, db: Session = Depends(get_db), admin: WarehouseUser = Depends(require_admin)):
    admin_id = admin.id
    if not db.get(UserSession, session_id):
        raise HTTPException(status_code=404, detail="Session not found")
    n = _commit(db, lambda: sessions.end(db, UserSession.id == session_id, "SIGNED_OUT", admin_id))
    if not n:
        raise HTTPException(status_code=409, detail="This session was already over.")
    return {"status": "ok", "ended": n}


@router.post("/api/admin/users/{user_id}/sessions/end-all")
def end_all_sessions(user_id: int, db: Session = Depends(get_db), admin: WarehouseUser = Depends(require_admin)):
    admin_id = admin.id

    def run():
        if not sessions.lock_user(db, user_id):
            raise HTTPException(status_code=404, detail="User not found")
        return sessions.end_all(db, user_id, "SIGNED_OUT_ALL", admin_id)
    return {"status": "ok", "ended": _commit(db, run)}


# ------------------------------------------------------------------------------------------------- badges, PINs, phones
@router.get("/api/admin/floor-access", dependencies=[Depends(require_admin)])
def floor_access(db: Session = Depends(get_db)):
    t = sessions.now()
    names = _names(db)
    badges = {b.user_id: b for b in db.query(WorkerBadge).filter(WorkerBadge.ended_at.is_(None))}
    pins = {p.user_id: p for p in db.query(WorkerPin).filter(WorkerPin.ended_at.is_(None))}
    users = (db.query(WarehouseUser).filter(WarehouseUser.is_approved == 1, WarehouseUser.role.in_(FLOOR_ROLES)).all())
    workers = []
    for u in sorted(users, key=lambda u: display_name(u).lower()):
        b, p = badges.get(u.id), pins.get(u.id)
        locked = p.locked_until if p and p.locked_until and p.locked_until > t else None
        workers.append({"id": u.id, "name": display_name(u), "username": u.username, "role": u.role,
                        "badge_since": _iso(b.created_at) if b else None, "pin_since": _iso(p.created_at) if p else None,
                        "pin_locked_until": _iso(locked)})
    devices = db.query(FloorDevice).order_by(FloorDevice.ended_at.isnot(None), FloorDevice.name).all()
    return {"workers": workers,
            "phones": [{"id": d.id, "name": d.name, "added": _iso(d.created_at), "added_by": names.get(d.created_by),
                        "removed": _iso(d.ended_at), "removed_by": names.get(d.ended_by), "reason": d.end_reason}
                       for d in devices]}


@router.post("/api/admin/badges.pdf")
def print_badges(payload: BadgesPayload, db: Session = Depends(get_db), admin: WarehouseUser = Depends(require_admin)):
    """Only the hash of a badge code is stored, so a badge exists only on this PDF: printing again makes a NEW badge."""
    from app.badge_labels import BADGE_SIZES, build_badges_pdf
    from app.label_sheets import parse_start
    size = "".join(str(payload.size or "4x2").split()).lower().replace("avery", "")
    if size not in BADGE_SIZES:
        raise HTTPException(status_code=400, detail=f"Badge size must be one of {', '.join(BADGE_SIZES)}.")
    try:
        start = parse_start(payload.start)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if start != 1 and size != "6240":
        raise HTTPException(status_code=400, detail="Start position is only for Avery 6240 sheets.")
    ids = list(dict.fromkeys(payload.user_ids))
    if not ids:
        raise HTTPException(status_code=400, detail="Choose at least one worker.")
    admin_id = admin.id
    reason = " ".join((payload.reason or "").split())

    def run():
        users = {i: floor_worker(db, i) for i in sorted(ids)}        # locked in id order
        have = [display_name(users[b.user_id]) for b in db.query(WorkerBadge).filter(
            WorkerBadge.user_id.in_(ids), WorkerBadge.ended_at.is_(None))]
        if have and not payload.replace:
            raise HTTPException(status_code=409, detail=f"Already has a badge: {', '.join(sorted(have))}. A new badge "
                                                        "makes the old one stop working. Nothing was printed.")
        ended = "Reprinted" + (f": {reason}" if reason else "")
        badges = [(display_name(users[i]), issue_badge(db, users[i], ended, admin_id)) for i in ids]
        return build_badges_pdf(badges, size=size, start=start)       # before commit: a failure changes nothing
    pdf = _commit(db, run)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="worker_badges.pdf"', "Cache-Control": "no-store"})


@router.post("/api/admin/users/{user_id}/badge/revoke")
def revoke_badge(user_id: int, payload: ReasonPayload, db: Session = Depends(get_db),
                 admin: WarehouseUser = Depends(require_admin)):
    reason = " ".join((payload.reason or "").split())
    if not reason:
        raise HTTPException(status_code=400, detail="Give a reason (for example: lost).")
    admin_id = admin.id

    def run():
        if not sessions.lock_user(db, user_id):
            raise HTTPException(status_code=404, detail="User not found")
        if not end_badge(db, user_id, f"Revoked: {reason}", admin_id):
            raise HTTPException(status_code=409, detail="This worker has no active badge.")
    _commit(db, run)
    return {"status": "ok"}


@router.post("/api/admin/users/{user_id}/pin/reset")
def pin_reset(user_id: int, response: Response, db: Session = Depends(get_db),
              admin: WarehouseUser = Depends(require_admin)):
    admin_id = admin.id

    def run():
        user = floor_worker(db, user_id)
        return {"name": display_name(user), "pin": reset_pin(db, user, admin_id)}
    result = _commit(db, run)
    response.headers["Cache-Control"] = "no-store"
    return {"status": "ok", **result}


@router.post("/api/admin/floor-devices/{device_id}/remove")
def remove_phone(device_id: int, payload: ReasonPayload, db: Session = Depends(get_db),
                 admin: WarehouseUser = Depends(require_admin)):
    reason = " ".join((payload.reason or "").split())
    if not reason:
        raise HTTPException(status_code=400, detail="Give a reason (for example: lost, replaced).")
    admin_id = admin.id

    def run():
        d = db.query(FloorDevice).filter(FloorDevice.id == device_id).with_for_update().populate_existing().first()
        if not d:
            raise HTTPException(status_code=404, detail="Phone not found")
        if d.ended_at:
            raise HTTPException(status_code=409, detail="This phone was already removed.")
        d.ended_at, d.ended_by, d.end_reason = sessions.now(), admin_id, reason
        db.flush()
        return sessions.end(db, UserSession.floor_device_id == device_id, "DEVICE_REMOVED", admin_id)
    return {"status": "ok", "signed_out": _commit(db, run)}
