"""
Box labels (LPN), two sizes; Code 128 only (no QR): the barcode holds just the box number, e.g. LPN10000001.
  4x2   4 x 2 in, landscape, one label per page, for a 203 dpi thermal printer (or plain paper at 100 %). Below.
  6240  Avery 6240 sheet labels (2-5/8 x 1 in, 30 per Letter sheet): layout_6240(), further down.

4 x 2 in layout:

  LPN10000001                         TOTAL 24 PCS
  VDAW-045 · PINK                          (REPRINT)
  XS 4 · S 6 · M 6 · L 4 · XL 4     <- sizes: bold, the line read most often; wraps to 2 lines
  ||||||||||||||| Code 128 |||||||||||||||
  (bottom margin: the bars never touch the label edge)

Mixed boxes: "MIXED · n lines", then up to 3 content lines "STYLE COLOR SIZE QTY" and "+n more"; the barcode is a
little shorter to make room. Bars are whole printer dots (barcode_bar_width, 4+ dots here) with 10-module quiet
zones left and right. Nothing is cut silently: text that does not fit ends with "+n more" or "…"; the full contents
are always in Lookup. layout() computes every line and the barcode box; _draw() only paints it (tests use layout()).

Blank labels (state BLANK, printed before the box is filled): the box number in big text and its Code 128, nothing
else (a reprint adds a small "REPRINT"). layout_blank() / layout_blank_6240().
"""
import io

from reportlab.graphics.barcode.code128 import Code128
from reportlab.lib import colors
from reportlab.lib.units import inch
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.location_labels import barcode_bar_width

WIDTH_IN, HEIGHT_IN = 4.0, 2.0
MARGIN = 0.08 * inch            # left, right, top
BOTTOM = 0.14 * inch            # bottom: thermal labels can sit ~1 mm off; the bars stay clear of the edge
SMALLEST = 8.0                  # pt: below this a person can't read it at arm's length
SIZES_MIN = 10.0                # pt: the sizes line never goes below this (bold)
MIXED_LINES = 3                 # content lines shown on a mixed box
MIN_BAR_HEIGHT = 0.4 * inch
BOLD, REGULAR = "Helvetica-Bold", "Helvetica"


def fit_size(text: str, font: str, max_width: float, start: float, smallest: float) -> float:
    size = start
    while size > smallest and stringWidth(text, font, size) > max_width:
        size -= 0.5
    return size


def fits(text: str, font: str, size: float, width: float) -> bool:
    return stringWidth(text, font, size) <= width


def fit_parts(parts: list, font: str, size: float, max_width: float, sep: str = " · ") -> str:
    """Join as many parts as fit; the rest become '+n more'. Never cuts a part in half."""
    if not parts:
        return ""
    for keep in range(len(parts), 0, -1):
        more = len(parts) - keep
        txt = sep.join(parts[:keep]) + (f"{sep}+{more} more" if more else "")
        if fits(txt, font, size, max_width):
            return txt
    return f"+{len(parts)} more"


def ellipsize(text: str, font: str, size: float, width: float) -> str:
    """Shorten from the end with a visible '…' (never silently)."""
    if fits(text, font, size, width):
        return text
    while text and not fits(text + "…", font, size, width):
        text = text[:-1]
    return text.rstrip() + "…"


def _wrap_two(parts: list, font: str, size: float, width: float, sep: str = " · "):
    """Parts on at most 2 lines (never splitting a part), or None if they don't fit at this size."""
    line1 = []
    for i, p in enumerate(parts):
        trial = sep.join(line1 + [p])
        if fits(trial, font, size, width):
            line1.append(p)
            continue
        rest = parts[i:]
        line2 = sep.join(rest)
        return [sep.join(line1), line2] if line1 and fits(line2, font, size, width) else None
    return [sep.join(line1)]


def sizes_lines(parts: list, width: float) -> tuple:
    """(lines, size): bold sizes, as big as possible (14 pt down to SIZES_MIN), 1 line if it fits, else 2 lines,
    else 2 lines ending with '+n more'."""
    for size in [x / 2 for x in range(28, int(SIZES_MIN * 2) - 1, -1)]:        # 14, 13.5 ... 10
        if fits(" · ".join(parts), BOLD, size, width):
            return [" · ".join(parts)], size
        if size <= 12:                                                     # try 2 lines once 1 line needs < 12 pt
            two = _wrap_two(parts, BOLD, size, width)
            if two:
                return two, size
    # Too many sizes even for 2 lines at the smallest size: line 2 ends with "+n more".
    size = SIZES_MIN
    used = 0
    while used < len(parts) and fits(" · ".join(parts[:used + 1]), BOLD, size, width):
        used += 1
    if used == 0:                                    # one size alone is wider than the label: show it shortened
        return [ellipsize(parts[0], BOLD, size, width), fit_parts(parts[1:], BOLD, size, width)], size
    return [" · ".join(parts[:used]), fit_parts(parts[used:], BOLD, size, width)], size


def mixed_lines(lines: list, width: float) -> tuple:
    """(texts, more, size): up to MIXED_LINES lines 'STYLE COLOR SIZE QTY' and '+n more' (or None)."""
    shown = lines[:MIXED_LINES]
    more = f"+{len(lines) - len(shown)} more" if len(lines) > len(shown) else None
    texts = [f"{ln['style']} {ln['color']} {ln['size']}" for ln in shown]
    qtys = [str(ln["qty"]) for ln in shown]
    size = 11.0
    out = []
    for i, (t, q) in enumerate(zip(texts, qtys)):
        reserve = stringWidth(f"  {q}", BOLD, size)
        if more and i == len(shown) - 1:
            reserve += stringWidth(f"   {more}", BOLD, size)
        out.append((ellipsize(t, REGULAR, size, width - reserve), q))
    return out, more, size


def layout(view: dict, reprint: bool = False, width_in: float = WIDTH_IN, height_in: float = HEIGHT_IN) -> dict:
    """Every text item [(text, font, size, x, y, align)] and the barcode box of one label, in points."""
    W, H = width_in * inch, height_in * inch
    s = view["summary"]
    inner = W - 2 * MARGIN
    items = []

    total = f"TOTAL {s['total']} PCS"
    total_size = fit_size(total, BOLD, inner * 0.38, start=14, smallest=10)
    code = view["code"]
    code_size = fit_size(code, BOLD, inner - stringWidth(total, BOLD, total_size) - 0.15 * inch, start=26, smallest=16)
    y = H - MARGIN - code_size * 0.74
    items.append((code, BOLD, code_size, MARGIN, y, "left"))
    items.append((total, BOLD, total_size, W - MARGIN, y, "right"))

    head = f"MIXED · {s['line_count']} lines" if s["mixed"] else f"{s['style']} · {s['color']}"
    head_w = inner - (stringWidth("REPRINT", BOLD, 9) + 0.1 * inch if reprint else 0)
    head_size = fit_size(head, BOLD, head_w, start=15, smallest=11)
    head = ellipsize(head, BOLD, head_size, head_w)
    y -= head_size * 1.2
    items.append((head, BOLD, head_size, MARGIN, y, "left"))
    if reprint:
        items.append(("REPRINT", BOLD, 9, W - MARGIN, y, "right"))

    if s["mixed"]:
        rows, more, size = mixed_lines(view.get("lines") or [], inner)
        for i, (txt, qty) in enumerate(rows):
            y -= size * 1.22
            items.append((txt, REGULAR, size, MARGIN, y, "left"))
            qx = MARGIN + stringWidth(txt + "  ", REGULAR, size)
            items.append((qty, BOLD, size, qx, y, "left"))
            if more and i == len(rows) - 1:
                items.append((more, BOLD, size, W - MARGIN, y, "right"))
        last_size = size
    else:
        lines, size = sizes_lines(s["size_parts"], inner)
        for txt in lines:
            y -= size * 1.18
            items.append((txt, BOLD, size, MARGIN, y, "left"))
        last_size = size

    bar_top = y - last_size * 0.45          # clear of the last line's descenders
    bar_bottom = BOTTOM
    bw = barcode_bar_width(code, inner)
    bar = Code128(code, barWidth=bw, barHeight=bar_top - bar_bottom, quiet=False)
    return {"W": W, "H": H, "items": items, "code": code, "bar_width": bw, "bar_x": (W - bar.width) / 2.0,
            "bar_w": bar.width, "bar_bottom": bar_bottom, "bar_top": bar_top}


def is_blank(view: dict) -> bool:
    return view.get("state") == "BLANK"


def layout_blank(code: str, reprint: bool = False, width_in: float = WIDTH_IN, height_in: float = HEIGHT_IN) -> dict:
    """Blank 4 x 2 in label: the number, big and centred, then the barcode down to the bottom margin."""
    W, H = width_in * inch, height_in * inch
    inner = W - 2 * MARGIN
    items = []
    tag_w = stringWidth("REPRINT", BOLD, 9) + 0.1 * inch if reprint else 0
    size = fit_size(code, BOLD, inner - 2 * tag_w, start=40, smallest=20)
    y = H - MARGIN - size * 0.74
    items.append((code, BOLD, size, W / 2.0, y, "center"))
    if reprint:
        items.append(("REPRINT", BOLD, 9, W - MARGIN, H - MARGIN - 9 * 0.74, "right"))
    bar_top = y - size * 0.28
    bar_bottom = BOTTOM
    bw = barcode_bar_width(code, inner)
    bar = Code128(code, barWidth=bw, barHeight=bar_top - bar_bottom, quiet=False)
    return {"W": W, "H": H, "items": items, "code": code, "bar_width": bw, "bar_x": (W - bar.width) / 2.0,
            "bar_w": bar.width, "bar_bottom": bar_bottom, "bar_top": bar_top}


def _paint(c, lay: dict):
    for txt, font, size, x, y, align in lay["items"]:
        c.setFont(font, size)
        {"right": c.drawRightString, "center": c.drawCentredString}.get(align, c.drawString)(x, y, txt)
    bar = Code128(lay["code"], barWidth=lay["bar_width"], barHeight=lay["bar_top"] - lay["bar_bottom"], quiet=False)
    bar.drawOn(c, lay["bar_x"], lay["bar_bottom"])


def _draw(c, view: dict, reprint: bool):
    lay = layout_blank(view["code"], reprint) if is_blank(view) else layout(view, reprint)
    W, H = lay["W"], lay["H"]
    c.setFillColor(colors.white)
    c.rect(0, 0, W, H, stroke=0, fill=1)
    c.setFillColor(colors.black)
    _paint(c, lay)


# ------------------------------------------------------------------------------------------- Avery 6240 (2-5/8 x 1 in)
# Matches the sample printed and scanned OK (owner, 2026-12):
#   LPN10000001                 TOTAL 24 PCS      <- bold ~11 pt
#   VDAW-045 · PINK · M 24                         <- bold, shrinks to fit (10 -> 6.5 pt); sizes / mixed lines end "+n more"
#   ||||||||||| Code 128 |||||||||||               <- bars 0.0135 in, 0.48 in tall, 10-module quiet zones
S_PAD_X = 0.08 * inch
S_PAD_TOP = 0.06 * inch
S_HEAD = 11.0                   # pt, line 1
S_HEAD_MIN = 9.0                # line 1 shrinks only when REPRINT needs the room
S_LINE2_MAX, S_LINE2_MIN = 10.0, 6.5
S_BAR_WIDTH = 0.0135 * inch     # narrowest bar (one module)
S_BAR_HEIGHT = 0.48 * inch
S_BAR_BOTTOM_MIN = 0.05 * inch  # the bars never reach the label edge
S_QUIET_MODULES = 10


def _line2_parts(s: dict) -> tuple:
    """(head, parts): head is always shown; parts are dropped from the end into '+n more' if they don't fit."""
    if s["mixed"]:
        return "MIXED", list(s["size_parts"])
    head = f"{s['style']} · {s['color']}"
    return head, list(s["size_parts"])


def line2_6240(s: dict, width: float) -> tuple:
    """(text, size) of line 2. Biggest size (10 -> 6.5 pt) at which everything fits; at 6.5 pt the size / mixed list
    ends with '+n more' and a too-long head ends with '…'. Never cut silently."""
    head, parts = _line2_parts(s)
    full = " · ".join([head] + parts)
    size = S_LINE2_MAX
    while size > S_LINE2_MIN:
        if fits(full, BOLD, size, width):
            return full, size
        size -= 0.5
    size = S_LINE2_MIN
    if fits(full, BOLD, size, width):
        return full, size
    for keep in range(len(parts) - 1, 0, -1):           # drop parts from the end, always show "+n more"
        txt = " · ".join([head] + parts[:keep] + [f"+{len(parts) - keep} more"])
        if fits(txt, BOLD, size, width):
            return txt, size
    if len(parts) > 1:                                  # not even one whole part fits: the first one, shortened
        more = f" · +{len(parts) - 1} more"
        room = width - stringWidth(f"{head} · ", BOLD, size) - stringWidth(more, BOLD, size)
        if room >= stringWidth("XXXXXX…", BOLD, size):
            return f"{head} · " + ellipsize(parts[0], BOLD, size, room) + more, size
    # The head itself is too long: shorten it visibly. One size keeps its "SIZE qty" whole; more become "+n more".
    tail = f" · {parts[0]}" if len(parts) == 1 else (f" · +{len(parts)} more" if parts else "")
    return ellipsize(head, BOLD, size, width - stringWidth(tail, BOLD, size)) + tail, size


def layout_6240(view: dict, reprint: bool = False) -> dict:
    """Every text item and the barcode box of one Avery 6240 box label, in points, (0, 0) = label bottom-left."""
    from app.label_sheets import AVERY_6240
    W, H = AVERY_6240.label_w, AVERY_6240.label_h
    s = view["summary"]
    code = view["code"]
    inner = W - 2 * S_PAD_X
    total = f"TOTAL {s['total']} PCS"
    items = []

    size = S_HEAD
    gap = 0.08 * inch
    tag = "REPRINT" if reprint else ""
    tag_size = 6.0
    while True:
        need = stringWidth(code, BOLD, size) + stringWidth(total, BOLD, size) + gap
        if tag:
            need += stringWidth(tag, BOLD, tag_size) + gap
        if need <= inner or size <= S_HEAD_MIN:
            break
        size -= 0.5
    y1 = H - S_PAD_TOP - size * 0.72
    items.append((code, BOLD, size, S_PAD_X, y1, "left"))
    items.append((total, BOLD, size, W - S_PAD_X, y1, "right"))
    if tag:
        left = S_PAD_X + stringWidth(code, BOLD, size)
        right = W - S_PAD_X - stringWidth(total, BOLD, size)
        items.append((tag, BOLD, tag_size, (left + right) / 2.0, y1, "center"))

    text, size2 = line2_6240(s, inner)
    y2 = y1 - size * 0.24 - size2 * 0.95
    items.append((text, BOLD, size2, S_PAD_X, y2, "left"))

    bar = Code128(code, barWidth=S_BAR_WIDTH, barHeight=S_BAR_HEIGHT, quiet=False)
    bar_top = y2 - size2 * 0.24 - 1.5
    bar_bottom = bar_top - S_BAR_HEIGHT
    return {"W": W, "H": H, "items": items, "code": code, "bar_width": S_BAR_WIDTH, "bar_x": (W - bar.width) / 2.0,
            "bar_w": bar.width, "bar_bottom": bar_bottom, "bar_top": bar_top}


def layout_blank_6240(code: str, reprint: bool = False) -> dict:
    """Blank Avery 6240 label: the number (bold, centred) and a taller barcode (same bar width as the box labels)."""
    from app.label_sheets import AVERY_6240
    W, H = AVERY_6240.label_w, AVERY_6240.label_h
    size = 14.0
    y = H - S_PAD_TOP - size * 0.72
    items = [(code, BOLD, size, W / 2.0, y, "center")]
    if reprint:
        items.append(("REPRINT", BOLD, 6.0, W - S_PAD_X, y, "right"))
    bar = Code128(code, barWidth=S_BAR_WIDTH, barHeight=S_BAR_HEIGHT, quiet=False)
    bar_top = y - size * 0.3
    bar_bottom = max(S_BAR_BOTTOM_MIN, 0.08 * inch)
    return {"W": W, "H": H, "items": items, "code": code, "bar_width": S_BAR_WIDTH, "bar_x": (W - bar.width) / 2.0,
            "bar_w": bar.width, "bar_bottom": bar_bottom, "bar_top": bar_top}


def _draw_6240(c, item, W, H):
    view, reprint = item
    lay = layout_blank_6240(view["code"], reprint) if is_blank(view) else layout_6240(view, reprint)
    c.setFillColor(colors.black)
    _paint(c, lay)


BOX_LABEL_SIZES = ("4x2", "6240")


def build_box_labels_pdf(views: list, reprint_flags: list | None = None, size: str = "4x2", start: int = 1) -> bytes:
    """size '4x2' (thermal, one label per page) or '6240' (Avery 6240 Letter sheet, first label at position start)."""
    flags = reprint_flags or [False] * len(views)
    if size == "6240":
        from app.label_sheets import build_sheet_pdf
        return build_sheet_pdf(list(zip(views, flags)), _draw_6240, start=start, title="Box labels (LPN)")
    if size != "4x2":
        raise ValueError(f"Box label size must be one of {', '.join(BOX_LABEL_SIZES)}.")
    if start != 1:
        raise ValueError("Start position is only for Avery 6240 sheets.")
    W, H = WIDTH_IN * inch, HEIGHT_IN * inch
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    c.setTitle("Alexander Warehouse - Box labels (LPN)")
    c.setAuthor("Alexander Warehouse OS")
    for view, again in zip(views, flags):
        _draw(c, view, again)
        c.showPage()
    c.save()
    return buf.getvalue()
