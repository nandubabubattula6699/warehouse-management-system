"""Floor app (/floor): the mobile app for warehouse line workers. Plan: docs/plans/floor-app.md.

F2: the page and its web app manifest; the scanner and search are READ ONLY (existing read-only APIs).
F3: Add box and Map; F4: Take out, Recount, Move. For floor workers (ADMIN, MANAGER and STAFF).
F5: worker sign-in by badge or PIN: app/floor_auth.py. Logic: app/boxes.py, app/box_stock.py, app/floor_stock.py.
Every change is recorded with the logged-in user's name and the time (box events, stock movements).

  GET  /floor                        the floor app (shows its sign-in screen when nobody is signed in)
  GET  /floor/manifest.webmanifest   "Add to Home Screen": opens /floor full screen (standalone)
  POST /api/floor/photo-style        Add box "Photo": style + color read by Claude (fills 2 fields, saves nothing)
  POST /api/floor/add-box            1-100 BLANK boxes + the same lines -> each WAITING with a FILLED event, all or
                                     nothing (no stock movement yet)
  GET  /api/floor/spot?code=         Map step 1: an active storage spot and what is there now (read only)
  POST /api/floor/map/preview        WAITING boxes -> a spot: what would happen (changes nothing)
  POST /api/floor/map/apply          exactly the previewed boxes: STOCK_IN into the spot's rows, boxes IN_STOCK there,
                                     MAPPED events. All or nothing.
  POST /api/floor/take-out/preview   boxes (whole or some pcs) + reason (+ order #): what would happen
  POST /api/floor/take-out/apply     STOCK_OUT from the spot rows, boxes EMPTY / lines reduced, events; review flag
  GET  /api/floor/recount/spot       Recount step 1: the spot and its rows, BLIND (no quantities)
  POST /api/floor/recount/preview    only what to fix (still blind)
  POST /api/floor/recount/apply      the worker's count applies; unscanned boxes MISSING; review flag if > 10 pcs
  POST /api/floor/move/preview       boxes -> a new spot (same rules as /move)
  POST /api/floor/move/apply         MOVE_OUT / MOVE_IN, box location, MOVED events
  GET  /api/review-flags             open review flags (office Dashboard; any logged-in user, read only)
  POST /api/review-flags/{id}/reviewed   mark one reviewed (ADMIN or MANAGER), once
"""
import os
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import FLOOR_ROLES, require_supervisor, require_user
from app.database import get_db
from app.models import WarehouseUser
from app.schemas import StockScanCounted, StockScanLine

router = APIRouter()
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
BACKGROUND = "#111827"

MANIFEST = {
    "name": "Alexander Floor",
    "short_name": "Floor",
    "description": "Alexander Warehouse floor app: scan spots, boxes and styles.",
    "id": "/floor",
    "start_url": "/floor",
    "scope": "/",                     # Map / Recount / Move pages open inside the app window too
    "display": "standalone",
    "orientation": "portrait",
    "background_color": BACKGROUND,
    "theme_color": BACKGROUND,
    "icons": [
        {"src": "/static/floor-icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/static/floor-icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/static/floor-icon-maskable-512.png", "sizes": "512x512", "type": "image/png",
         "purpose": "maskable"},
    ],
}


@router.get("/floor", include_in_schema=False)
def floor_page():
    """Always the page itself: it holds no data and shows its own sign-in screen (badge, PIN) when nobody is signed in."""
    return FileResponse(os.path.join(STATIC_DIR, "floor.html"), headers={"Cache-Control": "no-cache"})


@router.get("/floor/manifest.webmanifest", include_in_schema=False)
def floor_manifest():
    return JSONResponse(MANIFEST, media_type="application/manifest+json")


# ------------------------------------------------------------------------------------------------- F3: Add box, Map
def require_floor_worker(user: WarehouseUser = Depends(require_user)) -> WarehouseUser:
    """Floor workers: STAFF, and supervisors (ADMIN, MANAGER). Any other role is refused."""
    if (user.role or "").upper() not in FLOOR_ROLES:
        raise HTTPException(status_code=403, detail="Floor worker access required.")
    return user


def _actor(user: WarehouseUser) -> str:
    return ((user.full_name or "").strip() or user.username)[:100]   # same as main._actor_name


def _commit(db: Session, fn, what: str):
    try:
        result = fn()
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"The {what} conflicts with existing data. Nothing was changed.")
    return result


class AddBoxLine(BaseModel):
    style: Any = None
    color: Any = None
    size: Any = None
    qty: Any = None


class AddBoxPayload(BaseModel):
    """codes: the scanned blank labels (the same contents go into every box). code: one box (older form)."""
    codes: List[str] = Field(default_factory=list, max_length=100)
    code: Optional[str] = Field(None, max_length=200)
    lines: List[AddBoxLine] = Field(default_factory=list, max_length=50)


class FloorMapPayload(BaseModel):
    """Preview without plan_hash; apply with the preview's plan_hash."""
    code: str = Field(..., max_length=200)                       # the spot
    boxes: List[str] = Field(default_factory=list, max_length=200)
    plan_hash: Optional[str] = None


@router.post("/api/floor/add-box")
def floor_add_box(payload: AddBoxPayload, db: Session = Depends(get_db),
                  user: WarehouseUser = Depends(require_floor_worker)):
    from app.boxes import fill_blank_boxes
    lines = [ln.model_dump() for ln in payload.lines]
    codes = list(payload.codes) + ([payload.code] if payload.code else [])
    return {"status": "ok", **_commit(db, lambda: fill_blank_boxes(db, codes, lines, user.id), "box")}


class PhotoPayload(BaseModel):
    """One photo of a carton, base64 (no data: prefix). Used for this request only, never stored."""
    image: str = Field(..., max_length=7_000_000)
    media_type: str = Field("image/jpeg", max_length=30)


@router.post("/api/floor/photo-style", dependencies=[Depends(require_floor_worker)])
def floor_photo_style(payload: PhotoPayload, db: Session = Depends(get_db)):
    """Add box: style + color from a carton photo (app/photo_ai.py). Read only; the worker still checks and saves."""
    from app.photo_ai import read_style_color
    return read_style_color(db, payload.image, payload.media_type)


@router.get("/api/floor/spot", dependencies=[Depends(require_floor_worker)])
def floor_spot(code: str = Query(..., max_length=200), db: Session = Depends(get_db)):
    """READ ONLY. 404 unknown spot, 409 switched off or a special spot (nothing can be mapped there)."""
    from app.boxes import boxes_at
    from app.location_labels import describe
    from app.stock_scan import find_location, rows_at
    loc = find_location(db, code)
    items = rows_at(db, loc)
    boxes = boxes_at(db, loc)
    pieces = sum(i.quantity for i in items)
    in_stock = [b for b in boxes if b["state"] == "IN_STOCK"]
    return {"code": loc.code, "description": describe(loc), "pieces": pieces, "boxes": len(in_stock),
            "missing": sum(1 for b in boxes if b["state"] == "MISSING"), "empty": not items and not boxes,
            "box_list": [{"code": b["code"], "pieces": b["summary"]["total"], "summary": b["summary"]}
                         for b in in_stock]}


@router.post("/api/floor/map/preview", dependencies=[Depends(require_floor_worker)])
def floor_map_preview(payload: FloorMapPayload, db: Session = Depends(get_db)):
    from app.box_stock import plan_floor_map
    from app.stock_scan import find_location
    return plan_floor_map(db, find_location(db, payload.code), payload.boxes)


@router.post("/api/floor/map/apply")
def floor_map_apply(payload: FloorMapPayload, db: Session = Depends(get_db),
                    user: WarehouseUser = Depends(require_floor_worker)):
    from app.box_stock import apply_floor_map
    if not payload.plan_hash:
        raise HTTPException(status_code=400, detail="Preview first. Nothing was changed.")
    return {"status": "ok", **_commit(db, lambda: apply_floor_map(db, payload.code, payload.boxes, payload.plan_hash,
                                                                   _actor(user), user.id), "map")}


# ------------------------------------------------------------------------------------------------- F4: Take out
class TakeOutLine(BaseModel):
    line_no: Any = None
    qty: Any = None


class TakeOutItem(BaseModel):
    code: str = Field(..., max_length=200)
    lines: Optional[List[TakeOutLine]] = Field(None, max_length=50)   # None = the whole box; else "some pcs"


class TakeOutPayload(BaseModel):
    items: List[TakeOutItem] = Field(default_factory=list, max_length=200)
    reason: Optional[str] = Field(None, max_length=20)     # PICKED / DAMAGED / RTV / CORRECTION
    order: Optional[str] = Field(None, max_length=200)
    plan_hash: Optional[str] = None


def _items(payload: TakeOutPayload) -> list:
    return [{"code": i.code, "lines": None if i.lines is None else [ln.model_dump() for ln in i.lines]}
            for i in payload.items]


@router.post("/api/floor/take-out/preview", dependencies=[Depends(require_floor_worker)])
def floor_take_out_preview(payload: TakeOutPayload, db: Session = Depends(get_db)):
    from app.floor_stock import plan_take_out
    return plan_take_out(db, _items(payload), payload.reason, payload.order)


@router.post("/api/floor/take-out/apply")
def floor_take_out_apply(payload: TakeOutPayload, db: Session = Depends(get_db),
                         user: WarehouseUser = Depends(require_floor_worker)):
    from app.floor_stock import apply_take_out
    if not payload.plan_hash:
        raise HTTPException(status_code=400, detail="Check first. Nothing was changed.")
    return {"status": "ok", **_commit(db, lambda: apply_take_out(db, _items(payload), payload.reason, payload.order,
                                                                  payload.plan_hash, _actor(user), user.id),
                                      "take out")}


# ------------------------------------------------------------------------------------------------- F4: Recount
class RecountPayload(BaseModel):
    """Loose pieces for every row at the spot (blind), items found that are not on the list, every box scanned."""
    code: str = Field(..., max_length=200)
    counts: List[StockScanCounted] = []
    found: List[StockScanLine] = []
    boxes: List[str] = Field(default_factory=list, max_length=200)
    plan_hash: Optional[str] = None


@router.get("/api/floor/recount/spot", dependencies=[Depends(require_floor_worker)])
def floor_recount_spot(code: str = Query(..., max_length=200), db: Session = Depends(get_db)):
    """READ ONLY and BLIND: the rows to count, no quantities, no box list (the worker scans every box there)."""
    from app.stock_scan import location_view
    return location_view(db, code, blind=True)


def _recount_args(payload: RecountPayload):
    return [x.model_dump() for x in payload.counts], [x.model_dump() for x in payload.found], payload.boxes


@router.post("/api/floor/recount/preview", dependencies=[Depends(require_floor_worker)])
def floor_recount_preview(payload: RecountPayload, db: Session = Depends(get_db)):
    from app.box_stock import plan_count
    from app.floor_stock import blind_preview
    from app.stock_scan import find_location
    return blind_preview(plan_count(db, find_location(db, payload.code), *_recount_args(payload)))


@router.post("/api/floor/recount/apply")
def floor_recount_apply(payload: RecountPayload, db: Session = Depends(get_db),
                        user: WarehouseUser = Depends(require_floor_worker)):
    """The worker's count applies whatever the difference (no manager limit on the floor); a RECOUNT review flag is
    recorded when the line differences add up to more than 10 pcs."""
    from app.box_stock import apply_count
    from app.floor_stock import recount_flag
    if not payload.plan_hash:
        raise HTTPException(status_code=400, detail="Check first. Nothing was changed.")
    counts, found, boxes = _recount_args(payload)
    return {"status": "ok", **_commit(db, lambda: apply_count(
        db, payload.code, counts, found, boxes, "", payload.plan_hash, _actor(user), (user.role or "").upper(),
        user.id, kind="Recount", enforce_limit=False, after=recount_flag(db, user.id)), "recount")}


# ------------------------------------------------------------------------------------------------- F4: Move
@router.post("/api/floor/move/preview", dependencies=[Depends(require_floor_worker)])
def floor_move_preview(payload: FloorMapPayload, db: Session = Depends(get_db)):
    from app.box_stock import plan_move
    from app.stock_scan import find_location
    return plan_move(db, find_location(db, payload.code), payload.boxes)


@router.post("/api/floor/move/apply")
def floor_move_apply(payload: FloorMapPayload, db: Session = Depends(get_db),
                     user: WarehouseUser = Depends(require_floor_worker)):
    from app.box_stock import apply_move
    if not payload.plan_hash:
        raise HTTPException(status_code=400, detail="Check first. Nothing was changed.")
    return {"status": "ok", **_commit(db, lambda: apply_move(db, payload.code, payload.boxes, "", payload.plan_hash,
                                                              _actor(user), user.id), "move")}


# ------------------------------------------------------------------------------------------------- review flags
class ReviewedPayload(BaseModel):
    note: Optional[str] = Field(None, max_length=500)


@router.get("/api/review-flags", dependencies=[Depends(require_user)])
def review_flags(db: Session = Depends(get_db)):
    """READ ONLY: open flags, newest first."""
    from app.floor_stock import open_flags
    return open_flags(db)


@router.post("/api/review-flags/{flag_id}/reviewed")
def review_flag_reviewed(flag_id: int, payload: ReviewedPayload, db: Session = Depends(get_db),
                         user: WarehouseUser = Depends(require_supervisor)):
    from app.floor_stock import mark_reviewed
    return {"status": "ok", **_commit(db, lambda: mark_reviewed(db, flag_id, payload.note, user.id), "review")}
