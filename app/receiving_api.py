"""
Part 2 receiving: LPN labels, receipts, box scan, finish, approval, put-away. Allbirds (Part 1) is never touched.
Pages: /lpn (labels), /receiving (receipts), /receiving/<id> (one receipt), /putaway.
"""
import os
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth import get_optional_user, require_supervisor, require_user
from app.database import get_db
from app.models import Lpn, LpnLabelBatch, WarehouseUser

router = APIRouter()
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


def actor_name(user: WarehouseUser) -> str:
    """Name written to stock_movements.staff_name: the LOGGED-IN user, never a client-typed name."""
    return ((user.full_name or "").strip() or user.username)[:100]


def _page(request: Request, db: Session, filename: str, supervisor_only: bool = False):
    user = get_optional_user(request, db)
    if not user:
        return RedirectResponse(url=f"/login?next={request.url.path}", status_code=302)
    if supervisor_only and (user.role or "").upper() not in ("ADMIN", "MANAGER"):
        return RedirectResponse(url="/", status_code=302)
    return FileResponse(os.path.join(STATIC_DIR, filename))


# ----------------------------------------------------------------------------- 1. LPN labels
class LpnIssuePayload(BaseModel):
    count: int


@router.get("/lpn", include_in_schema=False)
def lpn_page(request: Request, db: Session = Depends(get_db)):
    return _page(request, db, "lpn.html", supervisor_only=True)


@router.post("/api/lpn/batches")
def issue_lpn_batch(payload: LpnIssuePayload, db: Session = Depends(get_db),
                    user: WarehouseUser = Depends(require_supervisor)):
    """Issue the next `count` LPN numbers, recorded as PRINTED (printed, not used)."""
    from app.lpn import issue_range, lpn_code
    batch = issue_range(db, payload.count, user.id)
    db.commit()
    return {"id": batch.id, "first": lpn_code(batch.first_no), "last": lpn_code(batch.last_no),
            "count": batch.last_no - batch.first_no + 1}


@router.get("/api/lpn/batches")
def list_lpn_batches(db: Session = Depends(get_db), user: WarehouseUser = Depends(require_supervisor)):
    from app.lpn import lpn_code
    counts = {}
    for batch_id, status, n in db.query(Lpn.batch_id, Lpn.status, func.count(Lpn.id)).group_by(Lpn.batch_id, Lpn.status):
        counts.setdefault(batch_id, {})[status] = n
    names = dict(db.query(WarehouseUser.id, WarehouseUser.full_name))
    return [{"id": b.id, "first": lpn_code(b.first_no), "last": lpn_code(b.last_no),
             "count": b.last_no - b.first_no + 1, "created_at": b.created_at, "created_by": names.get(b.created_by),
             "printed_not_used": counts.get(b.id, {}).get("PRINTED", 0), "used": counts.get(b.id, {}).get("USED", 0),
             "void": counts.get(b.id, {}).get("VOID", 0)}
            for b in db.query(LpnLabelBatch).order_by(LpnLabelBatch.id.desc()).limit(200)]


@router.get("/api/lpn/batches/{batch_id}/labels.pdf")
def lpn_batch_labels(batch_id: int, db: Session = Depends(get_db), user: WarehouseUser = Depends(require_supervisor)):
    """4x6 LPN labels of one batch (only numbers still PRINTED, so a used number is never printed twice)."""
    from app.location_labels import build_lpn_labels_pdf, label_settings
    batch = db.get(LpnLabelBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found.")
    codes = [c for (c,) in db.query(Lpn.code).filter(Lpn.batch_id == batch_id, Lpn.status == "PRINTED").order_by(Lpn.number)]
    if not codes:
        raise HTTPException(status_code=404, detail="Every number of this batch is used or void. Nothing to print.")
    width, height, _, _ = label_settings()
    pdf = build_lpn_labels_pdf(codes, width, height)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="lpn_{codes[0]}_{codes[-1]}_{len(codes)}.pdf"'})


@router.get("/api/lpn/{code}")
def lpn_status(code: str, db: Session = Depends(get_db), user: WarehouseUser = Depends(require_user)):
    """Can this scanned number go on a box? 400 not an LPN, 404 never issued, 409 already used / void."""
    from app.lpn import get_usable_lpn
    lpn = get_usable_lpn(db, code)
    return {"code": lpn.code, "status": lpn.status, "usable": True}

