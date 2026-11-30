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
             .filter(ReceiptBox.receipt_id == receipt_id).order_by(ReceiptBox.id).all())
    lines = {}
    for line in (db.query(ReceiptBoxLine).join(ReceiptBox, ReceiptBox.id == ReceiptBoxLine.box_id)
                 .filter(ReceiptBox.receipt_id == receipt_id).order_by(ReceiptBoxLine.box_id, ReceiptBoxLine.line_no)):
        lines.setdefault(line.box_id, []).append({"style": line.style, "color": line.color, "size": line.size, "qty": line.qty})
    for box, code in boxes:
        rows = lines.get(box.id, [])
        out.append({"id": box.id, "lpn": code, "entry_method": box.entry_method, "has_photo": box.photo is not None,
                    "confirmed_at": box.confirmed_at, "confirmed_by": names.get(box.confirmed_by),
                    "lines": rows, "pieces": sum(r["qty"] for r in rows),
                    "putaway_location": locs.get(box.putaway_location_id), "putaway_at": box.putaway_at,
                    "putaway_by": names.get(box.putaway_by)})
    return out
