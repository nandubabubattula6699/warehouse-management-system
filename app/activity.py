"""Office report "Activity" (/activity): who did what, when, at which spot, to which box / style, on which device.

READ-ONLY. Every query here is a SELECT; this report records nothing and changes nothing.

Sources (all existing tables, no migration):
  location_changes   spots added / switched off / switched on
  box_events         every box action; box_lines tell what was in the box at that moment
  stock_movements    every quantity change, Part 1 (Allbirds) rows included, as read-only data like everything else
  review_flags       opened (created) and reviewed
  user_sessions      the DEVICE. Nothing records the device per action, so it is looked up: the sign-in of that person
                     that was open at that moment. One device -> its name (a floor phone's name, else "iPhone · Safari");
                     two or more -> "More than one device"; none (or a name shared by two users) -> empty.

Times: stock_movements.created_at is UTC without a zone (datetime.utcnow); the other tables are timestamptz. A day is a
California calendar day (America/Los_Angeles). PostgreSQL does the time-zone maths, so summer / winter time is right.
Paging, filters and totals all run in the database over a date range (stock_movements.created_at is indexed).
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.floor_stock import TAKE_OUT_REASONS

TZ = "America/Los_Angeles"
PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
MAX_DAYS = 366
XLSX_MAX_ROWS = 100_000
TOP_GROUPS = 100                      # per spot / per style lists on the page (the download has them all)
AMBIGUOUS = "More than one device"
SESSION_SLACK = "1 minute"            # last_seen_at is written at most every 20 s (app/sessions.py TOUCH_EVERY)
COUNT_GAP = timedelta(minutes=2)      # count records of one spot by one person this close together = one recount
SECTIONS = ("spots", "boxes", "movements", "people")
PRESETS = ("today", "yesterday", "7d", "range")
SPOT_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{0,29}$")

SPOT_ACTIONS = {"CREATE": "Added", "DEACTIVATE": "Switched off", "REACTIVATE": "Switched on"}
EVENT_TEXT = {
    "BLANK_CREATED": "Blank label made", "LABEL_PRINTED": "Label printed", "REPRINTED": "Label reprinted",
    "LABELLED": "Labelled on the shelf", "FILLED": "Filled", "MAPPED": "Mapped", "MOVED": "Moved",
    "EMPTIED": "Taken out (whole box)", "CONTENTS_CHANGED": "Some pcs taken out", "COUNTED": "Counted",
    "MISSING": "Missing", "FOUND": "Found", "VOIDED": "Voided",
}
TAKE_OUT_LABELS = tuple(TAKE_OUT_REASONS.values())
_TAKE_OUT_NOTE = re.compile(r"\((\d+) pcs\): (" + "|".join(re.escape(x) for x in TAKE_OUT_LABELS) +
                            r")(?:, order (.*?))?\. (.*)$", re.S)

WHO = "coalesce(nullif(btrim(u.full_name), ''), u.username)"
# a user name as written to stock_movements.staff_name (app/main.py _actor_name) -> that user, when only one has it
UNAME = ("(SELECT left(w.name, 100) AS name, min(w.id) AS user_id FROM (SELECT id, coalesce(nullif(btrim(full_name), "
         "''), username) AS name FROM warehouse_users) w GROUP BY left(w.name, 100) HAVING count(*) = 1)")
MOVE_SPOT = "coalesce(l.code, i.location_code, i.location)"
FLAG_STYLE = "(z->>'style')"
# pieces in the box just after the event (lines replaced in the same transaction share its timestamp)
LINES_AFTER = ("FROM box_lines x WHERE x.box_id = e.box_id AND x.created_at <= e.created_at "
               "AND (x.replaced_at IS NULL OR x.replaced_at > e.created_at)")
BOX_PCS = (r"CASE WHEN e.event IN ('EMPTIED', 'CONTENTS_CHANGED') AND e.note ~ '\(\d+ pcs\)' "
           r"THEN substring(e.note from '\((\d+) pcs\)')::int "
           f"ELSE (SELECT coalesce(sum(x.qty), 0) {LINES_AFTER})::int END")


def device_sql(uid: str, ts: str) -> str:
    """The device of the sign-in of user `uid` that was open at `ts` (see the module notes)."""
    return (f"(SELECT CASE WHEN count(DISTINCT d.lbl) = 1 THEN min(d.lbl) WHEN count(DISTINCT d.lbl) > 1 "
            f"THEN '{AMBIGUOUS}' END FROM (SELECT coalesce(fd.name, s.device) AS lbl FROM user_sessions s "
            f"LEFT JOIN floor_devices fd ON fd.id = s.floor_device_id WHERE s.user_id = {uid} "
            f"AND s.created_at <= {ts} AND {ts} <= s.last_seen_at + interval '{SESSION_SLACK}') d)")


# ================================================================================================= filters
@dataclass
class Filters:
    date_from: date
    date_to: date
    preset: str
    start: datetime                    # California midnight starting date_from (aware)
    end: datetime                      # California midnight after date_to (aware, exclusive)
    user_id: Optional[int] = None
    user_name: Optional[str] = None
    spot: Optional[str] = None
    style: Optional[str] = None
    device: Optional[str] = None

    def params(self) -> dict:
        utc = timezone.utc
        p = {"s": self.start, "e": self.end, "tz": TZ,
             "sn": self.start.astimezone(utc).replace(tzinfo=None), "en": self.end.astimezone(utc).replace(tzinfo=None)}
        if self.user_id is not None:
            p.update(uid=self.user_id, uname=(self.user_name or "")[:100])
        if self.spot:
            p.update(spot=self.spot, spot_like=self.spot + "-%")
        if self.style:
            p["style_like"] = re.sub(r"([\\%_])", r"\\\1", self.style) + "%"
        if self.device:
            p["device"] = self.device
        return p

    def describe(self) -> dict:
        return {"from": self.date_from.isoformat(), "to": self.date_to.isoformat(), "preset": self.preset,
                "time_zone": TZ, "user": self.user_name, "spot": self.spot, "style": self.style, "device": self.device}


def resolve_dates(preset: str, today: date, date_from: Optional[str] = None, date_to: Optional[str] = None):
    """(from, to) California calendar days, both included."""
    preset = (preset or "today").strip().lower()
    if preset not in PRESETS:
        raise HTTPException(status_code=400, detail="Period must be Today, Yesterday, Last 7 days or a date range.")
    if preset == "today":
        return preset, today, today
    if preset == "yesterday":
        return preset, today - timedelta(days=1), today - timedelta(days=1)
    if preset == "7d":
        return preset, today - timedelta(days=6), today
    try:
        d1, d2 = date.fromisoformat(str(date_from or "")), date.fromisoformat(str(date_to or ""))
    except ValueError:
        raise HTTPException(status_code=400, detail="Pick both dates of the range (YYYY-MM-DD).")
    if d1 > d2:
        raise HTTPException(status_code=400, detail="The first date is after the last date.")
    if (d2 - d1).days + 1 > MAX_DAYS:
        raise HTTPException(status_code=400, detail=f"Pick at most {MAX_DAYS} days.")
    return preset, d1, d2


def california_today(db: Session) -> date:
    return db.execute(text("SELECT (now() AT TIME ZONE :tz)::date"), {"tz": TZ}).scalar()


def parse_filters(db: Session, preset=None, date_from=None, date_to=None, user=None, spot=None, style=None,
                  device=None) -> Filters:
    preset, d1, d2 = resolve_dates(preset, california_today(db), date_from, date_to)
    start, end = db.execute(text("SELECT CAST(:d1 AS timestamp) AT TIME ZONE :tz, "
                                 "(CAST(:d2 AS timestamp) + interval '1 day') AT TIME ZONE :tz"),
                            {"d1": d1.isoformat(), "d2": d2.isoformat(), "tz": TZ}).one()
    f = Filters(d1, d2, preset, start, end)
    if user not in (None, ""):
        try:
            f.user_id = int(user)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Unknown user.")
        row = db.execute(text("SELECT coalesce(nullif(btrim(full_name), ''), username) FROM warehouse_users "
                              "WHERE id = :id"), {"id": f.user_id}).first()
        if not row:
            raise HTTPException(status_code=400, detail="Unknown user.")
        f.user_name = row[0]
    spot = "".join(str(spot or "").split()).upper()
    if spot:
        if not SPOT_RE.match(spot):
            raise HTTPException(status_code=400, detail="Spot or row: letters, digits and dashes only (e.g. R93 or "
                                                        "R93-S1-L1).")
        f.spot = spot
    style = " ".join(str(style or "").split()).upper()
    if len(style) > 100:
        raise HTTPException(status_code=400, detail="Style is too long.")
    f.style = style or None
    device = " ".join(str(device or "").split())
    if len(device) > 120:
        raise HTTPException(status_code=400, detail="Device is too long.")
    f.device = device or None
    return f


def _spot(expr: str) -> str:
    return f"({expr} = :spot OR {expr} LIKE :spot_like)"


def _style(expr: str) -> str:
    return f"upper({expr}) LIKE :style_like ESCAPE '\\'"


# ================================================================================================= one query per source
def spots_base(f: Filters) -> str:
    where = ["c.changed_at >= :s", "c.changed_at < :e"]
    if f.user_id is not None:
        where.append("c.changed_by = :uid")
    if f.spot:
        where.append(_spot("l.code"))
    if f.style:
        where.append("FALSE")                       # a spot change has no style
    return (f"SELECT c.id, c.changed_at AS ts, c.changed_by AS uid, {WHO} AS who, c.action, c.source, l.code AS spot "
            "FROM location_changes c JOIN locations l ON l.id = c.location_id "
            "JOIN warehouse_users u ON u.id = c.changed_by WHERE " + " AND ".join(where))


def boxes_base(f: Filters) -> str:
    where = ["e.created_at >= :s", "e.created_at < :e"]
    if f.user_id is not None:
        where.append("e.created_by = :uid")
    if f.spot:
        where.append(f"({_spot('lf.code')} OR {_spot('lt.code')})")
    if f.style:
        where.append(f"EXISTS (SELECT 1 FROM box_lines y WHERE y.box_id = e.box_id AND {_style('y.style')})")
    return (f"SELECT e.id, e.created_at AS ts, e.created_by AS uid, {WHO} AS who, e.event, e.note, b.code AS box, "
            f"b.source AS box_source, lf.code AS from_spot, lt.code AS to_spot, {BOX_PCS} AS pcs "
            "FROM box_events e JOIN boxes b ON b.id = e.box_id JOIN warehouse_users u ON u.id = e.created_by "
            "LEFT JOIN locations lf ON lf.id = e.from_location_id LEFT JOIN locations lt ON lt.id = e.to_location_id "
            "WHERE " + " AND ".join(where))


def movements_base(f: Filters) -> str:
    where = ["m.created_at >= :sn", "m.created_at < :en"]
    if f.user_id is not None:
        where.append("m.staff_name = :uname")
    if f.spot:
        where.append(_spot(MOVE_SPOT))
    if f.style:
        where.append(_style("m.style"))
    return ("SELECT m.id, (m.created_at AT TIME ZONE 'UTC') AS ts, un.user_id AS uid, m.staff_name AS who, "
            f"m.movement_type AS type, {MOVE_SPOT} AS spot, i.warehouse_part AS part, m.style, i.color, i.size, "
            "m.change_amount AS qty, m.quantity_after AS qty_after, coalesce(m.reason, '') AS reason "
            "FROM stock_movements m JOIN inventory_items i ON i.id = m.item_id "
            f"LEFT JOIN locations l ON l.id = i.location_id LEFT JOIN {UNAME} un ON un.name = m.staff_name "
            "WHERE " + " AND ".join(where))


def flags_base(f: Filters) -> str:
    def part(ts, by, what):
        where = [f"f.{ts} >= :s", f"f.{ts} < :e"]
        if f.user_id is not None:
            where.append(f"f.{by} = :uid")
        if f.spot:
            where.append(_spot("l.code"))
        if f.style:
            where.append(f"EXISTS (SELECT 1 FROM jsonb_array_elements(f.lines) z WHERE {_style(FLAG_STYLE)})")
        return (f"SELECT f.id, f.{ts} AS ts, f.{by} AS uid, {WHO} AS who, '{what}' AS what, f.kind, l.code AS spot "
                f"FROM review_flags f JOIN locations l ON l.id = f.location_id JOIN warehouse_users u ON u.id = f.{by} "
                "WHERE " + " AND ".join(where))
    return f"{part('created_at', 'created_by', 'OPENED')} UNION ALL {part('reviewed_at', 'reviewed_by', 'REVIEWED')}"


def filtered(base: str, f: Filters) -> str:
    if not f.device:
        return base
    return f"SELECT b.* FROM ({base}) b WHERE {device_sql('b.uid', 'b.ts')} = :device"


def _page_sql(src: str, extra: str = "") -> str:
    return (f"SELECT q.*{extra}, {device_sql('q.uid', 'q.ts')} AS device, "
            "to_char(q.ts AT TIME ZONE :tz, 'YYYY-MM-DD HH24:MI:SS') AS at "
            f"FROM ({src}) q ORDER BY q.ts DESC, q.id DESC LIMIT :limit OFFSET :offset")


def _rows(db, sql, params):
    return [dict(r._mapping) for r in db.execute(text(sql), params)]


# ================================================================================================= sections
def _page_args(page, size):
    page = max(1, int(page or 1))
    size = min(MAX_PAGE_SIZE, max(1, int(size or PAGE_SIZE)))
    return page, size, {"limit": size, "offset": (page - 1) * size}


def _parse_take_out(note: str):
    m = _TAKE_OUT_NOTE.search(note or "")
    return (m.group(2), (m.group(3) or "").strip() or None) if m else (None, None)


def spot_rows(db, f, page=1, size=PAGE_SIZE):
    page, size, lim = _page_args(page, size)
    p = {**f.params(), **lim}
    src = filtered(spots_base(f), f)
    total = db.execute(text(f"SELECT count(*) FROM ({src}) t"), p).scalar()
    rows = [{"at": r["at"], "action": SPOT_ACTIONS.get(r["action"], r["action"]), "spot": r["spot"], "who": r["who"],
             "device": r["device"], "reason": r["source"]} for r in _rows(db, _page_sql(src), p)]
    by = dict(db.execute(text(f"SELECT action, count(*) FROM ({src}) t GROUP BY action"), p).all())
    totals = {SPOT_ACTIONS[k]: by.get(k, 0) for k in SPOT_ACTIONS}
    return {"page": page, "size": size, "total": total, "rows": rows, "totals": totals}


def box_rows(db, f, page=1, size=PAGE_SIZE):
    page, size, lim = _page_args(page, size)
    p = {**f.params(), **lim}
    src = filtered(boxes_base(f), f)
    total = db.execute(text(f"SELECT count(*) FROM ({src}) t"), p).scalar()
    contents = (", (SELECT string_agg(x.style || ' ' || x.color || ' ' || x.size || ' x ' || x.qty, ', ' "
                "ORDER BY x.line_no) FROM box_lines x WHERE x.box_id = (SELECT e2.box_id FROM box_events e2 "
                "WHERE e2.id = q.id) AND x.created_at <= q.ts AND (x.replaced_at IS NULL OR x.replaced_at > q.ts)) "
                "AS contents")
    rows = []
    for r in _rows(db, _page_sql(src, contents), p):
        reason, order = (None, None)
        if r["event"] in ("EMPTIED", "CONTENTS_CHANGED"):
            reason, order = _parse_take_out(r["note"])
        elif r["event"] in ("VOIDED", "REPRINTED"):
            reason = r["note"]
        rows.append({"at": r["at"], "event": EVENT_TEXT.get(r["event"], r["event"]), "code": r["event"],
                     "box": r["box"], "who": r["who"], "device": r["device"], "from": r["from_spot"],
                     "to": r["to_spot"], "pcs": r["pcs"], "contents": r["contents"], "reason": reason,
                     "order": order, "note": r["note"]})
    agg = db.execute(text(f"SELECT event, count(*), count(DISTINCT box), coalesce(sum(pcs), 0) FROM ({src}) t "
                          "GROUP BY event"), p).all()
    totals = {EVENT_TEXT.get(e, e): {"events": n, "boxes": b, "pcs": int(s)} for e, n, b, s in sorted(agg)}
    return {"page": page, "size": size, "total": total, "rows": rows, "totals": totals}


def _movement_totals(db, src, p, limit=TOP_GROUPS):
    def groups(col, order, lim):
        sql = (f"SELECT {col} AS k, count(*) AS n, coalesce(sum(qty) FILTER (WHERE qty > 0), 0) AS pcs_in, "
               "coalesce(-sum(qty) FILTER (WHERE qty < 0), 0) AS pcs_out, coalesce(sum(qty), 0) AS net "
               f"FROM ({src}) t GROUP BY {col} ORDER BY {order}" + (f" LIMIT {int(lim)}" if lim else ""))
        return [{"key": r.k, "movements": r.n, "pcs_in": int(r.pcs_in), "pcs_out": int(r.pcs_out), "net": int(r.net)}
                for r in db.execute(text(sql), p)]
    grand = db.execute(text("SELECT count(*), coalesce(sum(qty) FILTER (WHERE qty > 0), 0), "
                            "coalesce(-sum(qty) FILTER (WHERE qty < 0), 0), coalesce(sum(qty), 0) "
                            f"FROM ({src}) t"), p).one()
    return {"all": {"movements": grand[0], "pcs_in": int(grand[1]), "pcs_out": int(grand[2]), "net": int(grand[3])},
            "by_type": groups("type", "type", None),
            "by_spot": groups("spot", "count(*) DESC, spot", limit),
            "by_style": groups("style", "count(*) DESC, style", limit),
            "spots": db.execute(text(f"SELECT count(DISTINCT spot) FROM ({src}) t"), p).scalar(),
            "styles": db.execute(text(f"SELECT count(DISTINCT style) FROM ({src}) t"), p).scalar()}


def movement_rows(db, f, page=1, size=PAGE_SIZE, group_limit=TOP_GROUPS):
    page, size, lim = _page_args(page, size)
    p = {**f.params(), **lim}
    src = filtered(movements_base(f), f)
    rows = [{"at": r["at"], "type": r["type"], "spot": r["spot"], "part": r["part"], "style": r["style"],
             "color": r["color"], "size": r["size"], "qty": r["qty"], "qty_after": r["qty_after"], "who": r["who"],
             "device": r["device"], "reason": r["reason"]} for r in _rows(db, _page_sql(src), p)]
    totals = _movement_totals(db, src, p, group_limit)
    return {"page": page, "size": size, "total": totals["all"]["movements"], "rows": rows, "totals": totals}


def _people_src(f: Filters) -> str:
    mv, bx, sp, fl = (filtered(b(f), f) for b in (movements_base, boxes_base, spots_base, flags_base))
    return ("SELECT who, uid, ts, 'movement' AS src, "
            "CASE WHEN qty > 0 AND type <> 'MOVE_IN' THEN qty ELSE 0 END AS pin, "
            "CASE WHEN qty < 0 AND type <> 'MOVE_OUT' THEN -qty ELSE 0 END AS pout, "
            f"CASE WHEN type = 'MOVE_OUT' THEN -qty ELSE 0 END AS pmoved FROM ({mv}) a "
            f"UNION ALL SELECT who, uid, ts, 'box', 0, 0, 0 FROM ({bx}) b "
            f"UNION ALL SELECT who, uid, ts, 'spot', 0, 0, 0 FROM ({sp}) c "
            f"UNION ALL SELECT who, uid, ts, 'flag', 0, 0, 0 FROM ({fl}) d")


def people_rows(db, f, page=1, size=PAGE_SIZE):
    page, size, lim = _page_args(page, size)
    p = {**f.params(), **lim}
    src = f"SELECT x.*, {device_sql('x.uid', 'x.ts')} AS dev FROM ({_people_src(f)}) x"
    agg = ("SELECT who, count(*) AS actions, count(*) FILTER (WHERE src = 'movement') AS movements, "
           "count(*) FILTER (WHERE src = 'box') AS box_events, count(*) FILTER (WHERE src = 'spot') AS spot_changes, "
           "count(*) FILTER (WHERE src = 'flag') AS flags, coalesce(sum(pin), 0) AS pcs_in, "
           "coalesce(sum(pout), 0) AS pcs_out, coalesce(sum(pmoved), 0) AS pcs_moved, "
           "array_remove(array_agg(DISTINCT dev), NULL) AS devices, "
           "to_char(min(ts) AT TIME ZONE :tz, 'YYYY-MM-DD HH24:MI:SS') AS first, "
           "to_char(max(ts) AT TIME ZONE :tz, 'YYYY-MM-DD HH24:MI:SS') AS last, max(ts) AS last_ts "
           f"FROM ({src}) y GROUP BY who")
    total = db.execute(text(f"SELECT count(*) FROM ({agg}) t"), p).scalar()
    rows = [{"who": r.who, "actions": r.actions, "movements": r.movements, "box_events": r.box_events,
             "spot_changes": r.spot_changes, "flags": r.flags, "pcs_in": int(r.pcs_in), "pcs_out": int(r.pcs_out),
             "pcs_moved": int(r.pcs_moved), "devices": sorted(r.devices or []), "first": r.first, "last": r.last}
            for r in db.execute(text(f"{agg} ORDER BY last_ts DESC, who LIMIT :limit OFFSET :offset"), p)]
    t = db.execute(text("SELECT count(*), count(*) FILTER (WHERE src = 'movement'), count(*) FILTER (WHERE src = "
                        "'box'), count(*) FILTER (WHERE src = 'spot'), count(*) FILTER (WHERE src = 'flag'), "
                        "coalesce(sum(pin), 0), coalesce(sum(pout), 0), coalesce(sum(pmoved), 0) "
                        f"FROM ({_people_src(f)}) z"), p).one()
    totals = {"people": total, "actions": t[0], "movements": t[1], "box_events": t[2], "spot_changes": t[3],
              "flags": t[4], "pcs_in": int(t[5]), "pcs_out": int(t[6]), "pcs_moved": int(t[7])}
    return {"page": page, "size": size, "total": total, "rows": rows, "totals": totals}


SECTION_FUNCS = {"spots": spot_rows, "boxes": box_rows, "movements": movement_rows, "people": people_rows}


# ================================================================================================= summary tiles
def _recounts(db, f, p):
    """Spot counts: COUNTED / MISSING box events and Count / Recount movements of one spot by one person, a few
    seconds apart (one apply), make one recount."""
    bx, mv = filtered(boxes_base(f), f), filtered(movements_base(f), f)
    recs = db.execute(text(
        f"SELECT to_spot AS spot, who, ts FROM ({bx}) a WHERE event IN ('COUNTED', 'MISSING') AND to_spot IS NOT NULL "
        f"UNION ALL SELECT rtrim(split_part(reason, ' ', 2), ':,'), who, ts FROM ({mv}) b "
        "WHERE reason ~ '^(Count|Recount) ' ORDER BY 1, 2, 3"), p).all()
    n, last = 0, {}
    for spot, who, ts in recs:
        key = (spot, who)
        if key not in last or ts - last[key] > COUNT_GAP:
            n += 1
        last[key] = ts
    diff = db.execute(text(f"SELECT coalesce(sum(abs(qty)), 0) FROM ({mv}) b WHERE type = 'SET_EXACT' "
                           "AND reason ~ '^(Count|Recount) '"), p).scalar()
    return n, int(diff)


def summary(db: Session, f: Filters) -> dict:
    p = f.params()
    sp = filtered(spots_base(f), f)
    spots = dict(db.execute(text(f"SELECT action, count(*) FROM ({sp}) t GROUP BY action"), p).all())
    bx = filtered(boxes_base(f), f)
    ev = {e: (n, b, int(s)) for e, n, b, s in db.execute(text(
        f"SELECT event, count(*), count(DISTINCT box), coalesce(sum(pcs), 0) FROM ({bx}) t GROUP BY event"), p)}
    printed = db.execute(text(f"SELECT count(*) FILTER (WHERE event = 'LABEL_PRINTED'), "
                              f"count(*) FILTER (WHERE event = 'REPRINTED') FROM ({bx}) t "
                              "WHERE box_source = 'PREPRINT'"), p).one()
    mv = filtered(movements_base(f), f)
    labels = " ".join(f"WHEN reason LIKE '%: {x}%' THEN '{x}'" for x in TAKE_OUT_LABELS)
    out = dict(db.execute(text(
        "SELECT CASE WHEN type = 'STOCK_OUT' AND reason LIKE 'Take out %' "
        f"THEN CASE {labels} ELSE 'Take out (other)' END "
        "WHEN type <> 'MOVE_OUT' AND reason !~ '^(Count|Recount) ' THEN 'Other stock out' END AS bucket, "
        f"-sum(qty) FROM ({mv}) t WHERE qty < 0 GROUP BY bucket"), p).all())
    out.pop(None, None)                               # moves and counts are shown in their own tiles
    by_reason = {x: int(out.pop(x, 0)) for x in TAKE_OUT_LABELS}
    other_take_out = int(out.pop("Take out (other)", 0))
    if other_take_out:
        by_reason["Take out (other)"] = other_take_out
    recounts, difference = _recounts(db, f, p)
    fl = filtered(flags_base(f), f)
    flags = dict(db.execute(text(f"SELECT what, count(*) FROM ({fl}) t GROUP BY what"), p).all())

    def box(event):
        n, b, s = ev.get(event, (0, 0, 0))
        return {"events": n, "boxes": b, "pcs": s}
    return {
        "spots": {"added": spots.get("CREATE", 0), "switched_off": spots.get("DEACTIVATE", 0),
                  "switched_on": spots.get("REACTIVATE", 0)},
        "blank_labels": {"printed": printed[0], "reprinted": printed[1]},
        "filled": box("FILLED"), "mapped": box("MAPPED"), "moved": box("MOVED"),
        "taken_out": {"by_reason": by_reason, "pcs": sum(by_reason.values()),
                      "boxes_emptied": box("EMPTIED")["boxes"], "other_stock_out": int(out.pop("Other stock out", 0))},
        "recounts": {"count": recounts, "difference_pcs": difference, "boxes_missing": box("MISSING")["events"],
                     "boxes_found": box("FOUND")["events"]},
        "review_flags": {"opened": flags.get("OPENED", 0), "reviewed": flags.get("REVIEWED", 0)},
    }


def options(db: Session, f: Filters) -> dict:
    users = [{"id": r[0], "name": r[1]} for r in db.execute(text(
        "SELECT id, coalesce(nullif(btrim(full_name), ''), username) AS n FROM warehouse_users ORDER BY lower("
        "coalesce(nullif(btrim(full_name), ''), username)), id"))]
    devices = [r[0] for r in db.execute(text(
        "SELECT DISTINCT coalesce(fd.name, s.device) AS lbl FROM user_sessions s LEFT JOIN floor_devices fd "
        f"ON fd.id = s.floor_device_id WHERE s.created_at < :e AND s.last_seen_at + interval '{SESSION_SLACK}' >= :s "
        "ORDER BY 1"), f.params())]
    return {"users": users, "devices": devices + [AMBIGUOUS]}


# ================================================================================================= download
def xlsx(db: Session, f: Filters) -> bytes:
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.styles import Font

    bold = Font(bold=True)
    wb = Workbook(write_only=True)

    def sheet(title, header):
        ws = wb.create_sheet(title)
        ws.append([_cell(ws, h, bold) for h in header])
        return ws

    def blank_then(ws, *rows):
        ws.append([])
        for r in rows:
            ws.append(r)

    s = summary(db, f)
    d = f.describe()
    ws = sheet("Summary", ["Activity report", ""])
    for k, v in (("From (California day)", d["from"]), ("To (California day)", d["to"]), ("Time zone", TZ),
                 ("User", d["user"] or "All"), ("Spot or row", d["spot"] or "All"), ("Style", d["style"] or "All"),
                 ("Device", d["device"] or "All")):
        ws.append([k, v])
    ws.append([])
    for k, v in _summary_lines(s):
        ws.append([k, v])

    cap = XLSX_MAX_ROWS
    sp = _all(db, spots_base, f, cap)
    ws = sheet("Spots", ["When (PT)", "Action", "Spot", "Who", "Device", "Reason / source"])
    for r in sp["rows"]:
        ws.append([r["at"], SPOT_ACTIONS.get(r["action"], r["action"]), r["spot"], r["who"], r["device"], r["source"]])
    _cut_note(ws, sp)
    totals = spot_rows(db, f, 1, 1)["totals"]
    blank_then(ws, *[["Total " + k.lower(), v] for k, v in totals.items()])

    bx = _all(db, boxes_base, f, cap, contents=True)
    ws = sheet("Boxes", ["When (PT)", "Event", "Box", "Who", "Device", "From", "To", "Pcs", "Contents", "Reason",
                         "Order #", "Note"])
    for r in bx["rows"]:
        reason, order = (None, None)
        if r["event"] in ("EMPTIED", "CONTENTS_CHANGED"):
            reason, order = _parse_take_out(r["note"])
        elif r["event"] in ("VOIDED", "REPRINTED"):
            reason = r["note"]
        ws.append([r["at"], EVENT_TEXT.get(r["event"], r["event"]), r["box"], r["who"], r["device"], r["from_spot"],
                   r["to_spot"], r["pcs"], r["contents"], reason, order, r["note"]])
    _cut_note(ws, bx)
    blank_then(ws, ["Totals", "Events", "Boxes", "Pcs"],
               *[[k, v["events"], v["boxes"], v["pcs"]] for k, v in box_rows(db, f, 1, 1)["totals"].items()])

    mv = _all(db, movements_base, f, cap)
    ws = sheet("Movements", ["When (PT)", "Type", "Spot", "Part", "Style", "Color", "Size", "Qty", "Qty after",
                             "Who", "Device", "Reason"])
    for r in mv["rows"]:
        ws.append([r["at"], r["type"], r["spot"], r["part"], r["style"], r["color"], r["size"], r["qty"],
                   r["qty_after"], r["who"], r["device"], r["reason"]])
    _cut_note(ws, mv)
    t = movement_rows(db, f, 1, 1, group_limit=None)["totals"]
    head = ["Movements", "Pcs in", "Pcs out", "Net"]
    blank_then(ws, ["All movements", *head],
               ["", t["all"]["movements"], t["all"]["pcs_in"], t["all"]["pcs_out"], t["all"]["net"]])
    for title, key in (("Per type", "by_type"), ("Per spot", "by_spot"), ("Per style", "by_style")):
        blank_then(ws, [title, *head], *[[g["key"], g["movements"], g["pcs_in"], g["pcs_out"], g["net"]]
                                         for g in t[key]])

    pe = people_rows(db, f, 1, cap)
    ws = sheet("People", ["Who", "Actions", "Movements", "Box events", "Spot changes", "Review flags", "Pcs in",
                          "Pcs out", "Pcs moved", "Devices", "First (PT)", "Last (PT)"])
    for r in pe["rows"]:
        ws.append([r["who"], r["actions"], r["movements"], r["box_events"], r["spot_changes"], r["flags"], r["pcs_in"],
                   r["pcs_out"], r["pcs_moved"], ", ".join(r["devices"]), r["first"], r["last"]])
    pt = pe["totals"]
    blank_then(ws, ["Total", pt["actions"], pt["movements"], pt["box_events"], pt["spot_changes"], pt["flags"],
                    pt["pcs_in"], pt["pcs_out"], pt["pcs_moved"]])

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _cell(ws, value, font):
    from openpyxl.cell import WriteOnlyCell
    c = WriteOnlyCell(ws, value=value)
    c.font = font
    return c


def _all(db, base_fn, f, cap, contents=False):
    p = {**f.params(), "limit": cap + 1, "offset": 0}
    extra = ""
    if contents:
        extra = (", (SELECT string_agg(x.style || ' ' || x.color || ' ' || x.size || ' x ' || x.qty, ', ' "
                 "ORDER BY x.line_no) FROM box_lines x WHERE x.box_id = (SELECT e2.box_id FROM box_events e2 "
                 "WHERE e2.id = q.id) AND x.created_at <= q.ts AND (x.replaced_at IS NULL OR x.replaced_at > q.ts)) "
                 "AS contents")
    rows = _rows(db, _page_sql(filtered(base_fn(f), f), extra), p)
    return {"rows": rows[:cap], "cut": len(rows) > cap}


def _cut_note(ws, data):
    if data["cut"]:
        ws.append([f"Only the newest {XLSX_MAX_ROWS:,} rows are in this file. Pick a shorter period or a filter."])


def _summary_lines(s: dict):
    yield "Spots added", s["spots"]["added"]
    yield "Spots switched off", s["spots"]["switched_off"]
    yield "Spots switched on", s["spots"]["switched_on"]
    yield "Blank labels printed", s["blank_labels"]["printed"]
    yield "Blank labels reprinted", s["blank_labels"]["reprinted"]
    yield "Boxes filled", s["filled"]["boxes"]
    yield "Pcs filled", s["filled"]["pcs"]
    yield "Boxes mapped", s["mapped"]["boxes"]
    yield "Pcs mapped", s["mapped"]["pcs"]
    for k, v in s["taken_out"]["by_reason"].items():
        yield f"Pcs taken out: {k}", v
    yield "Pcs taken out (total)", s["taken_out"]["pcs"]
    yield "Boxes emptied by take out", s["taken_out"]["boxes_emptied"]
    yield "Other stock out (office, sheets, picks)", s["taken_out"]["other_stock_out"]
    yield "Boxes moved", s["moved"]["boxes"]
    yield "Pcs moved in boxes", s["moved"]["pcs"]
    yield "Recounts (spot counts)", s["recounts"]["count"]
    yield "Recount differences (pcs, either way)", s["recounts"]["difference_pcs"]
    yield "Boxes marked missing", s["recounts"]["boxes_missing"]
    yield "Boxes found", s["recounts"]["boxes_found"]
    yield "Review flags opened", s["review_flags"]["opened"]
    yield "Review flags reviewed", s["review_flags"]["reviewed"]


# ================================================================================================= one box's story
STORY_SHOWN = 3                       # the card shows the newest few; "Full history" shows them all
USED_UP = "This box number is used up and never used again."


def _when(at: Optional[str]) -> str:
    return at or ""


def _story_text(r: dict) -> str:
    ev, pcs, frm, to = r["event"], r["pcs"], r["from_spot"], r["to_spot"]
    what = f"{pcs} pcs" + (f": {r['contents']}" if r["contents"] else "")
    if ev in ("EMPTIED", "CONTENTS_CHANGED"):
        reason, order, taken = r["reason"], r["order"], r["taken"]
        parts = ["Taken out (whole box)" if ev == "EMPTIED" else "Some pcs taken out", reason or "",
                 f"Order/PO {order}" if order else "", f"from {frm}" if frm else "",
                 f"{pcs} pcs" + (f": {taken}" if taken else "")]
        if ev == "CONTENTS_CHANGED" and r["contents"]:
            parts.append(f"left in the box: {r['contents']}")
    else:
        parts = {
            "BLANK_CREATED": ["Blank label made"],
            "LABEL_PRINTED": ["Printed"],
            "REPRINTED": ["Reprinted", r["note"] or ""],
            "LABELLED": [f"Labelled at {to}" if to else "Labelled", what],
            "FILLED": ["Filled", what],
            "MAPPED": [f"Mapped to {to}" if to else "Mapped", what],
            "MOVED": [f"Moved {frm or '?'} -> {to or '?'}", what],
            "COUNTED": [f"Counted at {to}" if to else "Counted"],
            "MISSING": [f"Missing: not found when {to} was counted" if to else "Missing"],
            "FOUND": [f"Found at {to}" if to else "Found", f"was at {frm}" if frm else ""],
            "VOIDED": ["Voided", r["note"] or ""],
        }.get(ev, [EVENT_TEXT.get(ev, ev), r["note"] or ""])
    parts += [f"by {r['who']}", f"on {r['device']}" if r["device"] else ""]
    return " · ".join(p for p in parts if p)


def box_story(db: Session, box_id: int) -> dict:
    """READ ONLY. Every event of one box, oldest first, in California time, in plain words: who, when, where, what,
    pcs, take-out reason / order, the device when known. For an EMPTY box: who took it out, when, why, from where."""
    rows = _rows(db, (
        "SELECT e.id, e.event, e.note, to_char(e.created_at AT TIME ZONE :tz, 'YYYY-MM-DD HH24:MI') AS at, "
        f"{WHO} AS who, lf.code AS from_spot, lt.code AS to_spot, {BOX_PCS} AS pcs, "
        "(SELECT string_agg(x.style || ' ' || x.color || ' ' || x.size || ' x ' || x.qty, ', ' ORDER BY x.line_no) "
        f"{LINES_AFTER}) AS contents, {device_sql('e.created_by', 'e.created_at')} AS device "
        "FROM box_events e JOIN warehouse_users u ON u.id = e.created_by "
        "LEFT JOIN locations lf ON lf.id = e.from_location_id LEFT JOIN locations lt ON lt.id = e.to_location_id "
        "WHERE e.box_id = :b ORDER BY e.created_at, e.id"), {"b": box_id, "tz": TZ})
    story = []
    for r in rows:
        r["reason"] = r["order"] = r["taken"] = None
        if r["event"] in ("EMPTIED", "CONTENTS_CHANGED"):
            m = _TAKE_OUT_NOTE.search(r["note"] or "")
            if m:
                r["reason"], r["order"] = m.group(2), (m.group(3) or "").strip() or None
                r["taken"] = (m.group(4) or "").strip() or None
        story.append({"event": r["event"], "label": EVENT_TEXT.get(r["event"], r["event"]), "at": _when(r["at"]),
                      "by": r["who"], "device": r["device"], "from": r["from_spot"], "to": r["to_spot"],
                      "pcs": r["pcs"], "reason": r["reason"], "order": r["order"], "text": _story_text(r)})
    return {"story": story, "time_zone": TZ}


def used_up(story: list) -> dict:
    """The EMPTY box's banner: the take-out that emptied it, in plain words."""
    last = next((e for e in reversed(story) if e["event"] == "EMPTIED"), None)
    if not last:
        return {"text": None, "note": USED_UP}
    parts = [f"Taken out by {last['by']}", last["at"], last["reason"] or "",
             f"Order/PO {last['order']}" if last["order"] else "", f"from {last['from']}" if last["from"] else "",
             f"{last['pcs']} pcs"]
    return {"text": " · ".join(p for p in parts if p), "note": USED_UP, "by": last["by"], "at": last["at"],
            "reason": last["reason"], "order": last["order"], "from": last["from"], "pcs": last["pcs"],
            "device": last["device"]}
