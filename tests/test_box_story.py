"""Box card story (floor scanner + office Lookup, both from /api/boxes/lookup): every box event oldest first, in
California time and plain words; an EMPTY box says who took it out, when, why, the order / PO, from which spot and how
many pcs, and that its number is never used again. Display only: nothing is written."""
import shutil
import subprocess

import pytest
from sqlalchemy import text

from app.models import Box, BoxEvent
from tests import test_floor_f4 as f4
from tests import test_floor_tasks as ft
from tests.conftest import ROOT

spots = ft.spots
HERE, OTHER, WHO = ft.HERE, ft.OTHER, ft.STAFF_NAME


def look(client, code):
    r = client.get("/api/boxes/lookup", params={"q": code})
    assert r.status_code == 200, r.text
    return r.json()


def at(db, code, event):
    """The California time of a box's event, as the card shows it."""
    return db.execute(text("SELECT to_char(e.created_at AT TIME ZONE 'America/Los_Angeles', 'YYYY-MM-DD HH24:MI') "
                           "FROM box_events e JOIN boxes b ON b.id = e.box_id WHERE b.code = :c AND e.event = :e "
                           "ORDER BY e.id DESC LIMIT 1"), {"c": code, "e": event}).scalar()


def mapped_box(staff, manager, *lines):
    code = ft.blanks(manager, 1)[0]
    ft.filled(staff, code, *lines)
    assert ft.map_apply(staff, HERE, [code]).status_code == 200
    return code


def test_empty_box_after_a_whole_take_out(staff, manager, db, spots):
    code = mapped_box(staff, manager, ("VDAW-045", "PINK", "M", 6), ("VDAW-045", "PINK", "L", 4))
    assert f4.take_apply(staff, f4.take(staff, [code], "PICKED", "PO-77")).status_code == 200
    d = look(staff, code)
    assert d["state"] == "EMPTY" and d["time_zone"] == "America/Los_Angeles"
    t = at(db, code, "EMPTIED")
    assert d["used_up"]["text"] == f"Taken out by {WHO} · {t} · Picked for order · Order/PO PO-77 · from {HERE} · 10 pcs"
    assert d["used_up"]["note"] == "This box number is used up and never used again."
    assert [e["event"] for e in d["story"]] == ["BLANK_CREATED", "FILLED", "MAPPED", "EMPTIED"]
    texts = [e["text"] for e in d["story"]]
    assert texts[1] == f"Filled · 10 pcs: VDAW-045 PINK M x 6, VDAW-045 PINK L x 4 · by {WHO} · on Unknown device"
    assert texts[2] == f"Mapped to {HERE} · 10 pcs: VDAW-045 PINK M x 6, VDAW-045 PINK L x 4 · by {WHO} · on Unknown device"
    assert texts[3] == (f"Taken out (whole box) · Picked for order · Order/PO PO-77 · from {HERE} · 10 pcs: "
                        f"VDAW-045 PINK M 6, VDAW-045 PINK L 4 · by {WHO} · on Unknown device")
    assert texts[0] == "Blank label made · by Mgrtest Person · on Unknown device"
    assert d["story"][3]["at"] == t and d["story_shown"] == 3
    assert (d["used_up"]["from"], d["used_up"]["pcs"], d["used_up"]["order"]) == (HERE, 10, "PO-77")


def test_partial_take_out_is_listed_then_the_rest(staff, manager, db, spots):
    code = mapped_box(staff, manager, ("VDAW-045", "PINK", "M", 6), ("VDAW-045", "PINK", "L", 4))
    line_no = db.execute(text("SELECT l.line_no FROM box_lines l JOIN boxes b ON b.id = l.box_id WHERE b.code = :c "
                              "AND l.size = 'M' AND l.replaced_at IS NULL"), {"c": code}).scalar()
    body = f4.take(staff, [code], "DAMAGED", "", some={code: [{"line_no": line_no, "qty": 2}]})
    r = f4.take_apply(staff, body)
    assert r.status_code == 200, r.text
    d = look(staff, code)
    assert d["state"] == "IN_STOCK" and "used_up" not in d
    part = d["story"][-1]
    assert part["event"] == "CONTENTS_CHANGED"
    assert part["text"] == (f"Some pcs taken out · Damaged · from {HERE} · 2 pcs: VDAW-045 PINK M 2 · "
                            f"left in the box: VDAW-045 PINK M x 4, VDAW-045 PINK L x 4 · by {WHO} · on Unknown device")
    assert part["at"] == at(db, code, "CONTENTS_CHANGED")
    assert f4.take_apply(staff, f4.take(staff, [code], "PICKED", "SO-5")).status_code == 200
    d = look(staff, code)
    assert d["used_up"]["text"] == (f"Taken out by {WHO} · {at(db, code, 'EMPTIED')} · Picked for order · "
                                    f"Order/PO SO-5 · from {HERE} · 8 pcs")
    assert [e["event"] for e in d["story"]][-2:] == ["CONTENTS_CHANGED", "EMPTIED"]


def test_moved_then_taken_out_shows_the_spot_it_left_from(staff, manager, db, spots):
    code = mapped_box(staff, manager, ("VDSW-100", "BLUE", "S", 12))
    p = staff.post("/api/floor/move/preview", json={"code": OTHER, "boxes": [code]})
    assert staff.post("/api/floor/move/apply", json={"code": OTHER, "boxes": [code],
                                                     "plan_hash": p.json()["plan_hash"]}).status_code == 200
    assert f4.take_apply(staff, f4.take(staff, [code], "RTV", "RTV-1")).status_code == 200
    d = look(staff, code)
    assert d["used_up"]["text"].endswith(f"Return to vendor · Order/PO RTV-1 · from {OTHER} · 12 pcs")
    moved = next(e for e in d["story"] if e["event"] == "MOVED")
    assert moved["text"].startswith(f"Moved {HERE} -> {OTHER} · 12 pcs: VDSW-100 BLUE S x 12 · by {WHO}")
    assert [e["event"] for e in d["story"]] == ["BLANK_CREATED", "FILLED", "MAPPED", "MOVED", "EMPTIED"]


def test_voided_and_printed_labels_and_no_writes(staff, manager, db, spots):
    code = ft.blanks(manager, 1)[0]
    assert manager.post("/api/boxes/void", json={"codes": [code], "reason": "torn"}).status_code == 200
    before = (db.query(Box).count(), db.query(BoxEvent).count())
    d = look(manager, code)
    assert [e["text"] for e in d["story"]][-1].startswith("Voided · torn · by Mgrtest Person")
    assert "used_up" not in d
    assert (db.query(Box).count(), db.query(BoxEvent).count()) == before


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_card_helpers_js():
    for name in ("box_story", "loc_box"):
        r = subprocess.run(["node", "--test", f"tests/js/{name}.test.js"], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr


def test_cards_load_the_new_scripts_and_show_the_story():
    from tests.test_static_pages import STATIC
    floor = (STATIC / "floor.js").read_text(encoding="utf-8")
    loc = (STATIC / "loc.js").read_text(encoding="utf-8")
    assert "storyBlock(d)" in floor and "Full history" in floor and "d.used_up" in floor
    assert "renderStory(data, false)" in loc and "Full history" in loc and "boxUsedUp" in loc
    assert 'id="boxHistoryBtn"' in (STATIC / "loc.html").read_text(encoding="utf-8")
    assert '/static/floor.js?v=6' in (STATIC / "floor.html").read_text(encoding="utf-8")
