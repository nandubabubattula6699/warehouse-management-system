"""
Part 2 receiving: LPN labels, receipts, box scan, finish, approval, put-away. Allbirds (Part 1) is never touched.
Pages: /lpn (labels), /receiving (receipts), /receiving/<id> (one receipt), /putaway.
"""
import os
from typing import List, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.access import require_part_write
from app.auth import get_optional_user, require_supervisor, require_user
from app.database import get_db
from app.models import Lpn, LpnLabelBatch, Receipt, ReceiptFile, WarehouseUser

router = APIRouter()
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


# Everything these pages CHANGE is Part 2 (LPNs, receipts, boxes, approval into R-RECV, put-away to Part 2 spots).
# A user whose assigned zone is Part 1 only gets 403 on every change; reading is not limited.
def part2_user(user: WarehouseUser = Depends(require_user)) -> WarehouseUser:
    require_part_write(user, "PART_2", what="Receiving (Part 2)")
    return user


def part2_supervisor(user: WarehouseUser = Depends(require_supervisor)) -> WarehouseUser:
    require_part_write(user, "PART_2", what="Receiving (Part 2)")
    return user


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
                    user: WarehouseUser = Depends(part2_supervisor)):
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
             "printed_at": b.printed_at, "printed_by": names.get(b.printed_by),
             "printed_not_used": counts.get(b.id, {}).get("PRINTED", 0), "used": counts.get(b.id, {}).get("USED", 0),
             "void": counts.get(b.id, {}).get("VOID", 0)}
            for b in db.query(LpnLabelBatch).order_by(LpnLabelBatch.id.desc()).limit(200)]


@router.post("/api/lpn/batches/{batch_id}/print")
def lpn_batch_labels(batch_id: int, db: Session = Depends(get_db), user: WarehouseUser = Depends(part2_supervisor)):
    """The 4x6 labels of one batch, handed out ONCE (who / when recorded). Afterwards: reprint single numbers."""
    from app.location_labels import build_lpn_labels_pdf, label_settings
    from app.lpn import print_batch_once
    codes = print_batch_once(db, batch_id, user.id)
    width, height, _, _ = label_settings()
    pdf = build_lpn_labels_pdf(codes, width, height)
    db.commit()
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="lpn_{codes[0]}_{codes[-1]}_{len(codes)}.pdf"'})


class LpnReprintPayload(BaseModel):
    codes: List[str]
    reason: str


@router.post("/api/lpn/reprint")
def lpn_reprint(payload: LpnReprintPayload, db: Session = Depends(get_db),
                user: WarehouseUser = Depends(part2_supervisor)):
    """Reprint specific printed, never-used numbers (reason required; recorded per number). Labels say REPRINT."""
    from app.location_labels import build_lpn_labels_pdf, label_settings
    from app.lpn import reprint
    codes = reprint(db, payload.codes, payload.reason, user.id)
    width, height, _, _ = label_settings()
    pdf = build_lpn_labels_pdf(codes, width, height, reprint=True)
    db.commit()
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="lpn_REPRINT_{codes[0]}_{len(codes)}.pdf"'})


class LpnVoidPayload(BaseModel):
    reason: str


@router.post("/api/lpn/{code}/void")
def void_lpn_label(code: str, payload: LpnVoidPayload, db: Session = Depends(get_db),
                   user: WarehouseUser = Depends(part2_supervisor)):
    """Burn a printed, never-used LPN (reason, who, when stored). Used or void numbers are refused."""
    from app.lpn import void_lpn
    lpn = void_lpn(db, code, payload.reason, user.id)
    db.commit()
    return {"code": lpn.code, "status": lpn.status, "void_reason": lpn.void_reason}


@router.get("/api/lpn/{code}")
def lpn_status(code: str, db: Session = Depends(get_db), user: WarehouseUser = Depends(require_user)):
    """Can this scanned number go on a box? 400 not an LPN, 404 never issued, 409 already used / void."""
    from app.lpn import get_usable_lpn
    lpn = get_usable_lpn(db, code)
    return {"code": lpn.code, "status": lpn.status, "usable": True}



# ----------------------------------------------------------------------------- 2. Receipts
class ReceiptCreatePayload(BaseModel):
    po_number: str


class ReceiptFilePayload(BaseModel):
    kind: str                 # PACKING_LIST | BOL
    filename: str
    data_base64: str          # data URL or plain base64
    content_type: Optional[str] = None


def _decode_b64(value: str) -> bytes:
    import base64
    try:
        return base64.b64decode((value or "").split(",")[-1], validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="The file could not be read (bad upload). Nothing was saved.")


def _user_names(db: Session) -> dict:
    return dict(db.query(WarehouseUser.id, WarehouseUser.full_name))


def receipt_detail(db: Session, receipt: Receipt) -> dict:
    from app.receipts import box_rows, expected_lines
    names = _user_names(db)
    files = (db.query(ReceiptFile.id, ReceiptFile.kind, ReceiptFile.filename, ReceiptFile.size_bytes,
                      ReceiptFile.uploaded_at, ReceiptFile.uploaded_by)
             .filter(ReceiptFile.receipt_id == receipt.id).order_by(ReceiptFile.id).all())
    expected = expected_lines(db, receipt.id)
    boxes = box_rows(db, receipt.id)
    return {
        "id": receipt.id, "po_number": receipt.po_number, "receipt_date": receipt.receipt_date, "status": receipt.status,
        "created_at": receipt.created_at, "created_by": names.get(receipt.created_by),
        "finished_at": receipt.finished_at, "finished_by": names.get(receipt.finished_by),
        "approved_at": receipt.approved_at, "approved_by": names.get(receipt.approved_by),
        "accepted_differences": receipt.accepted_differences, "approval_note": receipt.approval_note,
        "files": [{"id": f.id, "kind": f.kind, "filename": f.filename, "size_bytes": f.size_bytes,
                   "uploaded_at": f.uploaded_at, "uploaded_by": names.get(f.uploaded_by)} for f in files],
        "expected": [{"style": e.style, "color": e.color, "size": e.size, "qty": e.qty} for e in expected],
        "expected_pieces": sum(e.qty for e in expected),
        "boxes": boxes, "box_count": len(boxes), "received_pieces": sum(b["pieces"] for b in boxes),
    }


@router.get("/receiving", include_in_schema=False)
def receiving_page(request: Request, db: Session = Depends(get_db)):
    return _page(request, db, "receiving.html")


@router.get("/receiving/{receipt_id}", include_in_schema=False)
def receipt_page(receipt_id: int, request: Request, db: Session = Depends(get_db)):
    return _page(request, db, "receipt.html")


@router.post("/api/receipts")
def start_receipt(payload: ReceiptCreatePayload, db: Session = Depends(get_db), user: WarehouseUser = Depends(part2_user)):
    """Start a receipt: the PO number; the date is today (database clock)."""
    from app.receipts import create_receipt
    receipt = create_receipt(db, payload.po_number, user.id)
    db.commit()
    db.refresh(receipt)
    return receipt_detail(db, receipt)


@router.get("/api/receipts")
def list_receipts(status: Optional[str] = Query(None), db: Session = Depends(get_db),
                  user: WarehouseUser = Depends(require_user)):
    from app.models import ReceiptBox
    q = db.query(Receipt)
    if status:
        q = q.filter(Receipt.status == status.strip().upper())
    boxes = dict(db.query(ReceiptBox.receipt_id, func.count(ReceiptBox.id)).filter(ReceiptBox.removed_at.is_(None))
                 .group_by(ReceiptBox.receipt_id))
    names = _user_names(db)
    return [{"id": r.id, "po_number": r.po_number, "receipt_date": r.receipt_date, "status": r.status,
             "created_by": names.get(r.created_by), "boxes": boxes.get(r.id, 0)}
            for r in q.order_by(Receipt.id.desc()).limit(200)]


@router.get("/api/receipts/{receipt_id}")
def get_receipt_detail(receipt_id: int, db: Session = Depends(get_db), user: WarehouseUser = Depends(require_user)):
    from app.receipts import get_receipt
    return receipt_detail(db, get_receipt(db, receipt_id))


@router.post("/api/receipts/{receipt_id}/files")
def upload_receipt_file(receipt_id: int, payload: ReceiptFilePayload, db: Session = Depends(get_db),
                        user: WarehouseUser = Depends(part2_user)):
    """Packing list (CSV / XLSX, parsed into expected lines; refused if unreadable) or BOL (kept as attachment)."""
    from app.receipts import add_file, get_receipt
    receipt = get_receipt(db, receipt_id, for_update=True)
    result = add_file(db, receipt, (payload.kind or "").strip().upper(), payload.filename, payload.content_type,
                      _decode_b64(payload.data_base64), user.id)
    db.commit()
    return result


@router.get("/api/receipts/{receipt_id}/files/{file_id}")
def download_receipt_file(receipt_id: int, file_id: int, db: Session = Depends(get_db),
                          user: WarehouseUser = Depends(require_user)):
    f = db.query(ReceiptFile).filter(ReceiptFile.id == file_id, ReceiptFile.receipt_id == receipt_id).first()
    if not f:
        raise HTTPException(status_code=404, detail="File not found.")
    safe = "".join(ch for ch in f.filename if ch.isalnum() or ch in "._- ")[:120] or "file"
    return Response(content=f.data, media_type=f.content_type,
                    headers={"Content-Disposition": f'attachment; filename="{safe}"'})


# ----------------------------------------------------------------------------- 3. Box scan
class PhotoReadPayload(BaseModel):
    image_data: str           # data URL of the box photo


class BoxLinePayload(BaseModel):
    style: Optional[str] = None
    color: Optional[str] = None
    size: Optional[str] = None
    qty: Optional[Union[int, str]] = None


class BoxConfirmPayload(BaseModel):
    lpn: str
    method: str               # PHOTO | MANUAL
    lines: List[BoxLinePayload]
    image_data: Optional[str] = None
    vision_result: Optional[dict] = None


@router.post("/api/receipts/{receipt_id}/photo-read")
def read_photo(receipt_id: int, payload: PhotoReadPayload, db: Session = Depends(get_db),
               user: WarehouseUser = Depends(part2_user)):
    """READ ONLY: the photo reader's style / color / size / qty for a box photo (nothing is saved yet)."""
    from app.receipts import get_receipt, read_box_photo, require_open
    require_open(get_receipt(db, receipt_id))
    return read_box_photo(payload.image_data)


@router.post("/api/receipts/{receipt_id}/boxes")
def confirm_receipt_box(receipt_id: int, payload: BoxConfirmPayload, db: Session = Depends(get_db),
                        user: WarehouseUser = Depends(part2_user)):
    """Confirm one box: its rows, the photo (if any); the LPN becomes USED. All or nothing."""
    from app.receipts import confirm_box, get_receipt
    receipt = get_receipt(db, receipt_id, for_update=True)
    photo, photo_type = None, None
    if payload.image_data:
        photo = _decode_b64(payload.image_data)
        if payload.image_data.startswith("data:") and ";" in payload.image_data:
            photo_type = payload.image_data[5:payload.image_data.index(";")]
    result = confirm_box(db, receipt, payload.lpn, payload.method, [line.model_dump() for line in payload.lines], user.id,
                         photo=photo, photo_type=photo_type, vision_result=payload.vision_result)
    db.commit()
    return result


@router.get("/api/receipts/{receipt_id}/boxes/{box_id}/photo")
def box_photo(receipt_id: int, box_id: int, db: Session = Depends(get_db), user: WarehouseUser = Depends(require_user)):
    from app.models import ReceiptBox
    box = db.query(ReceiptBox).filter(ReceiptBox.id == box_id, ReceiptBox.receipt_id == receipt_id).first()
    if not box or box.photo is None:
        raise HTTPException(status_code=404, detail="No photo for this box.")
    return Response(content=box.photo, media_type=box.photo_content_type or "image/jpeg")


# ----------------------------------------------------------------------------- 4. Finish, compare, report
@router.get("/api/receipts/{receipt_id}/compare")
def receipt_compare(receipt_id: int, db: Session = Depends(get_db), user: WarehouseUser = Depends(require_user)):
    from app.receipts import compare, get_receipt
    get_receipt(db, receipt_id)
    return compare(db, receipt_id)


@router.post("/api/receipts/{receipt_id}/finish")
def finish(receipt_id: int, db: Session = Depends(get_db), user: WarehouseUser = Depends(part2_user)):
    """Close the receipt for scanning (who / when recorded). Stock does not change until a supervisor approves."""
    from app.receipts import finish_receipt, get_receipt
    receipt = get_receipt(db, receipt_id, for_update=True)
    finish_receipt(db, receipt, user.id)
    db.commit()
    db.refresh(receipt)
    return receipt_detail(db, receipt)


@router.get("/api/receipts/{receipt_id}/report.xlsx")
def receipt_report(receipt_id: int, db: Session = Depends(get_db), user: WarehouseUser = Depends(require_user)):
    from app.receipts import get_receipt, report_xlsx
    receipt = get_receipt(db, receipt_id)
    safe_po = "".join(ch for ch in receipt.po_number if ch.isalnum() or ch in "-_")[:40] or "PO"
    return Response(content=report_xlsx(db, receipt),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="receipt_{receipt.id}_{safe_po}.xlsx"'})


# ----------------------------------------------------------------------------- 5. Approve
class ApprovePayload(BaseModel):
    accept_differences: bool = False
    note: Optional[str] = None


@router.post("/api/receipts/{receipt_id}/approve")
def approve(receipt_id: int, payload: ApprovePayload, db: Session = Depends(get_db),
            user: WarehouseUser = Depends(part2_supervisor)):
    """Supervisor: add every box row to Part 2 stock at R-RECV (RECEIPT movements). All or nothing."""
    from app.receipts import approve_receipt, get_receipt
    receipt = get_receipt(db, receipt_id, for_update=True)
    result = approve_receipt(db, receipt, user.id, actor_name(user), payload.accept_differences, payload.note)
    db.commit()
    db.refresh(receipt)
    return {**receipt_detail(db, receipt), "approved": result}


# ----------------------------------------------------------------------------- 6. Put-away
class PutawayPayload(BaseModel):
    lpn: str
    location: str             # scanned location label (QR link, Code 128 code or typed)


@router.get("/putaway", include_in_schema=False)
def putaway_page(request: Request, db: Session = Depends(get_db)):
    return _page(request, db, "putaway.html")


@router.get("/api/putaway/lpn/{code}")
def putaway_check(code: str, db: Session = Depends(get_db), user: WarehouseUser = Depends(require_user)):
    """READ ONLY: the scanned box, its rows and whether it can be put away now."""
    from app.receipts import find_lpn, putaway_box
    info = putaway_box(db, find_lpn(db, code).id)
    info["ready"] = info["receipt_status"] == "APPROVED" and not info["putaway_location"]
    return info


@router.post("/api/putaway")
def do_putaway(payload: PutawayPayload, db: Session = Depends(get_db), user: WarehouseUser = Depends(part2_user)):
    """Move one box from R-RECV to the scanned storage spot (recorded PUTAWAY_OUT / PUTAWAY_IN). All or nothing."""
    from app.receipts import putaway
    result = putaway(db, payload.lpn, payload.location, user.id, actor_name(user))
    db.commit()
    return result


# ----------------------------------------------------------------------------- Box edit / remove (OPEN only)
class BoxEditPayload(BaseModel):
    lines: List[BoxLinePayload]


class BoxRemovePayload(BaseModel):
    reason: Optional[str] = None


@router.put("/api/receipts/{receipt_id}/boxes/{box_id}")
def edit_receipt_box(receipt_id: int, box_id: int, payload: BoxEditPayload, db: Session = Depends(get_db),
                     user: WarehouseUser = Depends(part2_user)):
    """Replace a box's rows while the receipt is OPEN (old rows kept, change recorded)."""
    from app.receipts import edit_box, get_receipt
    receipt = get_receipt(db, receipt_id, for_update=True)
    result = edit_box(db, receipt, box_id, [line.model_dump() for line in payload.lines], user.id)
    db.commit()
    return result


@router.post("/api/receipts/{receipt_id}/boxes/{box_id}/remove")
def remove_receipt_box(receipt_id: int, box_id: int, payload: BoxRemovePayload, db: Session = Depends(get_db),
                       user: WarehouseUser = Depends(part2_user)):
    """Remove a box while the receipt is OPEN: kept on record as removed; its LPN goes back to PRINTED."""
    from app.receipts import get_receipt, remove_box
    receipt = get_receipt(db, receipt_id, for_update=True)
    result = remove_box(db, receipt, box_id, user.id, payload.reason)
    db.commit()
    return result
