import hashlib
import hmac
import secrets
from typing import Optional
from fastapi import Request, HTTPException, Depends
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app import sessions
from app.database import get_db
from app.models import UserSession, WarehouseUser
from app.sessions import SESSION_COOKIE_NAME


def hash_password(password: str, salt: Optional[str] = None) -> str:
    if not salt:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, hex_digest = stored_hash.split("$", 1)
        expected = hash_password(password, salt)
        return hmac.compare_digest(expected, stored_hash)
    except Exception:
        return False


def get_Request_token(request: Request) -> Optional[str]:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        auth_header = request.headers.get("Authorization") or ""
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
    return token


def current_session(request: Request) -> Optional[UserSession]:
    """The session get_optional_user found for this request."""
    return getattr(request.state, "wh_session", None)


def get_optional_user(request: Request, db: Session) -> Optional[WarehouseUser]:
    """The signed-in user (office or floor session), or None. Counts as activity (last seen)."""
    request.state.wh_session = None
    s = sessions.find(db, get_Request_token(request))
    if not s:
        return None
    user = db.query(WarehouseUser).filter(WarehouseUser.id == s.user_id).first()
    if not user or user.is_approved != 1 or not sessions.touch(db, s):
        return None
    request.state.wh_session = s
    return user


def is_floor_session(request: Request) -> bool:
    s = current_session(request)
    return bool(s and s.kind == "FLOOR")


def get_office_user(request: Request, db: Session) -> Optional[WarehouseUser]:
    """For office pages: a badge / PIN session does not count, whatever the user's role."""
    user = get_optional_user(request, db)
    return None if is_floor_session(request) else user


def require_user(request: Request, db: Session = Depends(get_db)) -> WarehouseUser:
    user = get_optional_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required. Please log in.")
    return user


SUPERVISOR_ROLES = ("ADMIN", "MANAGER")
FLOOR_ROLES = ("ADMIN", "MANAGER", "STAFF")      # floor actions, badges and PINs; not the Part 1 / Part 2 leads


def _refuse_floor_session(request: Request) -> None:
    if is_floor_session(request):
        raise HTTPException(status_code=403, detail="A badge or PIN sign-in is for floor work only. "
                                                    "Use the office login (username and password) for this.")


def require_supervisor(request: Request, user: WarehouseUser = Depends(require_user)) -> WarehouseUser:
    """Admin or Manager — the same roles that can open the /manage page. Office login only."""
    _refuse_floor_session(request)
    if (user.role or "").upper() not in SUPERVISOR_ROLES:
        raise HTTPException(status_code=403, detail="Admin or Manager access required.")
    return user


def require_admin(request: Request, user: WarehouseUser = Depends(require_user)) -> WarehouseUser:
    _refuse_floor_session(request)
    if (user.role or "").upper() != "ADMIN":
        raise HTTPException(status_code=403, detail="Admin access required.")
    return user


def check_password(db: Session, request: Request, username: str, password: str, method: str = "PASSWORD") -> WarehouseUser:
    """The approved user of this username / email and password, or 401 / 403. Every refusal is recorded."""
    ident = username.strip().lower()
    user = db.query(WarehouseUser).filter(or_(
        func.lower(WarehouseUser.username) == ident,
        func.lower(func.coalesce(WarehouseUser.email, "")) == ident,
    )).first()
    if not user or not verify_password(password, user.password_hash):
        sessions.record_failure(db, request, method, "WRONG_PASSWORD" if user else "UNKNOWN_USER",
                                user.id if user else None)
        raise HTTPException(status_code=401, detail="Invalid username/email or password.")
    user = sessions.lock_user(db, user.id)
    if user.is_approved != 1:
        pending = user.is_approved == 0
        sessions.record_failure(db, request, method, "NOT_APPROVED", user.id)
        raise HTTPException(status_code=403, detail=(
            "Your account is pending approval. Please ask Admin (Nandu) to grant you access." if pending else
            "Your access to Warehouse OS has been revoked by the Admin."))
    return user
