"""
Part 2 location labels (PDF) and code lookup helpers.

Every label carries the code two ways: printed large (to read and type) and a Code 128 barcode holding just the code
(e.g. R8-S32-L2), read by the app's camera scanner and by scanner guns. No QR (owner, 2026-12). Older labels with a
QR (plain code or a link ending with the code) still scan: the lookup accepts a plain code, a link ending with the
code, or a typed code.

Sizes (SIZES, chosen per print; the default comes from LOCATION_LABEL_SIZE, "4x6" when unset):
  4x6   Zebra thermal, portrait, one label per page (same roll as Allbirds)
  4x2   Zebra thermal, landscape, one label per page
  6240  Avery 6240 sheet labels, 2-5/8 x 1 in, 30 per Letter sheet, "start at position N" for a partly used sheet

Printing: one spot, one row, wall, special spots, all, or a selection ("print many": codes and ranges such as
R8-S30-L1..R8-S32-L4, see resolve_selection).
"""
import io
import math
import os
import re
from types import SimpleNamespace

import segno
from reportlab.graphics.barcode.code128 import Code128
from reportlab.lib import colors
from reportlab.lib.units import inch
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

DEFAULT_SIZE = "4x6"
SIZES = {"4x6": (4.0, 6.0), "4x2": (4.0, 2.0), "6240": None}   # sizes that can be chosen per print (6240 = sheet)
SHEET_SIZES = ("6240",)
MAX_LABELS = 500                                 # most labels in one selection PDF
TEST_LABEL_CODE = "R8-S32-L2"
AREA_TEXT = {"SHELF": "Shelf", "GROUND_FRONT": "Ground front", "GROUND_BACK": "Ground back",
             "WALL_FRONT": "Wall front", "WALL_BACK": "Wall back"}
SPECIAL_TEXT = {"RECEIVING": "Receiving", "STAGING": "Staging", "DAMAGE": "Damaged goods"}

PRINTER_DOT = 72.0 / 203.0       # one dot of a 203 dpi Zebra, in points: bars are whole dots wide
BARCODE_QUIET_MODULES = 10       # Code 128 needs a clear zone of 10 bar widths on each side


def size_key(value):
    """'4x6' / '4x2' / '6240' (any case, spaces ignored; 'Avery 6240' too) -> the SIZES key, or None if unknown."""
    key = "".join(str(value or "").split()).lower().replace("avery", "")
    return key if key in SIZES else None


def label_settings() -> str:
    """The default size key from LOCATION_LABEL_SIZE; unset or not one of SIZES -> 4x6."""
    return size_key(os.getenv("LOCATION_LABEL_SIZE")) or DEFAULT_SIZE


def normalize_scan(raw: str) -> str:
    """A scanned or typed value -> location code: QR link / path ending with the code, barcode or typed code."""
    value = (raw or "").strip().rstrip("/")
    return value.rsplit("/", 1)[-1].strip().upper()


def describe(loc) -> str:
    if loc.location_type != "STORAGE":
        return SPECIAL_TEXT.get(loc.location_type, loc.location_type.title())
    parts = [] if loc.row_no is None else [f"Row {loc.row_no}"]
    parts.append(AREA_TEXT.get(loc.area, loc.area))
    if loc.section_no is not None:
        parts.append(f"Section {loc.section_no}")
    parts.append(f"Level {loc.level_no}")
    return " · ".join(parts)


def make_qr(data: str):
    """Always a regular QR code (three finder squares). segno.make picks a Micro QR for short content (e.g. an LPN
    number), which phone cameras can't read, so Micro is never allowed. (Location labels no longer carry a QR; the
    /scan-test sheet still prints one.)"""
    return segno.make_qr(data, error="m")


def _draw_qr(c, data: str, x0: float, y0: float, size: float):
    q = make_qr(data)
    matrix = q.matrix
    n = len(matrix)
    cell = size / float(n)
    p = c.beginPath()
    for r_idx, row in enumerate(matrix):
        y = y0 + (n - 1 - r_idx) * cell
        c_idx = 0
        while c_idx < n:
            if row[c_idx]:
                start = c_idx
                while c_idx < n and row[c_idx]:
                    c_idx += 1
                p.rect(x0 + start * cell, y, (c_idx - start) * cell + 0.04, cell + 0.04)
            else:
                c_idx += 1
    c.setFillColor(colors.black)
    c.drawPath(p, stroke=0, fill=1)


def barcode_bar_width(code: str, available: float) -> float:
    """Narrowest-bar width in points: whole printer dots, as wide as fits with the quiet zones, at least 2 dots."""
    modules = Code128(code, barWidth=1, quiet=False).width
    dots = math.floor(available / (modules + 2 * BARCODE_QUIET_MODULES) / PRINTER_DOT)
    return max(2, min(dots, 6)) * PRINTER_DOT


def _draw_barcode(c, code: str, center_x: float, y: float, available: float, height: float):
    bw = barcode_bar_width(code, available)
    bc = Code128(code, barWidth=bw, barHeight=height, quiet=False)
    bc.drawOn(c, center_x - bc.width / 2.0, y)


def _fit(text: str, font: str, max_width: float, start: float, smallest: float) -> float:
    size = start
    while size > smallest and stringWidth(text, font, size) > max_width:
        size -= 0.5
    return size


def _centered(c, text, font, size, x, y):
    c.setFont(font, size)
    c.drawCentredString(x, y, text)


def _tag(loc) -> str:
    return "PART 2" + ("" if loc.is_active else " · DEACTIVATED")


def _draw_portrait(c, loc, W, H):
    """4x6: code on top, description, PART 2, a line, then a large Code 128 barcode with the code under it."""
    m = 0.18 * inch
    cx = W / 2.0
    inner = W - 2 * m
    y = H - m
    code_size = _fit(loc.code, "Helvetica-Bold", inner, start=H * 0.14, smallest=14)
    y -= code_size * 0.82
    c.setFillColor(colors.black)
    _centered(c, loc.code, "Helvetica-Bold", code_size, cx, y)
    desc = describe(loc)
    desc_size = _fit(desc, "Helvetica", inner, start=H * 0.042, smallest=8)
    y -= desc_size * 1.7
    _centered(c, desc, "Helvetica", desc_size, cx, y)
    tag_size = H * 0.036
    y -= tag_size * 1.5
    _centered(c, _tag(loc), "Helvetica-Bold", tag_size, cx, y)
    y -= tag_size * 0.9
    c.setLineWidth(1.5)
    c.line(m, y, W - m, y)

    note_size = max(7.0, H * 0.026)
    code_txt = max(12.0, H * 0.04)
    bar_y = m + note_size * 1.5 + code_txt * 1.4
    bar_h = min(2.4 * inch, y - 0.3 * inch - bar_y)
    bar_y += (y - 0.3 * inch - bar_y - bar_h) / 2.0
    _draw_barcode(c, loc.code, cx, bar_y, inner, bar_h)
    _centered(c, loc.code, "Helvetica-Bold", code_txt, cx, bar_y - code_txt * 1.2)
    _centered(c, "Scan the barcode: app camera or scanner gun", "Helvetica", note_size, cx, m)


def _draw_landscape(c, loc, W, H):
    """4x2: the code large across the top, description and PART 2, then a wide Code 128 barcode."""
    m = 0.12 * inch
    cx = W / 2.0
    inner = W - 2 * m
    c.setFillColor(colors.black)
    code_size = _fit(loc.code, "Helvetica-Bold", inner, start=H * 0.3, smallest=14)
    y = H - m - code_size * 0.74
    _centered(c, loc.code, "Helvetica-Bold", code_size, cx, y)
    sub = f"{describe(loc)} · {_tag(loc)}"
    sub_size = _fit(sub, "Helvetica", inner, start=max(7.0, H * 0.065), smallest=6)
    y -= code_size * 0.26 + sub_size * 1.15
    _centered(c, sub, "Helvetica", sub_size, cx, y)
    bar_y = 0.14 * inch                  # thermal labels can sit ~1 mm off: the bars stay clear of the edge
    bar_h = y - sub_size * 0.5 - bar_y
    _draw_barcode(c, loc.code, cx, bar_y, inner, bar_h)


# Avery 6240 location label (2-5/8 x 1 in): the code big on top, Code 128 under it. Same bar width as the box label
# sample that was printed and scanned OK (0.0135 in); quiet zones of 10 modules stay inside the label.
L6240_PAD_X = 0.08 * inch
L6240_PAD_TOP = 0.06 * inch
L6240_BAR_WIDTH = 0.0135 * inch
L6240_BAR_BOTTOM = 0.08 * inch
L6240_BAR_MAX = 0.5 * inch


def layout_6240(loc) -> dict:
    from app.label_sheets import AVERY_6240
    W, H = AVERY_6240.label_w, AVERY_6240.label_h
    inner = W - 2 * L6240_PAD_X
    size = _fit(loc.code, "Helvetica-Bold", inner, start=22, smallest=10)
    y = H - L6240_PAD_TOP - size * 0.72
    items = [(loc.code, "Helvetica-Bold", size, W / 2.0, y, "center")]
    if not loc.is_active:
        items.append(("DEACTIVATED", "Helvetica-Bold", 6, W - L6240_PAD_X, H - L6240_PAD_TOP - 5, "right"))
    bar_top = y - size * 0.24 - 2
    bar_bottom = max(L6240_BAR_BOTTOM, bar_top - L6240_BAR_MAX)
    bar = Code128(loc.code, barWidth=L6240_BAR_WIDTH, barHeight=bar_top - bar_bottom, quiet=False)
    return {"W": W, "H": H, "items": items, "code": loc.code, "bar_width": L6240_BAR_WIDTH,
            "bar_x": (W - bar.width) / 2.0, "bar_w": bar.width, "bar_bottom": bar_bottom, "bar_top": bar_top}


def _draw_6240(c, loc, W, H):
    lay = layout_6240(loc)
    c.setFillColor(colors.black)
    for txt, font, size, x, y, align in lay["items"]:
        c.setFont(font, size)
        {"right": c.drawRightString, "center": c.drawCentredString}.get(align, c.drawString)(x, y, txt)
    bar = Code128(lay["code"], barWidth=lay["bar_width"], barHeight=lay["bar_top"] - lay["bar_bottom"], quiet=False)
    bar.drawOn(c, lay["bar_x"], lay["bar_bottom"])


def build_labels_pdf(locations, size: str = DEFAULT_SIZE, start: int = 1) -> bytes:
    """size '4x6' / '4x2': one label per page, black on white (Zebra). '6240': Avery 6240 sheets, the first label at
    position `start` (1 = top left)."""
    if size in SHEET_SIZES:
        from app.label_sheets import build_sheet_pdf
        return build_sheet_pdf(list(locations), _draw_6240, start=start, title="Part 2 location labels")
    if size not in SIZES:
        raise ValueError(f"Label size must be one of {', '.join(SIZES)}.")
    if start != 1:
        raise ValueError("Start position is only for Avery 6240 sheets.")
    width_in, height_in = SIZES[size]
    W, H = width_in * inch, height_in * inch
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    c.setTitle("Alexander Warehouse - Part 2 location labels")
    c.setAuthor("Alexander Warehouse OS")
    draw = _draw_portrait if H >= W else _draw_landscape
    for loc in locations:
        c.setFillColor(colors.white)
        c.rect(0, 0, W, H, stroke=0, fill=1)
        draw(c, loc, W, H)
        c.showPage()
    c.save()
    return buf.getvalue()


def chosen_size(value):
    """A size chosen for one print -> its SIZES key; None when not given; ValueError when not one of SIZES."""
    if value is None or not str(value).strip():
        return None
    key = size_key(value)
    if key is None:
        raise ValueError(f"Label size must be one of {', '.join(SIZES)}.")
    return key


def test_label_location(code: str = TEST_LABEL_CODE):
    """A stand-in location for the test label (not read from or written to the database)."""
    p = parse_code(code)
    if p is None or p["area"] is None:
        raise ValueError(f"'{code}' is not a storage location code like {TEST_LABEL_CODE}.")
    return SimpleNamespace(code=normalize_scan(code), location_type="STORAGE", area=p["area"], row_no=p["row"],
                           section_no=p["section"], level_no=p["level"], is_active=True)


# ----------------------------------------------------------------------------- print many (selection)
_CODE_RE = {
    "SHELF": re.compile(r"^R(\d+)-S(\d+)-L(\d+)$"),
    "GROUND_FRONT": re.compile(r"^R(\d+)-GF-L(\d+)$"),
    "GROUND_BACK": re.compile(r"^R(\d+)-GB-L(\d+)$"),
    "WALL_FRONT": re.compile(r"^W-SF-L(\d+)$"),
    "WALL_BACK": re.compile(r"^W-SB-L(\d+)$"),
}
_SPECIAL_RE = re.compile(r"^R-[A-Z]+$")


def parse_code(code: str):
    """A location code -> {area, row, section, level}; special spots (R-RECV ...) -> area None; None if not a code."""
    c = normalize_scan(code)
    for area, rx in _CODE_RE.items():
        m = rx.match(c)
        if m:
            g = [int(x) for x in m.groups()]
            if area == "SHELF":
                return {"area": area, "row": g[0], "section": g[1], "level": g[2]}
            if area.startswith("GROUND"):
                return {"area": area, "row": g[0], "section": None, "level": g[1]}
            return {"area": area, "row": None, "section": None, "level": g[0]}
    if _SPECIAL_RE.match(c):
        return {"area": None, "row": None, "section": None, "level": None}
    return None


def parse_selection(spec: str):
    """'R3-S5-L2, R8-S30-L1..R8-S32-L4' -> (codes, ranges, errors). Separators: comma, semicolon, space, new line.
    A range joins two codes of the same kind with '..': same row (and area); every section and level in between."""
    text = re.sub(r"\s*\.\.\s*", "..", str(spec or ""))
    codes, ranges, errors = [], [], []
    for token in re.split(r"[\s,;]+", text.strip()):
        if not token:
            continue
        if ".." in token:
            parts = token.split("..")
            ends = [parse_code(x) for x in parts] if len(parts) == 2 else [None]
            if len(parts) != 2 or None in ends:
                errors.append(f"'{token}' is not a range like R8-S30-L1..R8-S32-L4")
            elif ends[0]["area"] is None or ends[0]["area"] != ends[1]["area"] or ends[0]["row"] != ends[1]["row"]:
                errors.append(f"'{token}': both ends must be the same kind of spot in the same row")
            else:
                ranges.append((normalize_scan(parts[0]), normalize_scan(parts[1])))
        elif parse_code(token) is None:
            errors.append(f"'{token}' is not a location code")
        else:
            codes.append(normalize_scan(token))
    return codes, ranges, errors


def _in_range(loc, a, b) -> bool:
    if loc.location_type != "STORAGE" or loc.area != a["area"] or loc.row_no != a["row"]:
        return False
    lo_l, hi_l = sorted((a["level"], b["level"]))
    if not lo_l <= (loc.level_no or 0) <= hi_l:
        return False
    if a["area"] != "SHELF":
        return True
    lo_s, hi_s = sorted((a["section"], b["section"]))
    return lo_s <= (loc.section_no or 0) <= hi_s


def resolve_selection(spec: str, locations) -> dict:
    """What a selection would print, from ALL locations (active and deactivated). Nothing is guessed:
    a typed code or range end that is no location is listed as missing; deactivated spots are listed, not printed."""
    codes, ranges, errors = parse_selection(spec)
    by_code = {loc.code: loc for loc in locations}
    chosen, missing = {}, []
    for c in codes:
        if c in by_code:
            chosen[c] = by_code[c]
        elif c not in missing:
            missing.append(c)
    for start, end in ranges:
        for c in (start, end):
            if c not in by_code and c not in missing:
                missing.append(c)
        a, b = parse_code(start), parse_code(end)
        for loc in locations:
            if _in_range(loc, a, b):
                chosen[loc.code] = loc
    ordered = sorted(chosen.values(), key=label_order)
    return {"print": [x for x in ordered if x.is_active], "inactive": [x.code for x in ordered if not x.is_active],
            "missing": missing, "errors": errors}


def label_order(loc):
    """Walking-friendly print order: rows 1.., then wall, then special spots; shelf by section and level."""
    area_rank = {"SHELF": 0, "GROUND_FRONT": 1, "GROUND_BACK": 2, "WALL_FRONT": 3, "WALL_BACK": 4}
    special = loc.location_type != "STORAGE"
    return (special, loc.row_no is None, loc.row_no or 0, area_rank.get(loc.area, 9), loc.section_no or 0,
            loc.level_no or 0, loc.code)
