"""Boxes (LPN) endpoints and the /boxes page. Logic: app/boxes.py. Labels: app/box_labels.py.

  GET  /boxes                         Label boxes page (ADMIN or MANAGER)
  GET  /api/boxes/spot?code=          a spot, its rows (qty, in boxes, free) and its boxes (ADMIN or MANAGER, read only)
  POST /api/boxes/label/preview       plan the boxes (changes nothing)
  POST /api/boxes/label/apply         create exactly the previewed boxes (no stock change, LABELLED events)
  POST /api/boxes/labels.pdf          print labels: first print recorded, a reprint needs a reason
  GET  /api/boxes/lookup?q=           one box: contents, spot, state, last events, check flags (any logged-in user)
  POST /api/boxes/blank               create 1-1000 BLANK boxes for blank labels; returns the exact numbers
  GET  /api/boxes/blank/unprinted     BLANK boxes whose label was never printed
  POST /api/boxes/void                spoiled / lost blank labels -> VOID (reason required, final)
  GET  /move                          Move boxes page (ADMIN or MANAGER)
  POST /api/move/preview              scanned boxes -> a spot: each line from -> to (changes nothing)
  POST /api/move/apply                exactly the previewed move: MOVE_OUT / MOVE_IN, box location, MOVED event
"""
import os
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import get_optional_user, require_supervisor, require_user
from app.database import get_db
from app.models import WarehouseUser

router = APIRouter()
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


class BoxLinePayload(BaseModel):
    item_id: Any = None
    qty: Any = None


class BoxSpec(BaseModel):
    lines: List[BoxLinePayload] = []


class LabelBoxesPayload(BaseModel):
    """Preview without plan_hash; apply with the preview's plan_hash."""
    code: str = Field(..., max_length=200)
    boxes: List[BoxSpec] = []
    note: Optional[str] = Field(None, max_length=150)
    plan_hash: Optional[str] = None


class MovePayload(BaseModel):
    """Move: preview without plan_hash; apply with the preview's plan_hash."""
    code: str = Field(..., max_length=200)                       # the new spot
    boxes: List[str] = Field(default_factory=list, max_length=200)
    note: Optional[str] = Field(None, max_length=150)
    plan_hash: Optional[str] = None


class PrintBoxLabelsPayload(BaseModel):
    codes: List[str] = Field(default_factory=list, max_length=1000)
    reason: Optional[str] = Field(None, max_length=200)
    size: Optional[str] = Field(None, max_length=20)      # "4x2" (default) or "6240" (Avery sheet)
    start: Optional[Any] = None                           # Avery 6240: first label position 1-30


class BlankBoxesPayload(BaseModel):
    count: Any = None                                      # 1 .. 1000
    note: Optional[str] = Field(None, max_length=150)


class VoidBoxesPayload(BaseModel):
    codes: List[str] = Field(default_factory=list, max_length=1000)
    reason: Optional[str] = Field(None, max_length=200)


def _specs(payload: LabelBoxesPayload) -> list:
    return [{"lines": [ln.model_dump() for ln in b.lines]} for b in payload.boxes]


@router.get("/boxes", include_in_schema=False)
def boxes_page(request: Request, db: Session = Depends(get_db)):
    user = get_optional_user(request, db)
    if not user:
        return RedirectResponse(url="/login?next=/boxes", status_code=302)
    if user.role not in ("ADMIN", "MANAGER"):
        return RedirectResponse(url="/", status_code=302)
    return FileResponse(os.path.join(STATIC_DIR, "boxes.html"))


@router.get("/move", include_in_schema=False)
def move_page(request: Request, db: Session = Depends(get_db)):
    user = get_optional_user(request, db)
    if not user:
        return RedirectResponse(url="/login?next=/move", status_code=302)
    if user.role not in ("ADMIN", "MANAGER"):
        return RedirectResponse(url="/", status_code=302)
    return FileResponse(os.path.join(STATIC_DIR, "move.html"))


@router.post("/api/move/preview", dependencies=[Depends(require_supervisor)])
def move_preview(payload: MovePayload, db: Session = Depends(get_db)):
    from app.box_stock import plan_move
    from app.stock_scan import find_location
    return plan_move(db, find_location(db, payload.code), payload.boxes)


@router.post("/api/move/apply")
def move_apply(payload: MovePayload, db: Session = Depends(get_db), user: WarehouseUser = Depends(require_supervisor)):
    from app.box_stock import apply_move
    if not payload.plan_hash:
        raise HTTPException(status_code=400, detail="Preview first. Nothing was changed.")
    actor = ((user.full_name or "").strip() or user.username)[:100]   # same as main._actor_name
    try:
        result = apply_move(db, payload.code, payload.boxes, payload.note, payload.plan_hash, actor, user.id)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="The move conflicts with existing data. Nothing was changed.")
    return {"status": "ok", **result}


@router.get("/api/boxes/spot", dependencies=[Depends(require_supervisor)])
def boxes_spot(code: str = Query(..., max_length=200), db: Session = Depends(get_db)):
    from app.boxes import spot_view
    return spot_view(db, code)


@router.post("/api/boxes/label/preview", dependencies=[Depends(require_supervisor)])
def label_preview(payload: LabelBoxesPayload, db: Session = Depends(get_db)):
    from app.boxes import plan_label
    from app.stock_scan import find_location
    return plan_label(db, find_location(db, payload.code), _specs(payload))


@router.post("/api/boxes/label/apply")
def label_apply(payload: LabelBoxesPayload, db: Session = Depends(get_db),
                user: WarehouseUser = Depends(require_supervisor)):
    from app.boxes import apply_label
    if not payload.plan_hash:
        raise HTTPException(status_code=400, detail="Preview first. Nothing was changed.")
    try:
        result = apply_label(db, payload.code, _specs(payload), payload.note, payload.plan_hash, user.id)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="The boxes conflict with existing data and were not saved.")
    return {"status": "ok", **result}


@router.post("/api/boxes/labels.pdf")
def box_labels_pdf(payload: PrintBoxLabelsPayload, db: Session = Depends(get_db),
                   user: WarehouseUser = Depends(require_supervisor)):
    from app.box_labels import BOX_LABEL_SIZES, build_box_labels_pdf
    from app.boxes import boxes_for_print
    from app.label_sheets import parse_start
    size = "".join(str(payload.size or "4x2").split()).lower().replace("avery", "")
    if size not in BOX_LABEL_SIZES:
        raise HTTPException(status_code=400, detail=f"Label size must be one of {', '.join(BOX_LABEL_SIZES)}.")
    try:
        start = parse_start(payload.start)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if start != 1 and size != "6240":
        raise HTTPException(status_code=400, detail="Start position is only for Avery 6240 sheets.")
    try:
        views, flags = boxes_for_print(db, payload.codes, payload.reason, user.id)
        pdf = build_box_labels_pdf(views, flags, size=size, start=start)   # before commit: a failure records nothing
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    blank = all(v.get("state") == "BLANK" for v in views)
    name = (views[0]["code"] if len(views) == 1 else
            f"{len(views)}_{'blank' if blank else 'boxes'}_{views[0]['code']}-{views[-1]['code']}")
    name += "_avery6240" if size == "6240" else ""
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="box_labels_{name}.pdf"',
                             "Cache-Control": "no-store"})


@router.get("/api/boxes/lookup", dependencies=[Depends(require_user)])
def box_lookup(q: str = Query(..., max_length=200), db: Session = Depends(get_db)):
    """READ ONLY."""
    from app.boxes import box_view, find_box
    return box_view(db, find_box(db, q))


def _commit(db: Session, fn):
    try:
        result = fn()
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="This conflicts with existing data. Nothing was changed.")
    return result


@router.post("/api/boxes/blank")
def blank_create(payload: BlankBoxesPayload, db: Session = Depends(get_db),
                 user: WarehouseUser = Depends(require_supervisor)):
    """Creates the BLANK boxes (BLANK_CREATED events). Printing them is a separate call to /api/boxes/labels.pdf, which
    records LABEL_PRINTED; numbers not printed yet stay listed in /api/boxes/blank/unprinted."""
    from app.boxes import create_blank_boxes
    return {"status": "ok", **_commit(db, lambda: create_blank_boxes(db, payload.count, payload.note, user.id))}


@router.get("/api/boxes/blank/unprinted", dependencies=[Depends(require_supervisor)])
def blank_unprinted(db: Session = Depends(get_db)):
    from app.boxes import unprinted_blanks
    return unprinted_blanks(db)


@router.post("/api/boxes/void")
def blank_void(payload: VoidBoxesPayload, db: Session = Depends(get_db),
               user: WarehouseUser = Depends(require_supervisor)):
    from app.boxes import void_blank_boxes
    return {"status": "ok", **_commit(db, lambda: void_blank_boxes(db, payload.codes, payload.reason, user.id))}
