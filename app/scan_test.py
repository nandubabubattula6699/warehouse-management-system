"""
/scan-test (ADMIN only): compare barcode readers on the phone or tablet in hand. Read only: nothing is saved on the
server; results stay in the browser (and a CSV the admin can download).

  reader_config()      which readers can run. The three commercial SDKs only load when their trial / license key is
                       set (SCANDIT_LICENSE_KEY, STRICH_LICENSE_KEY, DYNAMSOFT_LICENSE_KEY). Keys are never written in
                       code, never logged and never put in an error message; the browser needs them to start the SDK,
                       so they are sent only to admins, with no caching.
  TEST_CODES           what the printable test sheet holds: one code per format, each with its own value, so a read
                       tells which format was read whatever name a reader uses for it.
  build_test_sheet()   the test sheet (Letter PDF): QR, Code 128, UPC-A, EAN-13, Code 39, GS1-128, plus a small
                       Code 128 and the location-label QR + barcode of the test label (R8-S32-L2).
"""
import io
import os

from reportlab.graphics.barcode import createBarcodeDrawing
from reportlab.graphics.barcode.code39 import Standard39
from reportlab.graphics.barcode.code128 import Code128
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas

from app.location_labels import PRINTER_DOT, TEST_LABEL_CODE, _draw_qr

# Paid SDKs: env var per reader. Pinned SDK versions live in app/static/scan_test.js.
SDK_KEYS = {"scandit": "SCANDIT_LICENSE_KEY", "strich": "STRICH_LICENSE_KEY", "dynamsoft": "DYNAMSOFT_LICENSE_KEY"}

GS1_FNC1 = "\xf1"   # FNC1 in reportlab's Code128 input
# format, value encoded, what a reader returns (text), note printed under it
TEST_CODES = [
    {"format": "QR", "value": "QR-R8-S32-L2", "text": "QR-R8-S32-L2"},
    {"format": "Code 128", "value": "C128-R8-S32-L2", "text": "C128-R8-S32-L2"},
    {"format": "UPC-A", "value": "012345678905", "text": "012345678905"},
    {"format": "EAN-13", "value": "4006381333931", "text": "4006381333931"},
    {"format": "Code 39", "value": "C39-R8-S32", "text": "C39-R8-S32"},
    # GS1-128: FNC1 + (01) GTIN-14 + (10) batch. Readers return the element string without parentheses
    # (some add the symbology identifier ]C1 or a GS separator; scan_test.js strips those).
    {"format": "GS1-128", "value": "(01)09506000134352(10)ABC123", "text": "010950600013435210ABC123"},
    {"format": "Code 128 (small)", "value": "SMALL-128", "text": "SMALL-128"},
    {"format": "Label QR", "value": TEST_LABEL_CODE, "text": TEST_LABEL_CODE},
    {"format": "Label Code 128", "value": TEST_LABEL_CODE, "text": TEST_LABEL_CODE},
]


def reader_config() -> dict:
    """{reader: {"enabled": bool, "key": str | None}} for the three paid SDKs. A key is only returned when set."""
    out = {}
    for name, var in SDK_KEYS.items():
        key = (os.getenv(var) or "").strip()
        out[name] = {"enabled": bool(key), "key": key or None}
    return out


def gtin_check_digit(digits: str) -> int:
    """GS1 check digit (UPC-A, EAN-13, GTIN-14) for the digits before it."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits)))
    return (10 - total % 10) % 10


def _check_values():
    for code in TEST_CODES:
        v = code["value"]
        if code["format"] in ("UPC-A", "EAN-13"):
            assert v.isdigit() and gtin_check_digit(v[:-1]) == int(v[-1]), code
    gtin = TEST_CODES[5]["text"][2:16]
    assert gtin_check_digit(gtin[:-1]) == int(gtin[-1])


_check_values()


def _gs1_input(value: str) -> str:
    """'(01)09506000134352(10)ABC123' -> FNC1 + '0109506000134352' + '10ABC123' (the last element is variable length,
    so no separator is needed)."""
    return GS1_FNC1 + value.replace("(", "").replace(")", "")


def _linear(c, drawing_or_widget, x, y):
    drawing_or_widget.drawOn(c, x, y)


def build_test_sheet() -> bytes:
    """One Letter page: every test code with its format and expected value printed under it."""
    W, H = letter
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setTitle("Alexander Warehouse - scanner test sheet")
    c.setAuthor("Alexander Warehouse OS")
    m = 0.5 * inch
    c.setFont("Helvetica-Bold", 16)
    c.drawString(m, H - m - 6, "Scanner test sheet")
    c.setFont("Helvetica", 9)
    c.drawString(m, H - m - 22, "Print at 100% (actual size). Scan each code with every reader on /scan-test. "
                                "Each code has its own value, so the page knows which format was read.")
    col_w = (W - 2 * m) / 2.0
    cell_h = 2.05 * inch
    bar_w = 2 * PRINTER_DOT
    for i, code in enumerate(TEST_CODES):
        col, row = i % 2, i // 2
        x0 = m + col * col_w
        top = H - m - 0.55 * inch - row * cell_h
        cx = x0 + col_w / 2.0
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 11)
        c.drawCentredString(cx, top - 12, code["format"])
        y_code = top - 1.55 * inch
        fmt, v = code["format"], code["value"]
        if fmt in ("QR", "Label QR"):
            size = 1.25 * inch
            _draw_qr(c, v, cx - size / 2.0, y_code, size)
        elif fmt == "UPC-A":
            d = createBarcodeDrawing("UPCA", value=v[:-1], barHeight=0.9 * inch, barWidth=1.4 * bar_w)
            _linear(c, d, cx - d.width / 2.0, y_code + 0.1 * inch)
        elif fmt == "EAN-13":
            d = createBarcodeDrawing("EAN13", value=v[:-1], barHeight=0.9 * inch, barWidth=1.4 * bar_w)
            _linear(c, d, cx - d.width / 2.0, y_code + 0.1 * inch)
        elif fmt == "Code 39":
            bc = Standard39(v, barWidth=bar_w, barHeight=0.9 * inch, checksum=0, stop=1, quiet=1)
            _linear(c, bc, cx - bc.width / 2.0, y_code + 0.25 * inch)
        else:
            data = _gs1_input(v) if fmt == "GS1-128" else v
            small = fmt == "Code 128 (small)"
            bc = Code128(data, barWidth=(PRINTER_DOT if small else bar_w), barHeight=(0.45 if small else 0.9) * inch,
                         quiet=1)
            _linear(c, bc, cx - bc.width / 2.0, y_code + 0.25 * inch)
        c.setFont("Helvetica", 9)
        c.drawCentredString(cx, y_code - 12, f"value: {v}")
    c.showPage()
    c.save()
    return buf.getvalue()
