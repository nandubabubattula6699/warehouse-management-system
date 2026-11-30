"""Receiving part 4: compare boxes vs packing list, finish, Excel report per PO."""
import base64
import io

import pytest
from openpyxl import load_workbook

from app.models import Receipt


def b64(data: bytes) -> str:
    return "data:text/csv;base64," + base64.b64encode(data).decode()


@pytest.fixture
def receipt(manager, staff):
    manager.post("/api/lpn/batches", json={"count": 5})
    rid = staff.post("/api/receipts", json={"po_number": "PO-42"}).json()["id"]
    staff.post(f"/api/receipts/{rid}/files", json={"kind": "PACKING_LIST", "filename": "pl.csv", "data_base64": b64(
        b"Style,Color,Size,Qty\nVDAW-120,Black,S,6\nVDAW-120,Black,M,12\nVDBP-039,Camo,OS,24\n")})
    return rid


def box(client, rid, lpn, lines):
    r = client.post(f"/api/receipts/{rid}/boxes", json={"lpn": lpn, "method": "MANUAL", "lines": lines})
    assert r.status_code == 200, r.text


def test_compare_shows_expected_received_difference(staff, receipt):
    box(staff, receipt, "LPN00000001", [{"style": "VDAW-120", "color": "BLACK", "size": "S", "qty": 6},
                                        {"style": "VDAW-120", "color": "BLACK", "size": "M", "qty": 10}])
    box(staff, receipt, "LPN00000002", [{"style": "VDBP-039", "color": "CAMO", "size": "OS", "qty": 24},
                                        {"style": "EHBG-002", "color": "BLACK", "size": "OS", "qty": 16}])
    c = staff.get(f"/api/receipts/{receipt}/compare").json()
    assert c["has_packing_list"] and (c["expected_total"], c["received_total"]) == (42, 56)
    assert [(x["style"], x["size"], x["expected"], x["received"], x["difference"]) for x in c["lines"]] == [
        ("EHBG-002", "OS", 0, 16, 16), ("VDAW-120", "M", 12, 10, -2), ("VDAW-120", "S", 6, 6, 0), ("VDBP-039", "OS", 24, 24, 0)]
    assert len(c["differences"]) == 2 and c["balanced"] is False


def test_finish_needs_boxes_then_closes_scanning(staff, db, receipt):
    assert staff.post(f"/api/receipts/{receipt}/finish").status_code == 400
    box(staff, receipt, "LPN00000001", [{"style": "VDBP-039", "color": "CAMO", "size": "OS", "qty": 24}])
    r = staff.post(f"/api/receipts/{receipt}/finish")
    assert r.status_code == 200 and r.json()["status"] == "FINISHED" and r.json()["finished_by"] == "Stafftest Person"
    assert staff.post(f"/api/receipts/{receipt}/finish").status_code == 409
    late = staff.post(f"/api/receipts/{receipt}/boxes", json={"lpn": "LPN00000002", "method": "MANUAL",
                                                              "lines": [{"style": "A", "qty": 1}]})
    assert late.status_code == 409
    assert db.get(Receipt, receipt).finished_at is not None


def test_excel_report_per_po(staff, receipt):
    box(staff, receipt, "LPN00000001", [{"style": "VDAW-120", "color": "BLACK", "size": "S", "qty": 6},
                                        {"style": "VDAW-120", "color": "BLACK", "size": "M", "qty": 12}])
    box(staff, receipt, "LPN00000002", [{"style": "VDBP-039", "color": "CAMO", "size": "OS", "qty": 20}])
    r = staff.get(f"/api/receipts/{receipt}/report.xlsx")
    assert r.status_code == 200 and 'receipt_1_PO-42.xlsx' in r.headers["content-disposition"]
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Summary", "Boxes", "Totals", "Differences"]
    summary = {row[0]: row[1] for row in wb["Summary"].iter_rows(values_only=True)}
    assert summary["PO"] == "PO-42" and summary["Total boxes"] == 2 and summary["Total qty received"] == 38
    assert summary["Total qty on packing list"] == 42 and summary["Difference (received - expected)"] == -4
    boxes = list(wb["Boxes"].iter_rows(min_row=2, values_only=True))
    assert [(b[0], b[1], b[3], b[4]) for b in boxes] == [("LPN00000001", "VDAW-120", "S", 6), ("LPN00000001", "VDAW-120", "M", 12),
                                                         ("LPN00000002", "VDBP-039", "OS", 20)]
    diffs = list(wb["Differences"].iter_rows(min_row=2, values_only=True))
    assert diffs[0][:6] == ("VDBP-039", "CAMO", "OS", 24, 20, -4) and diffs[-1][0] == "TOTAL"
