"""
Part 2 receiving logic (receipts, packing lists, boxes, finish, approval, put-away). Allbirds is never touched.

Stock changes only at approval (RECEIPT movements into R-RECV) and put-away (PUTAWAY_OUT / PUTAWAY_IN), each recorded
under the logged-in user. Everything else (receipts, files, boxes) is its own record with who and when.
"""
import csv
import io
import re
from collections import OrderedDict

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import Receipt, ReceiptExpectedLine, ReceiptFile

MAX_FILE_BYTES = 10 * 1024 * 1024
DEFAULT_COLOR, DEFAULT_SIZE = "STANDARD", "OS"

# Packing-list header words (lower case, letters and digits only). The first row (of the first 30) that has a style
# column and a quantity column is the header.
HEADER_WORDS = {
    "style": ("style", "styleno", "stylenumber", "stylecode", "sku", "item", "itemno", "itemnumber", "itemcode",
              "article", "articleno", "model", "modelno", "productcode", "partno"),
    "color": ("color", "colour", "col", "colorway", "colourway", "colorname", "colourname"),
    "size": ("size", "sz", "sizes"),
    "qty": ("qty", "quantity", "pcs", "pieces", "units", "unit", "totalqty", "totalpcs", "totalpieces", "qtypcs",
            "totalunits", "shipqty", "shippedqty"),
}


def _norm_header(value) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _clean(value) -> str:
    return " ".join(str(value if value is not None else "").split()).upper()


def _rows_from_file(data: bytes, filename: str):
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            raise HTTPException(status_code=400, detail="The packing list is not a readable .xlsx file. Nothing was saved.")
        for ws in wb.worksheets:  # the first sheet that has a recognisable header
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            if _find_header(rows)[0] is not None:
                return rows
        return []
    if name.endswith((".csv", ".txt")):
        for enc in ("utf-8-sig", "cp1252"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        return [row for row in csv.reader(io.StringIO(text), dialect)]
    raise HTTPException(status_code=400, detail="Packing list must be .csv or .xlsx. Nothing was saved.")


def _find_header(rows):
    for i, row in enumerate(rows[:30]):
        cols = {}
        heads = [_norm_header(cell) for cell in row]
        for exact in (True, False):  # exact words first ("Qty"), then headers starting with one ("Quantity (pcs)")
            for j, h in enumerate(heads):
                for key, words in HEADER_WORDS.items():
                    if key not in cols and h and (h in words if exact else h.startswith(words)):
                        cols[key] = j
        if "style" in cols and "qty" in cols:
            return i, cols
    return None, {}


def parse_packing_list(data: bytes, filename: str) -> dict:
    """Packing list -> expected lines per style / color / size (summed). Refuses (400) when the header can't be found
    or any quantity is not a whole number >= 0; nothing is guessed. Lines without a style or with qty 0 are skipped
    and counted. Missing color = STANDARD, missing size = OS (the app's usual defaults)."""
    rows = _rows_from_file(data, filename)
    header_at, cols = _find_header(rows)
    if header_at is None:
        raise HTTPException(status_code=400, detail=(
            "No header found in the first 30 rows: the packing list needs a style column (Style / SKU / Item) and a "
            "quantity column (Qty / Quantity / Pcs / Units). Nothing was saved."))
    lines, errors, skipped = OrderedDict(), [], 0
    cell = lambda r, k: r[cols[k]] if k in cols and cols[k] < len(r) else None  # noqa: E731
    for n, row in enumerate(rows[header_at + 1:], start=header_at + 2):
        style = _clean(cell(row, "style"))
        raw_qty = cell(row, "qty")
        if not style:
            skipped += 1
            continue
        if raw_qty is None or str(raw_qty).strip() == "":
            skipped += 1
            continue
        try:
            q = float(str(raw_qty).replace(",", "").strip())
        except ValueError:
            errors.append(f"Row {n} ({style}): quantity '{raw_qty}' is not a number")
            continue
        if q != int(q) or q < 0:
            errors.append(f"Row {n} ({style}): quantity {raw_qty} must be a whole number of 0 or more")
            continue
        if q == 0:
            skipped += 1
            continue
        key = (style, _clean(cell(row, "color")) or DEFAULT_COLOR, _clean(cell(row, "size")) or DEFAULT_SIZE)
        lines[key] = lines.get(key, 0) + int(q)
    if errors:
        raise HTTPException(status_code=400, detail="Packing list not saved: " + "; ".join(errors[:10])
                            + (f" (and {len(errors) - 10} more)" if len(errors) > 10 else ""))
    if not lines:
        raise HTTPException(status_code=400, detail="The packing list has no lines with a style and a quantity. Nothing was saved.")
    return {"lines": [{"style": s, "color": c, "size": z, "qty": q} for (s, c, z), q in lines.items()],
            "header_row": header_at + 1, "columns": sorted(cols), "skipped_rows": skipped}


def get_receipt(db: Session, receipt_id: int, for_update: bool = False) -> Receipt:
    q = db.query(Receipt).filter(Receipt.id == receipt_id)
    receipt = q.with_for_update().first() if for_update else q.first()
    if not receipt:
        raise HTTPException(status_code=404, detail="Receipt not found.")
    return receipt


def require_open(receipt: Receipt):
    if receipt.status != "OPEN":
        raise HTTPException(status_code=409, detail=f"Receipt {receipt.id} (PO {receipt.po_number}) is {receipt.status}: "
                                                    "nothing can be added any more.")


def create_receipt(db: Session, po_number: str, user_id: int) -> Receipt:
    po = " ".join((po_number or "").split())
    if not po:
        raise HTTPException(status_code=400, detail="Enter the PO number.")
    if len(po) > 60:
        raise HTTPException(status_code=400, detail="PO number is too long (max 60 characters).")
    receipt = Receipt(po_number=po.upper(), created_by=user_id)
    db.add(receipt)
    db.flush()
    return receipt


def add_file(db: Session, receipt: Receipt, kind: str, filename: str, content_type: str, data: bytes, user_id: int) -> dict:
    """Store a packing list or BOL. A packing list must parse cleanly first; its lines become the expected lines.
    Files are never deleted: a newer packing list replaces the expected lines but the old file and its lines stay."""
    require_open(receipt)
    if kind not in ("PACKING_LIST", "BOL"):
        raise HTTPException(status_code=400, detail="File kind must be PACKING_LIST or BOL.")
    if not data or len(data) > MAX_FILE_BYTES:
        raise HTTPException(status_code=400, detail="The file is empty or larger than 10 MB. Nothing was saved.")
    parsed = parse_packing_list(data, filename) if kind == "PACKING_LIST" else None
    f = ReceiptFile(receipt_id=receipt.id, kind=kind, filename=(filename or "file")[:255],
                    content_type=(content_type or "application/octet-stream")[:120], size_bytes=len(data), data=data,
                    uploaded_by=user_id)
    db.add(f)
    db.flush()
    out = {"file_id": f.id, "kind": kind, "filename": f.filename, "size_bytes": f.size_bytes}
    if parsed:
        db.add_all([ReceiptExpectedLine(receipt_id=receipt.id, file_id=f.id, **line) for line in parsed["lines"]])
        db.flush()
        out.update(lines=len(parsed["lines"]), pieces=sum(x["qty"] for x in parsed["lines"]),
                   header_row=parsed["header_row"], columns=parsed["columns"], skipped_rows=parsed["skipped_rows"])
    return out


def current_packing_list(db: Session, receipt_id: int):
    return (db.query(ReceiptFile).filter(ReceiptFile.receipt_id == receipt_id, ReceiptFile.kind == "PACKING_LIST")
            .order_by(ReceiptFile.id.desc()).first())


def expected_lines(db: Session, receipt_id: int) -> list:
    pl = current_packing_list(db, receipt_id)
    if not pl:
        return []
    return (db.query(ReceiptExpectedLine).filter(ReceiptExpectedLine.file_id == pl.id)
            .order_by(ReceiptExpectedLine.style, ReceiptExpectedLine.color, ReceiptExpectedLine.size).all())


def box_rows(db: Session, receipt_id: int) -> list:
    """Every box of a receipt with its LPN, lines, pieces and put-away spot (for pages and the report)."""
    from app.models import Location, Lpn, ReceiptBox, ReceiptBoxLine, WarehouseUser
    names = dict(db.query(WarehouseUser.id, WarehouseUser.full_name))
    locs = dict(db.query(Location.id, Location.code))
    out = []
    boxes = (db.query(ReceiptBox, Lpn.code).join(Lpn, Lpn.id == ReceiptBox.lpn_id)
             .filter(ReceiptBox.receipt_id == receipt_id, ReceiptBox.removed_at.is_(None)).order_by(ReceiptBox.id).all())
    lines = {}
    for line in (db.query(ReceiptBoxLine).join(ReceiptBox, ReceiptBox.id == ReceiptBoxLine.box_id)
                 .filter(ReceiptBox.receipt_id == receipt_id, ReceiptBox.removed_at.is_(None),
                         ReceiptBoxLine.replaced_at.is_(None))
                 .order_by(ReceiptBoxLine.box_id, ReceiptBoxLine.line_no)):
        lines.setdefault(line.box_id, []).append({"style": line.style, "color": line.color, "size": line.size, "qty": line.qty})
    for box, code in boxes:
        rows = lines.get(box.id, [])
        out.append({"id": box.id, "lpn": code, "entry_method": box.entry_method, "has_photo": box.photo is not None,
                    "confirmed_at": box.confirmed_at, "confirmed_by": names.get(box.confirmed_by),
                    "lines": rows, "pieces": sum(r["qty"] for r in rows),
                    "putaway_location": locs.get(box.putaway_location_id), "putaway_at": box.putaway_at,
                    "putaway_by": names.get(box.putaway_by)})
    return out


# ----------------------------------------------------------------------------- 3. Box scan
MAX_PHOTO_BYTES = 12 * 1024 * 1024
MAX_BOX_LINES = 50


def read_box_photo(image_data_url: str) -> dict:
    """Send a box photo to the vision service (VISION_SERVICE_URL, POST /scan/api/analyze) and keep ONLY style, color,
    size and qty; every other text it reads is ignored. Returns {"rows": [...], "result": {...}}. Raises 503 when the
    service is unreachable or fails, so the worker can enter the box manually."""
    import os

    import httpx
    base = (os.getenv("VISION_SERVICE_URL") or "http://localhost:8002").rstrip("/")
    try:
        r = httpx.post(f"{base}/scan/api/analyze", json={"image_data": image_data_url}, timeout=60.0)
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="The photo reader is not available. Enter the box manually.")
    if r.status_code != 200:
        raise HTTPException(status_code=503, detail="The photo reader could not read this image. Try again or enter manually.")
    body = r.json()
    qty = body.get("quantity")
    try:
        qty = int(qty) if qty not in (None, "") and int(qty) > 0 else None
    except (TypeError, ValueError):
        qty = None
    result = {"style": _clean(body.get("style")) or None, "color": _clean(body.get("color")) or None,
              "size": _clean(body.get("size")) or None, "qty": qty}
    row = {"style": result["style"] or "", "color": result["color"] or "", "size": result["size"] or "",
           "qty": result["qty"] or ""}
    return {"rows": [row], "result": result}


def clean_box_lines(lines) -> list:
    """Worker-confirmed rows -> clean rows. Style and a whole qty > 0 are required; empty color = STANDARD, empty
    size = OS. Anything unclear refuses the whole box (400) so the worker can fix it; nothing is guessed."""
    if not lines:
        raise HTTPException(status_code=400, detail="A box needs at least one row (style, color, size, qty).")
    if len(lines) > MAX_BOX_LINES:
        raise HTTPException(status_code=400, detail=f"A box can have at most {MAX_BOX_LINES} rows.")
    out, errors = [], []
    for n, line in enumerate(lines, start=1):
        style = _clean(line.get("style"))
        raw = line.get("qty")
        try:
            qty = int(str(raw).strip())
            ok = qty > 0 and str(raw).strip().lstrip("+").isdigit()
        except (TypeError, ValueError):
            ok = False
        if not style:
            errors.append(f"row {n}: style is missing")
        if not ok:
            errors.append(f"row {n}: qty '{'' if raw is None else raw}' must be a whole number above 0")
        if style and ok:
            out.append({"style": style[:100], "color": (_clean(line.get("color")) or DEFAULT_COLOR)[:100],
                        "size": (_clean(line.get("size")) or DEFAULT_SIZE)[:50], "qty": qty})
    if errors:
        raise HTTPException(status_code=400, detail="Box not saved: " + "; ".join(errors))
    return out


def confirm_box(db: Session, receipt, lpn_raw: str, method: str, lines, user_id: int,
                photo: bytes = None, photo_type: str = None, vision_result: dict = None) -> dict:
    """Caller commits. One box per LPN forever: the LPN must be PRINTED (locked), becomes USED here."""
    import json

    from sqlalchemy import func as sa_func

    from app.lpn import get_usable_lpn
    from app.models import ReceiptBox, ReceiptBoxLine
    require_open(receipt)
    method = (method or "").strip().upper()
    if method not in ("PHOTO", "MANUAL"):
        raise HTTPException(status_code=400, detail="Method must be PHOTO or MANUAL.")
    if method == "PHOTO" and not photo:
        raise HTTPException(status_code=400, detail="A photo box needs its photo.")
    if photo and len(photo) > MAX_PHOTO_BYTES:
        raise HTTPException(status_code=400, detail="The photo is larger than 12 MB.")
    rows = clean_box_lines(lines)
    lpn = get_usable_lpn(db, lpn_raw, for_update=True)
    box = ReceiptBox(receipt_id=receipt.id, lpn_id=lpn.id, entry_method=method, photo=photo,
                     photo_content_type=(photo_type or "image/jpeg")[:120] if photo else None,
                     vision_result=json.dumps(vision_result) if vision_result else None, confirmed_by=user_id)
    db.add(box)
    db.flush()
    db.add_all([ReceiptBoxLine(box_id=box.id, line_no=i, **r) for i, r in enumerate(rows, start=1)])
    lpn.status = "USED"
    lpn.used_at = sa_func.now()
    lpn.used_by = user_id
    db.flush()
    return {"box_id": box.id, "lpn": lpn.code, "lines": rows, "pieces": sum(r["qty"] for r in rows)}


# ----------------------------------------------------------------------------- 4. Finish, compare, report
def compare(db: Session, receipt_id: int) -> dict:
    """Packing list vs received boxes, per style / color / size: expected, received, difference (received - expected)."""
    from app.models import ReceiptBox, ReceiptBoxLine
    rows = {}
    for e in expected_lines(db, receipt_id):
        rows.setdefault((e.style, e.color, e.size), [0, 0])[0] += e.qty
    for style, color, size, qty in (db.query(ReceiptBoxLine.style, ReceiptBoxLine.color, ReceiptBoxLine.size, ReceiptBoxLine.qty)
                                    .join(ReceiptBox, ReceiptBox.id == ReceiptBoxLine.box_id)
                                    .filter(ReceiptBox.receipt_id == receipt_id, ReceiptBox.removed_at.is_(None),
                                            ReceiptBoxLine.replaced_at.is_(None))):
        rows.setdefault((style, color, size), [0, 0])[1] += qty
    lines = [{"style": s, "color": c, "size": z, "expected": e, "received": r, "difference": r - e}
             for (s, c, z), (e, r) in sorted(rows.items())]
    diffs = [x for x in lines if x["difference"]]
    return {"has_packing_list": current_packing_list(db, receipt_id) is not None, "lines": lines,
            "expected_total": sum(x["expected"] for x in lines), "received_total": sum(x["received"] for x in lines),
            "differences": diffs, "balanced": not diffs}


def finish_receipt(db: Session, receipt, user_id: int):
    """Caller commits. No more boxes or files after this; the supervisor reviews and approves."""
    from sqlalchemy import func as sa_func

    from app.models import ReceiptBox
    require_open(receipt)
    if not db.query(ReceiptBox).filter(ReceiptBox.receipt_id == receipt.id, ReceiptBox.removed_at.is_(None)).count():
        raise HTTPException(status_code=400, detail="No boxes scanned yet: nothing to finish.")
    receipt.status = "FINISHED"
    receipt.finished_at = sa_func.now()
    receipt.finished_by = user_id
    db.flush()


def report_xlsx(db: Session, receipt) -> bytes:
    """Excel report per PO: summary, every LPN with its rows, totals per style/color/size, differences."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    from app.models import WarehouseUser
    names = dict(db.query(WarehouseUser.id, WarehouseUser.full_name))
    boxes = box_rows(db, receipt.id)
    cmp = compare(db, receipt.id)
    bold, grey, red = Font(bold=True), PatternFill("solid", fgColor="E7E6E6"), PatternFill("solid", fgColor="F8CBAD")

    def header(ws, cols):
        ws.append(cols)
        for c in ws[ws.max_row]:
            c.font, c.fill = bold, grey

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    for k, v in (("PO", receipt.po_number), ("Receipt #", receipt.id), ("Date", str(receipt.receipt_date)),
                 ("Status", receipt.status), ("Total boxes", len(boxes)), ("Total qty received", cmp["received_total"]),
                 ("Total qty on packing list", cmp["expected_total"] if cmp["has_packing_list"] else "no packing list"),
                 ("Difference (received - expected)", cmp["received_total"] - cmp["expected_total"]),
                 ("Lines with a difference", len(cmp["differences"])),
                 ("Started by", names.get(receipt.created_by)), ("Finished by", names.get(receipt.finished_by)),
                 ("Finished at", str(receipt.finished_at or "")), ("Approved by", names.get(receipt.approved_by)),
                 ("Approved at", str(receipt.approved_at or "")), ("Approval note", receipt.approval_note or "")):
        ws.append([k, v])
        ws[ws.max_row][0].font = bold
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 34, 40

    ws = wb.create_sheet("Boxes")
    header(ws, ["LPN", "Style", "Color", "Size", "Qty", "Entry", "Confirmed by", "Confirmed at", "Put-away location"])
    for b in boxes:
        for line in b["lines"]:
            ws.append([b["lpn"], line["style"], line["color"], line["size"], line["qty"], b["entry_method"],
                       b["confirmed_by"], str(b["confirmed_at"]), b["putaway_location"] or ""])
    for col, w in zip("ABCDEFGHI", (14, 18, 18, 12, 8, 9, 22, 28, 16)):
        ws.column_dimensions[col].width = w

    for title, lines in (("Totals", cmp["lines"]), ("Differences", cmp["differences"])):
        ws = wb.create_sheet(title)
        header(ws, ["Style", "Color", "Size", "Expected", "Received", "Difference"])
        for x in lines:
            ws.append([x["style"], x["color"], x["size"], x["expected"], x["received"], x["difference"]])
            if x["difference"]:
                for c in ws[ws.max_row]:
                    c.fill = red
        ws.append(["TOTAL", "", "", sum(x["expected"] for x in lines), sum(x["received"] for x in lines),
                   sum(x["difference"] for x in lines)])
        for c in ws[ws.max_row]:
            c.font = bold
        for col, w in zip("ABCDEF", (18, 18, 12, 10, 10, 11)):
            ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ----------------------------------------------------------------------------- 5. Approve -> stock at R-RECV
RECEIVING_CODE = "R-RECV"


def _part2_row_at(db: Session, style: str, color: str, size: str, row_pos: str, section, level):
    """The active Part 2 inventory row for this style / color / size at one spot (no pack size: the receiving rows),
    locked. None if there is none. Allbirds rows are never matched."""
    from sqlalchemy import func as sa_func

    from app.models import InventoryItem
    q = db.query(InventoryItem).filter(
        InventoryItem.warehouse_part == "PART_2", InventoryItem.is_active.is_(True),
        sa_func.upper(InventoryItem.style) == style,
        sa_func.upper(sa_func.coalesce(InventoryItem.color, DEFAULT_COLOR)) == color,
        sa_func.upper(sa_func.coalesce(InventoryItem.size, DEFAULT_SIZE)) == size,
        sa_func.coalesce(InventoryItem.row_pos, "") == (row_pos or ""),
        sa_func.coalesce(InventoryItem.section, "") == (section or ""),
        sa_func.coalesce(InventoryItem.level, "") == (level or ""),
    )
    return q.order_by(sa_func.coalesce(InventoryItem.pcs_per_box, 0), InventoryItem.id).with_for_update().first()


def _new_part2_row(db: Session, style, color, size, row_pos, section, level, display=None):
    """A new, empty Part 2 row at an active location (D3 rules: the spot must be an active location)."""
    from app.location_engine import build_location_info
    from app.location_links import part2_location_id
    from app.models import InventoryItem
    meta = build_location_info(style, None, section, level, row_pos, None)
    if meta["warehouse_part"] != "PART_2":
        raise HTTPException(status_code=409, detail=f"{style} would not be a Part 2 row. Nothing was changed.")
    loc_id = part2_location_id(db, meta)
    if loc_id is None:
        raise HTTPException(status_code=409, detail=f"Location for {row_pos} / {section} / {level} is not an active "
                                                    "location. Nothing was changed.")
    item = InventoryItem(style=style, color=color, size=size, brand=meta["brand"], warehouse_part="PART_2",
                         placement_type=meta["placement_type"], location_code=meta["location_code"],
                         location=display or meta["location"], line=None, row_pos=meta["row_pos"],
                         section=meta["section"], level=meta["level"], quantity=0, location_id=loc_id)
    db.add(item)
    db.flush()
    return item


def approve_receipt(db: Session, receipt, user_id: int, actor: str, accept_differences: bool, note: str) -> dict:
    """Caller commits. FINISHED -> APPROVED; every box row is added to Part 2 stock at R-RECV with a RECEIPT movement
    (one per LPN row). Differences from the packing list must be accepted explicitly with a note (never auto)."""
    from sqlalchemy import func as sa_func

    from app.models import Location, Lpn, ReceiptBox, ReceiptBoxLine, StockMovement
    if receipt.status != "FINISHED":
        raise HTTPException(status_code=409, detail=f"Receipt {receipt.id} is {receipt.status}: only a FINISHED "
                                                    "receipt can be approved.")
    cmp = compare(db, receipt.id)
    note = (note or "").strip()
    if not cmp["balanced"]:
        if not accept_differences:
            raise HTTPException(status_code=409, detail=(
                f"{len(cmp['differences'])} line(s) differ from the packing list. Review them; to approve anyway, "
                "accept the differences and write a note. Nothing was changed."))
        if not note:
            raise HTTPException(status_code=400, detail="Write a note explaining the accepted differences.")
    recv = db.query(Location).filter(Location.code == RECEIVING_CODE, Location.is_active.is_(True)).first()
    if not recv:
        raise HTTPException(status_code=409, detail="Location R-RECV is not an active location. Nothing was changed.")
    lines = (db.query(ReceiptBoxLine, Lpn.code).join(ReceiptBox, ReceiptBox.id == ReceiptBoxLine.box_id)
             .join(Lpn, Lpn.id == ReceiptBox.lpn_id)
             .filter(ReceiptBox.receipt_id == receipt.id, ReceiptBox.removed_at.is_(None),
                     ReceiptBoxLine.replaced_at.is_(None))
             .order_by(ReceiptBox.id, ReceiptBoxLine.line_no).all())
    pieces = 0
    for line, lpn_code in lines:
        item = (_part2_row_at(db, line.style, line.color, line.size, RECEIVING_CODE, None, None)
                or _new_part2_row(db, line.style, line.color, line.size, RECEIVING_CODE, None, None,
                                  display="R-RECV • Receiving"))
        item.quantity += line.qty
        item.location_id = recv.id
        db.add(StockMovement(item_id=item.id, style=item.style, change_amount=line.qty, quantity_after=item.quantity,
                             movement_type="RECEIPT", staff_name=actor,
                             reason=f"Receipt #{receipt.id} PO {receipt.po_number} · {lpn_code} -> R-RECV"[:255]))
        db.flush()
        pieces += line.qty
    receipt.status = "APPROVED"
    receipt.approved_at = sa_func.now()
    receipt.approved_by = user_id
    receipt.accepted_differences = bool(not cmp["balanced"] and accept_differences)
    receipt.approval_note = note or None
    db.flush()
    return {"lines": len(lines), "pieces": pieces, "accepted_differences": receipt.accepted_differences}


# ----------------------------------------------------------------------------- 6. Put-away: R-RECV -> a storage spot
def _spot_coords(loc):
    """The row / section / level values Part 2 inventory rows use for a storage location."""
    lv = str(loc.level_no)
    if loc.area == "SHELF":
        return str(loc.row_no), str(loc.section_no), lv
    if loc.area in ("GROUND_FRONT", "GROUND_BACK"):
        return str(loc.row_no), "FRONT" if loc.area == "GROUND_FRONT" else "BACK", lv
    return "WALL", "FRONT" if loc.area == "WALL_FRONT" else "BACK", lv


def putaway_box(db: Session, lpn_id: int) -> dict:
    """What scanning this LPN means for put-away (read only): its receipt, rows and whether it can move."""
    from app.models import Location, Lpn, ReceiptBox, ReceiptBoxLine
    lpn = db.get(Lpn, lpn_id)
    box = db.query(ReceiptBox).filter(ReceiptBox.lpn_id == lpn_id, ReceiptBox.removed_at.is_(None)).first()
    if not box:
        raise HTTPException(status_code=409, detail=f"{lpn.code} has not been received on any receipt.")
    receipt = get_receipt(db, box.receipt_id)
    lines = (db.query(ReceiptBoxLine).filter(ReceiptBoxLine.box_id == box.id, ReceiptBoxLine.replaced_at.is_(None))
             .order_by(ReceiptBoxLine.line_no).all())
    done = db.get(Location, box.putaway_location_id).code if box.putaway_location_id else None
    return {"lpn": lpn.code, "box_id": box.id, "receipt_id": receipt.id, "po_number": receipt.po_number,
            "receipt_status": receipt.status, "putaway_location": done,
            "lines": [{"style": x.style, "color": x.color, "size": x.size, "qty": x.qty} for x in lines],
            "pieces": sum(x.qty for x in lines)}


def find_lpn(db: Session, raw: str):
    from app.lpn import LPN_RE, normalize_lpn
    from app.models import Lpn
    code = normalize_lpn(raw)
    if not LPN_RE.match(code):
        raise HTTPException(status_code=400, detail=f"'{code}' is not an LPN number (LPN + 8 digits).")
    lpn = db.query(Lpn).filter(Lpn.code == code).first()
    if not lpn:
        raise HTTPException(status_code=404, detail=f"{code} was never issued by the WMS.")
    return lpn


def putaway(db: Session, lpn_raw: str, location_raw: str, user_id: int, actor: str) -> dict:
    """Caller commits. Moves every row of one received, approved, not-yet-stored box from R-RECV to a storage spot:
    PUTAWAY_OUT on the R-RECV row, PUTAWAY_IN on the spot's row, both recorded under the worker. All or nothing."""
    from sqlalchemy import func as sa_func

    from app.location_labels import normalize_scan
    from app.models import Location, ReceiptBox, StockMovement
    lpn = find_lpn(db, lpn_raw)
    info = putaway_box(db, lpn.id)
    box = db.query(ReceiptBox).filter(ReceiptBox.id == info["box_id"]).with_for_update().one()
    if info["receipt_status"] != "APPROVED":
        raise HTTPException(status_code=409, detail=f"{lpn.code}: receipt #{info['receipt_id']} (PO {info['po_number']}) "
                                                    "is not approved yet, so the box is not in stock.")
    if box.putaway_location_id:
        raise HTTPException(status_code=409, detail=f"{lpn.code} is already put away at {info['putaway_location']}.")
    code = normalize_scan(location_raw)
    loc = db.query(Location).filter(Location.code == code).first()
    if not loc or not loc.is_active:
        raise HTTPException(status_code=404, detail=f"Location '{code}' is not an active location.")
    if loc.location_type != "STORAGE":
        raise HTTPException(status_code=409, detail=f"{code} is not a storage spot. Scan the shelf, ground or wall label.")
    row_pos, section, level = _spot_coords(loc)
    reason = f"Put-away {lpn.code} R-RECV -> {code} (receipt #{info['receipt_id']}, PO {info['po_number']})"[:255]
    for line in info["lines"]:
        src = _part2_row_at(db, line["style"], line["color"], line["size"], RECEIVING_CODE, None, None)
        have = src.quantity if src else 0
        if have < line["qty"]:
            raise HTTPException(status_code=409, detail=(
                f"R-RECV holds only {have} of {line['style']} / {line['color']} / {line['size']}, the box says "
                f"{line['qty']}. Check R-RECV before moving this box. Nothing was changed."))
        src.quantity -= line["qty"]
        db.add(StockMovement(item_id=src.id, style=src.style, change_amount=-line["qty"], quantity_after=src.quantity,
                             movement_type="PUTAWAY_OUT", reason=reason, staff_name=actor))
        dst = (_part2_row_at(db, line["style"], line["color"], line["size"], row_pos, section, level)
               or _new_part2_row(db, line["style"], line["color"], line["size"], row_pos, section, level))
        dst.quantity += line["qty"]
        dst.location_id = loc.id
        db.add(StockMovement(item_id=dst.id, style=dst.style, change_amount=line["qty"], quantity_after=dst.quantity,
                             movement_type="PUTAWAY_IN", reason=reason, staff_name=actor))
        db.flush()
    box.putaway_location_id = loc.id
    box.putaway_at = sa_func.now()
    box.putaway_by = user_id
    db.flush()
    return {"lpn": lpn.code, "location": code, "lines": info["lines"], "pieces": info["pieces"]}


# ----------------------------------------------------------------------------- Box edit / remove (receipt OPEN only)
def _active_box(db: Session, receipt, box_id: int):
    from app.models import ReceiptBox
    require_open(receipt)
    box = (db.query(ReceiptBox).filter(ReceiptBox.id == box_id, ReceiptBox.receipt_id == receipt.id)
           .with_for_update().first())
    if not box:
        raise HTTPException(status_code=404, detail="Box not found on this receipt.")
    if box.removed_at is not None:
        raise HTTPException(status_code=409, detail="This box was already removed.")
    return box


def _current_lines(db: Session, box_id: int):
    from app.models import ReceiptBoxLine
    return (db.query(ReceiptBoxLine).filter(ReceiptBoxLine.box_id == box_id, ReceiptBoxLine.replaced_at.is_(None))
            .order_by(ReceiptBoxLine.line_no).all())


def _rows_json(lines) -> str:
    import json
    return json.dumps([{"style": x.style, "color": x.color, "size": x.size, "qty": x.qty} for x in lines])


def edit_box(db: Session, receipt, box_id: int, lines, user_id: int) -> dict:
    """Caller commits. Replace a box's rows while the receipt is OPEN. The old rows stay (replaced_at set); the change
    is recorded in receipt_box_changes with the rows before and after."""
    import json

    from sqlalchemy import func as sa_func

    from app.models import ReceiptBoxChange, ReceiptBoxLine
    box = _active_box(db, receipt, box_id)
    rows = clean_box_lines(lines)
    old = _current_lines(db, box.id)
    next_no = (db.query(sa_func.max(ReceiptBoxLine.line_no)).filter(ReceiptBoxLine.box_id == box.id).scalar() or 0) + 1
    for x in old:
        x.replaced_at = sa_func.now()
    db.add_all([ReceiptBoxLine(box_id=box.id, line_no=next_no + i, **r) for i, r in enumerate(rows)])
    db.add(ReceiptBoxChange(box_id=box.id, action="EDIT", lines_before=_rows_json(old), lines_after=json.dumps(rows),
                            changed_by=user_id))
    db.flush()
    return {"box_id": box.id, "lines": rows, "pieces": sum(r["qty"] for r in rows)}


def remove_box(db: Session, receipt, box_id: int, user_id: int, reason: str = None) -> dict:
    """Caller commits. Remove a box while the receipt is OPEN: the box and its rows stay on record (removed_at / by),
    the removal is recorded in receipt_box_changes, and its LPN goes back to PRINTED so the label can be used again."""
    from sqlalchemy import func as sa_func

    from app.models import Lpn, ReceiptBoxChange
    box = _active_box(db, receipt, box_id)
    old = _current_lines(db, box.id)
    box.removed_at = sa_func.now()
    box.removed_by = user_id
    db.add(ReceiptBoxChange(box_id=box.id, action="REMOVE", lines_before=_rows_json(old),
                            reason=(reason or "").strip() or None, changed_by=user_id))
    db.flush()  # the DB guard only lets the LPN go back to PRINTED once no active box holds it
    lpn = db.query(Lpn).filter(Lpn.id == box.lpn_id).with_for_update().one()
    lpn.status = "PRINTED"
    lpn.used_at = None
    lpn.used_by = None
    db.flush()
    return {"box_id": box.id, "lpn": lpn.code, "lpn_status": "PRINTED"}
