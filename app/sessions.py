"""Sessions (migration 0013): one user_sessions row per sign-in on one device. Only the SHA-256 of the token is stored.

  OFFICE  username + password; ends 14 days after the login (as the cookie always did; now the server checks it too)
  FLOOR   badge or PIN on a set-up floor phone; ends after 30 min without activity and at most 12 h after the login.
          Floor rights only: app/auth.py refuses it on every manager / admin route.

A session that ran out keeps ended_at empty (nobody ended it): "active" is always ended_at IS NULL AND expires_at > now.
Nothing here is ever deleted (DB guard). Callers commit, except touch() and record_failure(), which commit themselves.
"""
import hashlib
import ipaddress
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Request, Response
from sqlalchemy import func, update
from sqlalchemy.orm import Session

from app.models import SignInFailure, UserSession, WarehouseUser

SESSION_COOKIE_NAME = "wh_session"
OFFICE_LENGTH = timedelta(days=14)
FLOOR_IDLE = timedelta(minutes=30)
FLOOR_MAX = timedelta(hours=12)
TOUCH_EVERY = timedelta(seconds=20)      # last_seen is written at most this often


def now() -> datetime:
    return datetime.now(timezone.utc)


def hash_token(token: str) -> str:
    """For long random secrets only (session, phone, badge). PINs and passwords use app.auth.hash_password."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def is_https(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip().lower()
    return proto == "https"


def client_ip(request: Request) -> Optional[str]:
    """For the admin's screen only: behind the proxy it comes from a header, so it is never used for a decision."""
    peer = request.client.host if request.client else ""
    for raw in (request.headers.get("x-real-ip"), (request.headers.get("x-forwarded-for") or "").split(",")[0], peer):
        try:
            return str(ipaddress.ip_address((raw or "").strip()))[:45]
        except ValueError:
            continue
    return None


def device_label(user_agent: str) -> str:
    """'iPhone · Safari' from the browser's user agent. A guess for people to read; the full text is kept too."""
    ua = user_agent or ""
    systems = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows PC"),
               ("CrOS", "Chromebook"), ("Macintosh", "Mac"), ("Linux", "Linux"))
    browsers = (("Edg", "Edge"), ("SamsungBrowser", "Samsung Internet"), ("OPR/", "Opera"), ("FxiOS", "Firefox"),
                ("Firefox", "Firefox"), ("CriOS", "Chrome"), ("Chrome", "Chrome"), ("Safari", "Safari"))
    system = next((label for key, label in systems if key in ua), None)
    browser = next((label for key, label in browsers if key in ua), None)
    if system == "iPhone" and not browser:
        browser = "Home Screen app"                 # an installed web app's user agent has no "Safari"
    return " · ".join(x for x in (system, browser) if x) or "Unknown device"


def client_info(request: Request) -> dict:
    ua = (request.headers.get("user-agent") or "").strip()
    return {"device": device_label(ua), "user_agent": ua[:400] or None, "ip": client_ip(request)}


def lock_user(db: Session, user_id: int) -> Optional[WarehouseUser]:
    """The user row, fresh and locked until commit: signing in and revoking access never cross each other.
    key_share: does not block stock work, which only references the user."""
    return (db.query(WarehouseUser).filter(WarehouseUser.id == user_id)
            .with_for_update(key_share=True).populate_existing().first())


def start(db: Session, request: Request, response: Response, user: WarehouseUser, method: str,
          badge_id: Optional[int] = None, floor_device_id: Optional[int] = None) -> UserSession:
    """A new session + its cookie. A session still open in this browser is ended first (SWITCHED); the user's other
    devices are not touched."""
    old = find(db, request.cookies.get(SESSION_COOKIE_NAME))
    if old:
        end(db, UserSession.id == old.id, "SWITCHED", None)
    t = now()
    kind = "OFFICE" if method == "PASSWORD" else "FLOOR"
    token = secrets.token_hex(32)
    row = UserSession(user_id=user.id, kind=kind, method=method, badge_id=badge_id, floor_device_id=floor_device_id,
                      token_hash=hash_token(token), created_at=t, last_seen_at=t,
                      expires_at=t + (OFFICE_LENGTH if kind == "OFFICE" else FLOOR_IDLE), **client_info(request))
    db.add(row)
    user.session_token = None                       # retired plain-text token (before 0013)
    db.flush()
    length = OFFICE_LENGTH if kind == "OFFICE" else FLOOR_MAX
    response.set_cookie(key=SESSION_COOKIE_NAME, value=token, httponly=True, max_age=int(length.total_seconds()),
                        samesite="lax", secure=is_https(request))
    return row


def active_filter(t: Optional[datetime] = None):
    return UserSession.ended_at.is_(None), UserSession.expires_at > (t or now())


def find(db: Session, token: Optional[str]) -> Optional[UserSession]:
    """The active session of this token, or None (unknown, ended or timed out)."""
    if not token:
        return None
    return db.query(UserSession).filter(UserSession.token_hash == hash_token(token), *active_filter()).first()


def touch(db: Session, s: UserSession) -> bool:
    """Activity: last seen now; a floor session's 30 minutes start again (never past 12 h). One UPDATE that never moves
    backwards and never revives an ended or timed-out session, so parallel requests are safe. False = it just ended."""
    t = now()
    if t - s.last_seen_at < TOUCH_EVERY:
        return True
    values = {"last_seen_at": func.greatest(UserSession.last_seen_at, t)}
    if s.kind == "FLOOR":
        values["expires_at"] = func.greatest(UserSession.expires_at, min(t + FLOOR_IDLE, s.created_at + FLOOR_MAX))
    done = db.execute(update(UserSession).where(UserSession.id == s.id, *active_filter(t)).values(**values)
                      .execution_options(synchronize_session=False)).rowcount
    db.commit()
    return done == 1


def end(db: Session, which, reason: str, by: Optional[int]) -> int:
    """End every active session matching `which`. Already ended or timed-out ones are left as they are."""
    t = now()
    return db.execute(update(UserSession).where(which, *active_filter(t))
                      .values(ended_at=t, ended_by=by, end_reason=reason)
                      .execution_options(synchronize_session=False)).rowcount


def end_all(db: Session, user_id: int, reason: str, by: Optional[int]) -> int:
    return end(db, UserSession.user_id == user_id, reason, by)


def record_failure(db: Session, request: Request, method: str, reason: str, user_id: Optional[int] = None,
                   floor_device_id: Optional[int] = None) -> None:
    """Commits: a refused sign-in is recorded (with a PIN's new wrong-count) even though the request fails."""
    db.add(SignInFailure(method=method, reason=reason, user_id=user_id, floor_device_id=floor_device_id,
                         created_at=now(), **client_info(request)))
    db.commit()
