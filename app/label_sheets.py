"""
Label sheets for office printers (plain Letter paper with peel-off labels). Used by box labels and location labels.

Avery 6240: 30 labels per Letter sheet (8.5 x 11 in), 3 across x 10 down, each 2-5/8 x 1 in. Top margin 0.5 in, left
margin 0.1875 in, column pitch 2.75 in (0.125 in gap between columns), row pitch 1 in (no gap between rows).

Positions are numbered like Avery's own templates: 1 = top left, 2 = the next one to the right, 3 = top right,
4 = second row left ... 30 = bottom right. "Start at position N" leaves positions 1 .. N-1 blank on the first sheet, so a
partly used sheet can be fed again. Print at 100 % / "actual size" (never "fit to page").
"""
import io
from dataclasses import dataclass

from reportlab.lib.units import inch
from reportlab.pdfgen import canvas


@dataclass(frozen=True)
class Sheet:
    name: str
    page_w: float
    page_h: float
    label_w: float
    label_h: float
    cols: int
    rows: int
    top: float
    left: float
    col_pitch: float
    row_pitch: float

    @property
    def per_sheet(self) -> int:
        return self.cols * self.rows

    def origin(self, position: int) -> tuple:
        """Bottom-left corner (points) of a label position 1 .. per_sheet."""
        i = position - 1
        col, row = i % self.cols, i // self.cols
        x = self.left + col * self.col_pitch
        y = self.page_h - self.top - row * self.row_pitch - self.label_h
        return x, y


AVERY_6240 = Sheet(name="Avery 6240", page_w=8.5 * inch, page_h=11 * inch, label_w=2.625 * inch, label_h=1.0 * inch,
                   cols=3, rows=10, top=0.5 * inch, left=0.1875 * inch, col_pitch=2.75 * inch, row_pitch=1.0 * inch)


def parse_start(value, sheet: Sheet = AVERY_6240) -> int:
    """'Start at position N' -> N (1 .. per_sheet); empty -> 1; anything else -> ValueError (nothing is guessed)."""
    if value is None or not str(value).strip():
        return 1
    s = str(value).strip()
    if not s.isdigit() or not 1 <= int(s) <= sheet.per_sheet:
        raise ValueError(f"Start position must be a whole number from 1 to {sheet.per_sheet} "
                         f"(1 = top left, counting across, then down).")
    return int(s)


def build_sheet_pdf(items: list, draw, start: int = 1, sheet: Sheet = AVERY_6240, title: str = "Labels") -> bytes:
    """Lay items out on sheets, first one at position `start`. draw(c, item, W, H) paints one label with (0, 0) at the
    label's bottom-left corner. Nothing is painted outside the labels (the paper is white)."""
    if not 1 <= start <= sheet.per_sheet:
        raise ValueError(f"start must be 1 to {sheet.per_sheet}")
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(sheet.page_w, sheet.page_h))
    c.setTitle(f"Alexander Warehouse - {title} ({sheet.name})")
    c.setAuthor("Alexander Warehouse OS")
    pos = start
    for n, item in enumerate(items):
        if pos > sheet.per_sheet:
            c.showPage()
            pos = 1
        x, y = sheet.origin(pos)
        c.saveState()
        c.translate(x, y)
        draw(c, item, sheet.label_w, sheet.label_h)
        c.restoreState()
        pos += 1
    if not items:
        c.drawString(72, sheet.page_h - 72, "No labels.")
    c.showPage()
    c.save()
    return buf.getvalue()
