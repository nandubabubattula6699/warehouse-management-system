"""Avery 6240 sheet labels (2-5/8 x 1 in, 30 per Letter sheet) for boxes and locations, "start at position N", and
location labels with Code 128 only (no QR). Every barcode on a generated 6240 sheet is read back from the PDF and
decoded (pure Python, always runs; zxing-wasm as well where node is installed)."""
import json
import shutil
import subprocess

import pytest
from reportlab.graphics.barcode.code128 import _patterns
from reportlab.lib.units import inch
from reportlab.pdfbase.pdfmetrics import stringWidth

from app.box_labels import S_LINE2_MIN, build_box_labels_pdf, layout_6240
from app.label_sheets import AVERY_6240, parse_start
from app.location_labels import build_labels_pdf, layout_6240 as location_layout_6240
from app.location_labels import test_label_location as spot
from tests import label_pdf_reader as reader
from tests.conftest import ROOT
from tests.test_boxes import HUGE, MANY_SIZES, MIXED20, MIXED3, SINGLE, SIZES, TEN_SIZES, _view

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
S = AVERY_6240
CASES = [SINGLE, SIZES, TEN_SIZES, MANY_SIZES, MIXED3, MIXED20, HUGE]
LOCATION_CODES = ["R6-S11-L1", "R16-S32-L4", "R99-S99-L9", "R1-GF-L1", "R14-GB-L2", "W-SF-L1", "W-SB-L9",
                  "R8-S32-L2", "R3-S5-L2", "R12-S10-L2"]


# ------------------------------------------------------------------------------------------------ the sheet
def test_avery_6240_geometry():
    assert (S.cols, S.rows, S.per_sheet) == (3, 10, 30)
    assert (S.label_w, S.label_h) == (2.625 * inch, 1.0 * inch)
    assert S.origin(1) == (0.1875 * inch, (11 - 0.5 - 1) * inch)              # top left
    assert S.origin(2)[0] == pytest.approx(0.1875 * inch + 2.75 * inch)       # column pitch 2.75 in
    assert S.origin(4) == (0.1875 * inch, (11 - 0.5 - 2) * inch)              # second row: no row gap
    x, y = S.origin(30)
    assert x + S.label_w == pytest.approx((8.5 - 0.1875) * inch) and y == pytest.approx(0.5 * inch)


@pytest.mark.parametrize("value,expect", [(None, 1), ("", 1), ("1", 1), (" 7 ", 7), (30, 30)])
def test_start_position(value, expect):
    assert parse_start(value) == expect


@pytest.mark.parametrize("value", ["0", "31", "-1", "2.5", "abc", "7a"])
def test_start_position_refuses_anything_else(value):
    with pytest.raises(ValueError, match="1 to 30"):
        parse_start(value)


# ------------------------------------------------------------------------------------------------ box label layout
@pytest.mark.parametrize("lines", CASES)
@pytest.mark.parametrize("reprint", [False, True])
def test_box_6240_layout_fits_and_never_touches_the_barcode(lines, reprint):
    lay = layout_6240(_view(lines), reprint)
    W, H = lay["W"], lay["H"]
    assert (W, H) == (S.label_w, S.label_h)
    boxes = []
    for txt, font, size, x, y, align in lay["items"]:
        w = stringWidth(txt, font, size)
        left = {"right": x - w, "center": x - w / 2}.get(align, x)
        assert left >= 0.08 * inch - 0.01 and left + w <= W - 0.08 * inch + 0.01, txt     # inside the side margins
        assert y + size * 0.75 <= H - 0.03 * inch, txt                                     # below the top edge
        assert y - size * 0.22 >= lay["bar_top"], txt                                      # no text over the bars
        boxes.append((left, left + w, y, txt))
    line1 = [b for b in boxes if b[2] == boxes[0][2]]
    line1.sort()
    for a, b in zip(line1, line1[1:]):
        assert a[1] + 2 <= b[0], (a[3], b[3])                                             # line 1 items don't touch
    # Barcode: 0.0135 in bars, ~0.48 in tall, 10-module quiet zones inside the label, clear of the bottom edge.
    assert lay["bar_width"] == pytest.approx(0.0135 * inch)
    assert lay["bar_top"] - lay["bar_bottom"] == pytest.approx(0.48 * inch)
    assert lay["bar_bottom"] >= 0.05 * inch
    quiet = 10 * lay["bar_width"]
    assert lay["bar_x"] - quiet >= 0.02 * inch and lay["bar_x"] + lay["bar_w"] + quiet <= W - 0.02 * inch
    texts = [i[0] for i in lay["items"]]
    assert texts[:2] == ["LPN10000001", f"TOTAL {sum(x[3] for x in lines)} PCS"]
    assert lay["items"][0][2] >= 9 and lay["items"][0][1] == "Helvetica-Bold"
    assert ("REPRINT" in texts) == reprint
    line2 = lay["items"][-1]
    assert line2[1] == "Helvetica-Bold" and line2[2] >= S_LINE2_MIN


def _line2(lines):
    return layout_6240(_view(lines))["items"][-1]


def test_box_6240_line2_contents():
    txt, _, size, *_ = _line2(SINGLE)
    assert txt == "TEST-MUG · WHITE · OS 12" and size == 10                      # STYLE · COLOR · SIZE qty
    txt, _, size, *_ = _line2([("VDAW-045", "PINK", "M", 24)])
    assert txt == "VDAW-045 · PINK · M 24"
    assert _line2(SIZES)[0] == "VDAW-045 · PINK · XS 4 · S 6 · M 6 · L 4 · XL 4"   # multi-size: the size list
    many = _line2(MANY_SIZES)[0]
    assert many.startswith("VDSW-2092 SND · BLACK · 20 1 · ") and many.endswith(" more")
    shown = many.split(" · ")[2:-1]
    assert int(many.split("+")[-1].split()[0]) + len(shown) == 40                # nothing lost: shown + "n more" = all
    mixed = _line2(MIXED3)[0]
    assert mixed.startswith("MIXED · TEST-MUG WHITE OS 6")
    m20 = _line2(MIXED20)[0]
    assert m20.startswith("MIXED · VDBP-010") and m20.endswith(" more")
    huge = _line2(HUGE)[0]
    assert "…" in huge and huge.endswith(" · M 1")                               # shortened visibly, size kept


# ------------------------------------------------------------------------------------------------ location layout
@pytest.mark.parametrize("code", LOCATION_CODES)
def test_location_6240_layout(code):
    lay = location_layout_6240(spot(code))
    W, H = lay["W"], lay["H"]
    txt, font, size, x, y, align = lay["items"][0]
    assert txt == code and font == "Helvetica-Bold" and size >= 16                # the code, big
    w = stringWidth(txt, font, size)
    assert x - w / 2 >= 0.08 * inch - 0.01 and x + w / 2 <= W - 0.08 * inch + 0.01
    assert y - size * 0.22 >= lay["bar_top"] and y + size * 0.75 <= H
    assert lay["bar_width"] == pytest.approx(0.0135 * inch)
    assert lay["bar_top"] - lay["bar_bottom"] >= 0.4 * inch and lay["bar_bottom"] >= 0.05 * inch
    quiet = 10 * lay["bar_width"]
    assert lay["bar_x"] - quiet >= 0 and lay["bar_x"] + lay["bar_w"] + quiet <= W


# ------------------------------------------------------------------------------------------------ PDFs
def test_pdf_pages_and_start_position():
    views = [_view(SINGLE, f"LPN1000{n:04d}") for n in range(1, 32)]
    pdf = build_box_labels_pdf(views, size="6240", start=1)
    assert len(reader.page_streams(pdf)) == 2                                     # 31 labels = 2 sheets
    assert len(reader.page_streams(build_box_labels_pdf(views[:25], size="6240", start=7))) == 2   # 6..30 = 25 > 24
    assert len(reader.page_streams(build_box_labels_pdf(views[:24], size="6240", start=7))) == 1
    with pytest.raises(ValueError):
        build_box_labels_pdf(views[:1], size="4x2", start=2)
    with pytest.raises(ValueError):
        build_box_labels_pdf(views[:1], size="4x6")


def test_location_labels_have_no_qr_any_size():
    for key in ("4x6", "4x2", "6240"):
        pdf = build_labels_pdf([spot("R6-S11-L1")], key)
        rects = [r for s in reader.page_streams(pdf) for r in reader.filled_rects(s)]
        # Only Code 128 bars: all of one height, and no square QR modules.
        heights = {round(h, 3) for _, _, w, h in rects if w < 20}
        assert len(heights) == 1, (key, heights)
        assert not any(abs(w - h) < 0.01 and w < 10 for _, _, w, h in rects), key


def test_standard_code128_table_matches_reportlab():
    def rl(p):
        return "".join(str(ord(ch.lower()) - ord("a") + 1) for ch in p)
    assert {v: rl(p) for v, p in _patterns.items() if v < 106} == {v: p for p, v in reader.PATTERNS.items() if v < 106}
    good = [255] * 5 + _row("R6-S11-L1") + [255] * 5
    assert reader.decode_code128_row(good) == "R6-S11-L1"
    bad = list(good)
    i = bad.index(0, 60)                    # widen one bar inside the data: wrong pattern or checksum, never a read
    bad[i - 3:i] = [0, 0, 0]
    with pytest.raises(ValueError):
        reader.decode_code128_row(bad)


def _row(code, px=3):
    from reportlab.graphics.barcode.code128 import Code128
    bc = Code128(code, barWidth=1, quiet=False)
    bc.validate()
    bc.encode()
    bc.decompose()
    row, black = [], True
    for ch in bc.decomposed:
        row += [0 if black else 255] * (px * (ord(ch.upper()) - ord("A") + 1))
        black = not black
    return row


def _sheet_cells(pdf):
    """[(page, position, image at dpi, rects)] for every label position that has bars."""
    out = []
    for page, stream in enumerate(reader.page_streams(pdf)):
        rects = reader.filled_rects(stream)
        for pos in range(1, S.per_sheet + 1):
            x0, y0 = S.origin(pos)
            mine = [r for r in rects if x0 <= r[0] < x0 + S.label_w and y0 <= r[1] < y0 + S.label_h]
            for r in mine:                     # every bar stays inside its own label
                assert r[0] + r[2] <= x0 + S.label_w and r[1] + r[3] <= y0 + S.label_h, (page, pos)
            if mine:
                out.append((page, pos, x0, y0, mine))
    assert sum(len(c[4]) for c in out) == sum(len(reader.filled_rects(s)) for s in reader.page_streams(pdf))
    return out


def _decode_cells(pdf, dpi):
    found = []
    for page, pos, x0, y0, rects in _sheet_cells(pdf):
        img = reader.rasterize(rects, x0, y0, S.label_w, S.label_h, dpi)
        lo, hi = min(r[1] for r in rects), max(r[1] + r[3] for r in rects)
        texts = set()
        for frac in (0.2, 0.5, 0.8):           # three scan lines through the bars
            y = lo + (hi - lo) * frac
            row_px = round((y0 + S.label_h - y) * dpi / 72.0)
            row = [img.getpixel((x, row_px)) for x in range(img.width)]
            texts.add(reader.decode_code128_row(row))
            module_px = 0.0135 * dpi
            left, right = reader.quiet_zone_modules(row, module_px)
            assert left >= 9.5 and right >= 9.5, (page, pos, left, right)     # quiet zones inside the label
        assert len(texts) == 1
        found.append((page, pos, texts.pop(), img))
    return found


@pytest.mark.parametrize("dpi", [300, 600])
def test_every_box_6240_barcode_decodes(dpi):
    """Two sheets of box labels (every layout case, reprints too) from position 4: every barcode, read back from the
    PDF at a laser printer's resolution, decodes to exactly its box number, in the expected position."""
    views, flags = [], []
    for n in range(40):
        views.append(_view(CASES[n % len(CASES)], f"LPN{10000001 + n * 2467:08d}"))
        flags.append(n % 3 == 0)
    pdf = build_box_labels_pdf(views, flags, size="6240", start=4)
    found = _decode_cells(pdf, dpi)
    assert len(found) == 40
    expect = [(0, p) for p in range(4, 31)] + [(1, p) for p in range(1, 14)]
    assert [(f[0], f[1]) for f in found] == expect
    assert [f[2] for f in found] == [v["code"] for v in views]


@pytest.mark.parametrize("dpi", [300, 600])
def test_every_location_6240_barcode_decodes(dpi):
    locs = [spot(c) for c in LOCATION_CODES] * 4
    pdf = build_labels_pdf(locs, "6240", start=11)
    found = _decode_cells(pdf, dpi)
    assert [f[2] for f in found] == [x.code for x in locs]
    assert (found[0][0], found[0][1]) == (0, 11) and (found[-1][0], found[-1][1]) == (1, 20)


@needs_node
def test_6240_barcodes_decode_with_the_app_scanner(tmp_path):
    """The same sheets through the vendored zxing-wasm (the app's camera reader)."""
    views = [_view(c, f"LPN{10000001 + i:08d}") for i, c in enumerate(CASES)]
    locs = [spot(c) for c in LOCATION_CODES]
    files, expect = [], []
    for pdf, codes in ((build_box_labels_pdf(views, size="6240"), [v["code"] for v in views]),
                       (build_labels_pdf(locs, "6240"), [x.code for x in locs])):
        for (_, _, _, img), code in zip(_decode_cells(pdf, 300), codes):
            f = tmp_path / f"{code}.png"
            img.save(f)
            files.append(str(f))
            expect.append({"text": code, "format": "Code 128"})
    r = subprocess.run(["node", "tests/js/decode_png.js", *files], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert [json.loads(x) for x in r.stdout.strip().splitlines()] == expect
