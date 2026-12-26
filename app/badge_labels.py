"""Worker badge labels: the worker's name and a Code 128 of the badge code ("W" + 20 digits).

  4x2   the default: 4 x 2 in, one badge per page, bars 4 printer dots wide (203 dpi)
  6240  Avery 6240 sheet label (2-5/8 x 1 in): it fits, but tightly (2.53 of 2.63 in with the quiet zones).
        Print one and test-scan it before printing more.

The code itself is NOT printed as text: it works like a password. layout() computes every item; tests read the bars back.
"""
import io

from reportlab.graphics.barcode.code128 import Code128
from reportlab.lib import colors
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas

from app.box_labels import BOLD, REGULAR, S_BAR_BOTTOM_MIN, S_BAR_WIDTH, ellipsize, fit_size
from app.label_sheets import AVERY_6240, build_sheet_pdf
from app.location_labels import barcode_bar_width

BADGE_SIZES = ("4x2", "6240")
TITLE = "Worker badges"


def layout(name: str, code: str, size: str = "4x2") -> dict:
    """Text items [(text, font, size, x, y)] (centred on x) and the barcode box of one badge, in points."""
    small = size == "6240"
    W, H = (AVERY_6240.label_w, AVERY_6240.label_h) if small else (4.0 * inch, 2.0 * inch)
    pad = (0.08 if small else 0.12) * inch
    inner = W - 2 * pad
    name_size = fit_size(name, BOLD, inner, *((13, 8) if small else (30, 14)))
    y = H - pad - name_size * 0.72
    items = [(ellipsize(name, BOLD, name_size, inner), BOLD, name_size, W / 2.0, y)]
    sub = 6.5 if small else 10
    y -= name_size * 0.24 + sub
    items.append(("ALEXANDER FLOOR BADGE", REGULAR, sub, W / 2.0, y))
    bar_top = y - sub * 0.6
    bar_bottom = max(S_BAR_BOTTOM_MIN, 0.06 * inch) if small else 0.16 * inch
    bw = S_BAR_WIDTH if small else barcode_bar_width(code, W - 0.16 * inch)
    width = Code128(code, barWidth=bw, quiet=False).width
    return {"W": W, "H": H, "items": items, "code": code, "bar_width": bw, "bar_w": width, "bar_x": (W - width) / 2.0,
            "bar_bottom": bar_bottom, "bar_top": bar_top}


def _draw(c, lay: dict) -> None:
    c.setFillColor(colors.black)
    for txt, font, size, x, y in lay["items"]:
        c.setFont(font, size)
        c.drawCentredString(x, y, txt)
    Code128(lay["code"], barWidth=lay["bar_width"], barHeight=lay["bar_top"] - lay["bar_bottom"],
            quiet=False).drawOn(c, lay["bar_x"], lay["bar_bottom"])


def build_badges_pdf(badges: list, size: str = "4x2", start: int = 1) -> bytes:
    """badges: [(name, code)]. start: first label position on an Avery 6240 sheet (1-30)."""
    if size == "6240":
        return build_sheet_pdf(badges, lambda c, b, W, H: _draw(c, layout(*b, size="6240")), start=start, title=TITLE)
    if size != "4x2":
        raise ValueError(f"Badge size must be one of {', '.join(BADGE_SIZES)}.")
    if start != 1:
        raise ValueError("Start position is only for Avery 6240 sheets.")
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(4.0 * inch, 2.0 * inch))
    c.setTitle(f"Alexander Warehouse - {TITLE}")
    c.setAuthor("Alexander Warehouse OS")
    for name, code in badges:
        _draw(c, layout(name, code))
        c.showPage()
    c.save()
    return buf.getvalue()
