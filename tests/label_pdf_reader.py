"""Test helper: read the barcode bars back out of a generated label PDF and decode them, without trusting the code that
drew them. Pages are parsed for filled rectangles (`x y w h re f`, with q / Q / cm translations), the rectangles of one
label are rasterized at printer resolution, and one scan line is decoded as Code 128 (start, data, checksum, stop).
The width table is the standard Code 128 table; it is checked against a few published values below."""
import base64
import re
import zlib

from PIL import Image, ImageDraw

# Standard Code 128 patterns, value -> bar/space widths (6 elements, 11 modules; STOP 7 elements, 13 modules).
_P = ("212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 "
      "113222 123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 "
      "212123 212321 232121 111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 "
      "113123 113321 133121 313121 211331 231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 "
      "314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 "
      "241211 221114 413111 241112 134111 111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 "
      "214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 114131 311141 411131 211412 211214 "
      "211232 2331112").split()
PATTERNS = {p: v for v, p in enumerate(_P)}
STOP = "2331112"
assert len(_P) == 107 and PATTERNS["211214"] == 104 and PATTERNS["211232"] == 105 and PATTERNS["113141"] == 99


def _decode_stream(raw: bytes, filters: str) -> bytes:
    data = raw
    if "ASCII85Decode" in filters:
        data = base64.a85decode(data.strip().removeprefix(b"<~").removesuffix(b"~>"))
    if "FlateDecode" in filters:
        data = zlib.decompress(data)
    return data


def page_streams(pdf: bytes) -> list:
    """Decoded content streams that draw something, in object order (= page order for reportlab)."""
    out = []
    for m in re.finditer(rb"(\d+) 0 obj\s*<<(.*?)>>\s*stream\r?\n(.*?)endstream", pdf, re.S):
        head, raw = m.group(2).decode("latin-1"), m.group(3)
        if "/Type" in head and "/XObject" in head:
            continue
        filt = re.search(r"/Filter\s*(\[[^\]]*\]|/\w+)", head)
        try:
            data = _decode_stream(raw, filt.group(1) if filt else "")
        except Exception:
            continue
        if b" re" in data:
            out.append((int(m.group(1)), data.decode("latin-1")))
    return [s for _, s in sorted(out)]


def filled_rects(stream: str) -> list:
    """Every filled rectangle (x, y, w, h) in page coordinates. Only translations are expected (asserted)."""
    stack, tx, ty, rects, args = [], 0.0, 0.0, [], []
    fill_black, in_text = True, False
    for t in stream.split():
        if re.fullmatch(r"-?(\d+\.?\d*|\.\d+)", t):
            args.append(float(t))
            continue
        if t == "BT":
            in_text = True
        elif t == "ET":
            in_text = False
        elif in_text:
            pass                                    # text operators (and their string operands) are not bars
        elif t == "q":
            stack.append((tx, ty, fill_black))
        elif t == "Q":
            tx, ty, fill_black = stack.pop()
        elif t == "cm":
            a, b, c, d, e, f = args[-6:]
            assert (a, b, c, d) == (1, 0, 0, 1), "only translations expected on label pages"
            tx, ty = tx + e, ty + f
        elif t == "rg":
            fill_black = all(x < 0.5 for x in args[-3:])
        elif t == "g":
            fill_black = args[-1] < 0.5
        elif t == "re":
            x, y, w, h = args[-4:]
            rects.append([x + tx, y + ty, w, h, None])
        elif t in ("f", "f*", "B", "b"):
            for r in rects:
                if r[4] is None:
                    r[4] = fill_black
        args = []
    return [tuple(r[:4]) for r in rects if r[4]]


def rasterize(rects, x0, y0, w, h, dpi) -> Image.Image:
    """The rectangles inside the box (x0, y0, w, h) as a black-on-white image at dpi (top row = top of the label)."""
    s = dpi / 72.0
    img = Image.new("L", (round(w * s), round(h * s)), 255)
    d = ImageDraw.Draw(img)
    for x, y, rw, rh in rects:
        left, right = round((x - x0) * s), round((x + rw - x0) * s)
        top, bottom = round((y0 + h - (y + rh)) * s), round((y0 + h - y) * s)
        if right > left and bottom > top:
            d.rectangle([left, top, right - 1, bottom - 1], fill=0)
    return img


def _runs(row) -> list:
    """[(is_black, length)] along one pixel row."""
    out = []
    for px in row:
        black = px < 128
        if out and out[-1][0] == black:
            out[-1][1] += 1
        else:
            out.append([black, 1])
    return out


def decode_code128_row(row) -> str:
    """Decode one scan line (pixel values). Raises ValueError on anything that is not one valid Code 128 symbol."""
    runs = _runs(row)
    if runs and not runs[0][0]:
        runs = runs[1:]
    if runs and not runs[-1][0]:
        runs = runs[:-1]
    widths = [n for _, n in runs]
    if (len(widths) - 7) % 6 or len(widths) < 19:
        raise ValueError(f"{len(widths)} bars+spaces is not a Code 128 symbol")
    values = []
    for i in range(0, len(widths) - 7, 6):
        group = widths[i:i + 6]
        unit = sum(group) / 11.0
        key = "".join(str(max(1, min(4, round(g / unit)))) for g in group)
        if key not in PATTERNS:
            raise ValueError(f"unknown pattern {key}")
        values.append(PATTERNS[key])
    stop = widths[-7:]
    unit = sum(stop) / 13.0
    if "".join(str(round(g / unit)) for g in stop) != STOP:
        raise ValueError("no stop pattern")
    start, data, check = values[0], values[1:-1], values[-1]
    if start not in (103, 104, 105):
        raise ValueError("no start pattern")
    if (start + sum((i + 1) * v for i, v in enumerate(data))) % 103 != check:
        raise ValueError("checksum does not match")
    text, mode = [], {103: "A", 104: "B", 105: "C"}[start]
    for v in data:
        if mode == "C" and v < 100:          # in set C, 0-99 are digit pairs (99 = "99", not a code switch)
            text.append(f"{v:02d}")
        elif v == 99:
            mode = "C"
        elif v == 100:
            mode = "B"
        elif v == 101:
            mode = "A"
        elif mode == "B":
            text.append(chr(v + 32))
        else:
            text.append(chr(v + 32) if v < 64 else chr(v - 64))
    return "".join(text)


def quiet_zone_modules(row, module_px: float) -> tuple:
    """White modules left and right of the symbol on this scan line."""
    black = [i for i, px in enumerate(row) if px < 128]
    return black[0] / module_px, (len(row) - 1 - black[-1]) / module_px
