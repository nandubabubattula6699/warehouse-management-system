"""Receiving part 2: receipts (PO + date), packing list (CSV / XLSX, header auto-detect) and BOL attachments."""
import base64
import io

import pytest
from openpyxl import Workbook

from app.models import Receipt, ReceiptExpectedLine, ReceiptFile
from app.receipts import parse_packing_list


def b64(data: bytes) -> str:
    return "data:application/octet-stream;base64," + base64.b64encode(data).decode()


def xlsx(rows) -> bytes:
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


CSV = (b"Commercial invoice CI2025VD003\nShipper: Somebody\n\n"
       b"Item No,Description,Colour,Size,Quantity (pcs)\n"
       b"VDBP-039,Backpack,Camo,OS,24\n"
       b"vdbp-039,Backpack,camo,os,8\n"
       b"VDSB-2116,Sling bag,Light Denim,,48\n"
       b"VOSB-030,Bag,,M,0\n"
       b",Total,,,80\n")


def test_csv_header_found_lines_summed_and_defaults():
    p = parse_packing_list(CSV, "pl.csv")
    assert p["header_row"] == 4 and p["columns"] == ["color", "qty", "size", "style"]
    assert p["lines"] == [{"style": "VDBP-039", "color": "CAMO", "size": "OS", "qty": 32},
                          {"style": "VDSB-2116", "color": "LIGHT DENIM", "size": "OS", "qty": 48}]
    assert p["skipped_rows"] == 2   # the qty-0 row and the "Total" row without a style


def test_xlsx_and_semicolon_csv():
    p = parse_packing_list(xlsx([["PO 123"], ["SKU", "Color", "Size", "Qty"], ["EHBG-002", "Black", "OS", 16]]), "pl.xlsx")
    assert p["lines"] == [{"style": "EHBG-002", "color": "BLACK", "size": "OS", "qty": 16}]
    p = parse_packing_list(b"Style;Color;Size;Pcs\nVDAW-120;Black;M;6\n", "pl.csv")
    assert p["lines"][0]["qty"] == 6 and p["lines"][0]["size"] == "M"


@pytest.mark.parametrize("data,name,msg", [
    (b"Description,Amount\nBag,3\n", "pl.csv", "No header found"),
    (b"Style,Qty\nVDBP-039,two\n", "pl.csv", "is not a number"),
    (b"Style,Qty\nVDBP-039,2.5\n", "pl.csv", "whole number"),
    (b"Style,Qty\n,5\n", "pl.csv", "no lines"),
    (b"anything", "pl.pdf", "must be .csv or .xlsx"),
])
def test_bad_packing_lists_are_refused(data, name, msg):
    with pytest.raises(Exception) as e:
        parse_packing_list(data, name)
    assert msg in str(e.value.detail)


def test_start_receipt_and_upload_files(staff, db):
    r = staff.post("/api/receipts", json={"po_number": "  po-2026-001 "})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    assert r.json()["po_number"] == "PO-2026-001" and r.json()["status"] == "OPEN" and r.json()["receipt_date"]
    assert r.json()["created_by"] == "Stafftest Person"
    up = staff.post(f"/api/receipts/{rid}/files", json={"kind": "packing_list", "filename": "pl.csv", "data_base64": b64(CSV)})
    assert up.status_code == 200, up.text
    assert (up.json()["lines"], up.json()["pieces"]) == (2, 80)
    bol = staff.post(f"/api/receipts/{rid}/files", json={"kind": "BOL", "filename": "bol.pdf",
                                                         "content_type": "application/pdf", "data_base64": b64(b"%PDF-1.4 bol")})
    assert bol.status_code == 200
    d = staff.get(f"/api/receipts/{rid}").json()
    assert [f["kind"] for f in d["files"]] == ["PACKING_LIST", "BOL"] and d["expected_pieces"] == 80
    dl = staff.get(f"/api/receipts/{rid}/files/{bol.json()['file_id']}")
    assert dl.status_code == 200 and dl.content == b"%PDF-1.4 bol"
    # a newer packing list replaces the expected lines; the old file and its lines stay
    staff.post(f"/api/receipts/{rid}/files", json={"kind": "PACKING_LIST", "filename": "pl2.csv",
                                                    "data_base64": b64(b"Style,Qty\nVDBP-039,10\n")})
    d = staff.get(f"/api/receipts/{rid}").json()
    assert d["expected"] == [{"style": "VDBP-039", "color": "STANDARD", "size": "OS", "qty": 10}]
    assert db.query(ReceiptFile).count() == 3 and db.query(ReceiptExpectedLine).count() == 3
    assert [x["po_number"] for x in staff.get("/api/receipts").json()] == ["PO-2026-001"]


def test_refusals(staff, db):
    assert staff.post("/api/receipts", json={"po_number": "   "}).status_code == 400
    rid = staff.post("/api/receipts", json={"po_number": "PO1"}).json()["id"]
    bad = staff.post(f"/api/receipts/{rid}/files", json={"kind": "PACKING_LIST", "filename": "x.csv",
                                                         "data_base64": b64(b"Style,Qty\nA,-1\n")})
    assert bad.status_code == 400 and db.query(ReceiptFile).count() == 0     # nothing saved
    assert staff.post(f"/api/receipts/{rid}/files", json={"kind": "INVOICE", "filename": "x", "data_base64": b64(b"x")}).status_code == 400
    assert staff.get("/api/receipts/999").status_code == 404
    db.query(Receipt).filter_by(id=rid).update({"status": "APPROVED", "finished_by": 1, "approved_by": 1,
                                                "finished_at": Receipt.created_at, "approved_at": Receipt.created_at})
    db.commit()
    closed = staff.post(f"/api/receipts/{rid}/files", json={"kind": "BOL", "filename": "b", "data_base64": b64(b"x")})
    assert closed.status_code == 409


def test_receipt_pages_need_login(anon):
    assert anon.get("/receiving", follow_redirects=False).status_code == 302
    assert anon.post("/api/receipts", json={"po_number": "x"}).status_code == 401
