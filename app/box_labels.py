"""
Box labels (LPN): 4 x 2 in, landscape, one label per page, black on white, for a 203 dpi thermal printer or plain
paper (print at 100 % / actual size). Code 128 only (no QR): the barcode holds just the box number, e.g. LPN10000001.

  LPN10000001                      PART 2 BOX
  VDBP-039 · CAMO                  (or "MIXED · 3 lines")
  XS 4 · S 6 · M 6 · L 4 · XL 4                TOTAL 24 PCS
  ||||||||||||||| Code 128 |||||||||||||||

Bars are whole printer dots (barcode_bar_width) with quiet zones, so they scan from shelf distance. Text that does
not fit at a readable size ends with "+n more"; the full contents are always in Lookup.
"""
import io

from reportlab.graphics.barcode.code128 import Code128
from reportlab.lib import colors
from reportlab.lib.units import inch
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.location_labels import barcode_bar_width

WIDTH_IN, HEIGHT_IN = 4.0, 2.0
MARGIN = 0.08 * inch
SMALLEST = 8.0          # pt: below this a person can't read it at arm's length


def fit_size(text: str, font: str, max_width: float, start: float, smallest: float) -> float:
    size = start
    while size > smallest and stringWidth(text, font, size) > max_width:
        size -= 0.5
    return size


def fit_parts(parts: list, font: str, size: float, max_width: float, sep: str = " · ") -> str:
    """Join as many parts as fit; the rest become '+n more'. Never cuts a part in half."""
    if not parts:
        return ""
    for keep in range(len(parts), 0, -1):
        more = len(parts) - keep
        txt = sep.join(parts[:keep]) + (f"{sep}+{more} more" if more else "")
        if stringWidth(txt, font, size) <= max_width:
            return txt
    return f"+{len(parts)} more"


def label_texts(view: dict, width: float) -> dict:
    """The text lines of one label (also used by the tests to check what fits)."""
    s = view["summary"]
    inner = width - 2 * MARGIN
    head = f"MIXED · {s['line_count']} lines" if s["mixed"] else f"{s['style']} · {s['color']}"
    head_size = fit_size(head, "Helvetica-Bold", inner, start=17, smallest=SMALLEST)
    total = f"TOTAL {s['total']} PCS"
    total_size = 13
    sizes_w = inner - stringWidth(total, "Helvetica-Bold", total_size) - 0.12 * inch
    sizes_size = fit_size(" · ".join(s["size_parts"]), "Helvetica", sizes_w, start=12, smallest=SMALLEST)
    sizes = fit_parts(s["size_parts"], "Helvetica", sizes_size, sizes_w)
    if stringWidth(head, "Helvetica-Bold", head_size) > inner:     # a very long style + color: keep the style
        head = fit_parts([s["style"], s["color"]], "Helvetica-Bold", head_size, inner) if not s["mixed"] else head
    return {"code": view["code"], "head": head, "head_size": head_size, "sizes": sizes, "sizes_size": sizes_size,
            "total": total, "total_size": total_size}


def _draw(c, view: dict, reprint: bool, W: float, H: float):
    t = label_texts(view, W)
    inner = W - 2 * MARGIN
    c.setFillColor(colors.white)
    c.rect(0, 0, W, H, stroke=0, fill=1)
    c.setFillColor(colors.black)

    code_size = fit_size(t["code"], "Helvetica-Bold", inner * 0.68, start=26, smallest=16)
    y = H - MARGIN - code_size * 0.78
    c.setFont("Helvetica-Bold", code_size)
    c.drawString(MARGIN, y, t["code"])
    c.setFont("Helvetica-Bold", 9)
    c.drawRightString(W - MARGIN, y + code_size * 0.35, "PART 2 BOX")
    if reprint:
        c.drawRightString(W - MARGIN, y - 2, "REPRINT")

    y -= t["head_size"] * 1.25
    c.setFont("Helvetica-Bold", t["head_size"])
    c.drawString(MARGIN, y, t["head"])

    y -= max(t["sizes_size"], t["total_size"]) * 1.3
    c.setFont("Helvetica", t["sizes_size"])
    c.drawString(MARGIN, y, t["sizes"])
    c.setFont("Helvetica-Bold", t["total_size"])
    c.drawRightString(W - MARGIN, y, t["total"])

    bar_y = MARGIN
    bar_h = y - t["sizes_size"] * 0.6 - bar_y
    bw = barcode_bar_width(t["code"], inner)
    bc = Code128(t["code"], barWidth=bw, barHeight=bar_h, quiet=False)
    bc.drawOn(c, (W - bc.width) / 2.0, bar_y)


def build_box_labels_pdf(views: list, reprint_flags: list | None = None) -> bytes:
    W, H = WIDTH_IN * inch, HEIGHT_IN * inch
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    c.setTitle("Alexander Warehouse - Box labels (LPN)")
    c.setAuthor("Alexander Warehouse OS")
    flags = reprint_flags or [False] * len(views)
    for view, again in zip(views, flags):
        _draw(c, view, again, W, H)
        c.showPage()
    c.save()
    return buf.getvalue()
