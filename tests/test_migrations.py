"""Phase 1b: Alembic is the only way the schema changes, and the migrations are reversible.

The round-trip tests use a SECOND throw-away database (warehouse_migrations_test) and run
alembic in a subprocess, so they never disturb the main test database.
"""
import os
import subprocess
import sys
from urllib.parse import urlsplit, urlunsplit

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from app import database
from app.database import Base, engine
from app.inventory_slots import ACTIVE_SLOT_INDEX
from app.main import seed_if_empty
from tests.conftest import ROOT, TEST_DB_URL, _ensure_database_exists

MIGR_DB_URL = urlunsplit(urlsplit(TEST_DB_URL)._replace(path="/warehouse_migrations_test"))
assert urlsplit(MIGR_DB_URL).path.endswith("_test")  # same local *_test safety rule as conftest

HEAD = "0013"


def test_models_match_migrated_schema():
    """Like `alembic check`: the models and the migrated database must not drift apart."""
    with engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    assert diffs == []


def test_database_is_at_head():
    current, head = database.schema_revisions()
    assert current == head == HEAD


def test_app_refuses_to_start_on_outdated_schema(monkeypatch):
    monkeypatch.setattr(database, "schema_revisions", lambda: ("0001", "0002"))
    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        seed_if_empty()


def test_history_fk_is_restrict_at_database_level(db):
    fks = inspect(engine).get_foreign_keys("stock_movements")
    item_fk = next(fk for fk in fks if fk["referred_table"] == "inventory_items")
    assert item_fk["options"].get("ondelete") == "RESTRICT"


def test_no_create_all_or_alter_in_app_code():
    for rel in ("app/main.py", "app/database.py", "app/location_engine.py", "scripts/create_admin.py",
                "scripts/migrate_inventory.py", "scripts/test_db_connection.py"):
        src = open(os.path.join(ROOT, rel), encoding="utf-8").read()
        assert "create_all" not in src, rel
        assert "ALTER TABLE" not in src.upper(), rel


# ---------------------------------------------------------------- round trip on a separate DB

def _alembic(*args, ok=True, extra_env=None):
    env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_PUBLIC_URL", "POSTGRES_URL")}
    env["DATABASE_URL"] = MIGR_DB_URL
    env.update(extra_env or {})
    r = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    if ok:
        assert r.returncode == 0, r.stderr[-2000:]
    return r


@pytest.fixture
def migr_engine():
    _ensure_database_exists(MIGR_DB_URL)
    eng = create_engine(MIGR_DB_URL.replace("postgresql://", "postgresql+psycopg2://", 1))
    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    yield eng
    eng.dispose()


def test_upgrade_downgrade_round_trip_keeps_data(migr_engine):
    _alembic("upgrade", "0001")
    with migr_engine.begin() as conn:
        conn.execute(text("INSERT INTO inventory_items (id, style, location, quantity) VALUES (1, 'A1', 'x', 3)"))
        conn.execute(text("INSERT INTO stock_movements (item_id, style, change_amount, quantity_after) "
                          "VALUES (1, 'A1', 3, 3)"))

    _alembic("upgrade", "head")
    with migr_engine.connect() as conn:
        assert conn.execute(text("SELECT is_active FROM inventory_items WHERE id = 1")).scalar() is True
    with pytest.raises(Exception, match="foreign key"):
        with migr_engine.begin() as conn:
            conn.execute(text("DELETE FROM inventory_items WHERE id = 1"))

    _alembic("downgrade", "0001")
    cols = {c["name"] for c in inspect(migr_engine).get_columns("inventory_items")}
    assert "is_active" not in cols
    with migr_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM stock_movements")).scalar() == 1

    _alembic("upgrade", "head")
    with migr_engine.connect() as conn:
        assert conn.execute(text("SELECT quantity FROM inventory_items WHERE id = 1")).scalar() == 3


def test_baseline_refuses_existing_unstamped_tables(migr_engine):
    """An existing pre-Alembic database (like production) must be stamped, never re-created."""
    Base.metadata.create_all(bind=migr_engine)  # simulate the old create_all-built schema
    r = _alembic("upgrade", "head", ok=False)
    assert r.returncode != 0
    assert "alembic stamp 0001" in r.stderr


def test_stamp_then_upgrade_existing_database(migr_engine):
    """The production path: old schema -> stamp 0001 -> upgrade head."""
    _alembic("upgrade", "0001")  # identical to the old create_all schema (checked against warehouse_dev)
    with migr_engine.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))  # now it looks like an un-managed old database
    _alembic("stamp", "0001")
    _alembic("upgrade", "head")
    r = _alembic("current")
    assert f"{HEAD} (head)" in r.stdout


_DRIFT_INDEXES = {"idx_item_part_line_sec", "ix_inventory_items_brand", "ix_inventory_items_location_code",
                  "ix_inventory_items_placement_type", "ix_inventory_items_warehouse_part"}


def test_0001a_aligns_drifted_database_and_changes_no_row(migr_engine):
    """Staging/production drift (2026-11-26 dump): 5 inventory_items indexes missing and server defaults
    on brand/warehouse_part/placement_type. stamp 0001 -> upgrade head must fix exactly that."""
    _alembic("upgrade", "0001")
    with migr_engine.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
        for name in _DRIFT_INDEXES:
            conn.execute(text(f"DROP INDEX {name}"))
        for col, val in (("brand", "ALLBIRDS"), ("warehouse_part", "PART_1"), ("placement_type", "RACK")):
            conn.execute(text(f"ALTER TABLE inventory_items ALTER COLUMN {col} SET DEFAULT '{val}'"))
        _insert_line_cartons(conn)
        before = conn.execute(text("SELECT * FROM inventory_items ORDER BY id")).fetchall()
    _alembic("stamp", "0001")
    _alembic("upgrade", "head")
    assert f"{HEAD} (head)" in _alembic("current").stdout
    insp = inspect(migr_engine)
    assert _DRIFT_INDEXES <= {i["name"] for i in insp.get_indexes("inventory_items")}
    defaults = {c["name"]: c["default"] for c in insp.get_columns("inventory_items")}
    assert [defaults[c] for c in ("brand", "warehouse_part", "placement_type")] == [None, None, None]
    with migr_engine.connect() as conn:
        after = conn.execute(text("SELECT * FROM inventory_items ORDER BY id")).fetchall()
    n = len(before[0])  # columns added later (is_active in 0002, location_id in 0004) come after these
    assert [tuple(r[:n]) for r in after] == [tuple(r) for r in before]


def test_compare_schema_ignores_column_order(tmp_path):
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    from compare_schema import normalize
    a, b = tmp_path / "a.sql", tmp_path / "b.sql"
    a.write_text("CREATE TABLE public.t (\n    id integer NOT NULL,\n    price numeric(10,2),\n    brand text\n);\n")
    b.write_text("CREATE TABLE public.t (\n    id integer NOT NULL,\n    brand text,\n    price numeric(10,2)\n);\n")
    assert normalize(str(a)) == normalize(str(b))
    b.write_text("CREATE TABLE public.t (\n    id integer NOT NULL,\n    brand text DEFAULT 'X',\n"
                 "    price numeric(10,2)\n);\n")
    assert normalize(str(a)) != normalize(str(b))


def _insert_p2(conn, style, qty, active=True, pcs=8, box=None):
    """A Part 2 (Rows) row; is_active only exists from 0002 on."""
    conn.execute(text(
        "INSERT INTO inventory_items (style, color, size, row_pos, section, level, box_num, pcs_per_box, "
        "warehouse_part, brand, location, quantity, is_active) "
        "VALUES (:s, 'CAMO', 'OS', '4', '21', '1', :b, :p, 'PART_2', 'VON DUTCH', 'Row 4 • Sec 21 • Lvl 1', :q, :a)"
    ), {"s": style, "q": qty, "a": active, "p": pcs, "b": box})


def _insert_line_cartons(conn):
    """Allbirds (Part 1, Lines) data as it is today: one row per carton, duplicates included."""
    rows = [("TB1WJBK", "7", "2", "1", "4", None, 20)] * 19 + [
        ("TB1WJBK", "8", "2", "1", "4", "3", 60),
        ("TB1WJBK", "8", "2", "1", "4", "3", 60),
        ("A12501", "9", "5", "12", "2", None, 0),
        ("A12501", "9", "5", "12", "2", "BOX-A", 7),
        ("a12501", "9", "14", "35", "1", "12", 144),
    ]
    for style, size, line, sec, lvl, box, qty in rows:
        conn.execute(text(
            "INSERT INTO inventory_items (style, color, size, line, section, level, box_num, pcs_per_box, "
            "warehouse_part, brand, location, quantity) "
            "VALUES (:s, 'STANDARD', :z, :l, :sec, :lvl, :b, 20, 'PART_1', 'ALLBIRDS', :loc, :q)"
        ), {"s": style, "z": size, "l": line, "sec": sec, "lvl": lvl, "b": box, "q": qty,
            "loc": f"Line {line} • Sec {sec} • Lvl {lvl}"})
    conn.execute(text("INSERT INTO stock_movements (item_id, style, change_amount, quantity_after) "
                      "SELECT id, style, quantity, quantity FROM inventory_items WHERE warehouse_part = 'PART_1'"))


LINE_ROWS = "warehouse_part = 'PART_1' OR coalesce(line, '') <> ''"


def _line_snapshot(eng):
    """Per Line: row count, total pcs, boxes (numeric box # = that many cartons, else 1 carton), plus every
    Line row's full content (all columns that exist since the baseline) and its stock history."""
    with eng.connect() as conn:
        per_line = conn.execute(text(
            f"SELECT line, count(*), sum(quantity), "
            f"sum(CASE WHEN box_num ~ '^[0-9]+$' THEN box_num::int ELSE 1 END) "
            f"FROM inventory_items WHERE {LINE_ROWS} GROUP BY line ORDER BY line"
        )).fetchall()
        rows = conn.execute(text(
            f"SELECT id, style, brand, warehouse_part, placement_type, color, size, line, section, level, row_pos, "
            f"box_num, location_code, location, pcs_per_box, quantity, created_at, updated_at "
            f"FROM inventory_items WHERE {LINE_ROWS} ORDER BY id"
        )).fetchall()
        history = conn.execute(text(
            f"SELECT id, item_id, style, change_amount, quantity_after, movement_type, created_at "
            f"FROM stock_movements WHERE item_id IN (SELECT id FROM inventory_items WHERE {LINE_ROWS}) ORDER BY id"
        )).fetchall()
    return per_line, rows, history


def test_no_line_row_is_changed_by_any_migration(migr_engine):
    """Allbirds (Part 1, Lines) must never be changed by a migration: row count, total pcs and boxes
    per Line - and every Line row and its history - are identical after every upgrade/downgrade,
    including an upgrade that 0003 refuses because Part 2 has duplicates."""
    _alembic("upgrade", "0001")
    with migr_engine.begin() as conn:
        _insert_line_cartons(conn)
    before = _line_snapshot(migr_engine)
    per_line = {line: (n, pcs, boxes) for line, n, pcs, boxes in before[0]}
    assert per_line == {"14": (1, 144, 12), "2": (21, 500, 25), "5": (2, 7, 2)}  # sanity: the data is there

    _alembic("upgrade", "head")
    assert _line_snapshot(migr_engine) == before
    with migr_engine.connect() as conn:  # still one row per carton, all active
        assert conn.execute(text(f"SELECT bool_and(is_active) FROM inventory_items WHERE {LINE_ROWS}")).scalar()

    _alembic("downgrade", "0002")
    assert _line_snapshot(migr_engine) == before
    _alembic("downgrade", "0001")
    assert _line_snapshot(migr_engine) == before

    # Part 2 duplicates make 0003 refuse: Lines are still untouched.
    _alembic("upgrade", "0002")
    with migr_engine.begin() as conn:
        _insert_p2(conn, "VDBP-039", 8)
        _insert_p2(conn, "VDBP-039", 8)
    assert _alembic("upgrade", "head", ok=False).returncode != 0
    assert _line_snapshot(migr_engine) == before


def test_0003_refuses_part2_duplicates_and_changes_nothing(migr_engine):
    _alembic("upgrade", "0002")
    with migr_engine.begin() as conn:
        _insert_line_cartons(conn)              # Part 1 duplicates: allowed, never reported
        _insert_p2(conn, "VDBP-039", 8)
        _insert_p2(conn, "vdbp-039", 8, box="5")  # same slot (case-insensitive; box # not part of it)
        _insert_p2(conn, "VDBP-039", 8, active=False)  # deactivated: never counts
        _insert_p2(conn, "VDBP-039", 12, pcs=12)  # other pack size = other slot
        before = conn.execute(text("SELECT * FROM inventory_items ORDER BY id")).fetchall()

    r = _alembic("upgrade", "head", ok=False)
    assert r.returncode != 0
    assert "Migration 0003 NOT applied" in r.stderr and "1 Part 2 slot(s)" in r.stderr
    assert "VDBP-039" in r.stderr and "TB1WJBK" not in r.stderr
    assert "0002" in _alembic("current").stdout
    assert ACTIVE_SLOT_INDEX not in {i["name"] for i in inspect(migr_engine).get_indexes("inventory_items")}
    with migr_engine.connect() as conn:
        after = conn.execute(text("SELECT * FROM inventory_items ORDER BY id")).fetchall()
    assert after == before

    # the read-only report lists exactly that Part 2 group (the Line cartons are not reported)
    env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_PUBLIC_URL", "POSTGRES_URL")}
    env["DATABASE_URL"] = MIGR_DB_URL
    rep = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "report_duplicate_active_rows.py")],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert rep.returncode == 1, rep.stderr
    assert "Part 2: 1 slot(s) with more than one active row, 2 rows involved." in rep.stdout
    assert "TB1WJBK" not in rep.stdout


def test_failed_upgrade_rolls_back_all_steps(migr_engine):
    """0001 -> head in one go: 0003 fails on Part 2 duplicates, so 0002 must not stay applied either."""
    _alembic("upgrade", "0001")
    with migr_engine.begin() as conn:
        for _ in range(2):
            conn.execute(text("INSERT INTO inventory_items (style, row_pos, section, level, warehouse_part, location, "
                              "quantity) VALUES ('D1', '3', '5', '2', 'PART_2', 'x', 1)"))
    assert _alembic("upgrade", "head", ok=False).returncode != 0
    assert "0001" in _alembic("current").stdout
    assert "is_active" not in {c["name"] for c in inspect(migr_engine).get_columns("inventory_items")}


def test_0003_applies_when_clean_and_downgrades(migr_engine):
    _alembic("upgrade", "0002")
    with migr_engine.begin() as conn:
        _insert_line_cartons(conn)
        _insert_p2(conn, "A1", 5)
        _insert_p2(conn, "A1", 5, active=False)
        _insert_p2(conn, "A1", 5, pcs=10)
    _alembic("upgrade", "head")
    assert ACTIVE_SLOT_INDEX in {i["name"] for i in inspect(migr_engine).get_indexes("inventory_items")}
    _alembic("downgrade", "0002")
    assert ACTIVE_SLOT_INDEX not in {i["name"] for i in inspect(migr_engine).get_indexes("inventory_items")}


def test_baseline_downgrade_needs_explicit_flag(migr_engine):
    _alembic("upgrade", "0001")
    r = _alembic("downgrade", "base", ok=False)
    assert r.returncode != 0
    assert "Refusing to downgrade below the baseline" in r.stderr
    _alembic("downgrade", "base", extra_env={"ALLOW_BASELINE_DOWNGRADE": "1"})
    assert not inspect(migr_engine).has_table("inventory_items")


def test_0004_adds_locations_without_changing_any_row(migr_engine):
    """0004 only adds the locations table and an EMPTY location_id: no inventory row changes, in any part."""
    _alembic("upgrade", "0003")
    with migr_engine.begin() as conn:
        _insert_line_cartons(conn)
        _insert_p2(conn, "VDBP-039", 24)
        cols = ("id, style, brand, warehouse_part, placement_type, color, size, line, section, level, row_pos, box_num, "
                "location_code, location, pcs_per_box, quantity, is_active, created_at, updated_at")
        before = conn.execute(text(f"SELECT {cols} FROM inventory_items ORDER BY id")).fetchall()
    line_before = _line_snapshot(migr_engine)

    _alembic("upgrade", "0004")
    with migr_engine.connect() as conn:
        assert conn.execute(text(f"SELECT {cols} FROM inventory_items ORDER BY id")).fetchall() == before
        assert conn.execute(text("SELECT count(*) FROM inventory_items WHERE location_id IS NOT NULL")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM locations")).scalar() == 0
    assert _line_snapshot(migr_engine) == line_before

    _alembic("downgrade", "0003")
    assert "location_id" not in {c["name"] for c in inspect(migr_engine).get_columns("inventory_items")}
    assert _line_snapshot(migr_engine) == line_before


def test_0004_downgrade_refuses_while_rows_are_linked(migr_engine):
    _alembic("upgrade", "0004")
    with migr_engine.begin() as conn:
        conn.execute(text("INSERT INTO warehouse_users (username, full_name, password_hash, role, assigned_zone, "
                          "is_approved) VALUES ('a', 'A', 'x', 'ADMIN', 'ALL_ZONES', 1)"))
        conn.execute(text("INSERT INTO locations (code, location_type, area, row_no, section_no, level_no, created_by) "
                          "VALUES ('R4-S21-L1', 'STORAGE', 'SHELF', 4, 21, 1, 1)"))
        _insert_p2(conn, "VDBP-039", 24)
        conn.execute(text("UPDATE inventory_items SET location_id = (SELECT id FROM locations)"))
    r = _alembic("downgrade", "0003", ok=False)
    assert r.returncode != 0 and "Downgrade 0004 refused" in r.stderr
    assert _alembic("current").stdout.split()[0] == "0004"


def test_0004a_adds_gender_without_changing_any_row(migr_engine):
    _alembic("upgrade", "0004")
    with migr_engine.begin() as conn:
        _insert_line_cartons(conn)
        _insert_p2(conn, "VDBP-039", 24)
        cols = ("id, style, brand, warehouse_part, placement_type, color, size, line, section, level, row_pos, box_num, "
                "location_code, location, location_id, pcs_per_box, quantity, is_active, created_at, updated_at")
        before = conn.execute(text(f"SELECT {cols} FROM inventory_items ORDER BY id")).fetchall()
        moves = conn.execute(text("SELECT count(*) FROM stock_movements")).scalar()
    line_before = _line_snapshot(migr_engine)

    _alembic("upgrade", "0004a")
    with migr_engine.connect() as conn:
        assert conn.execute(text(f"SELECT {cols} FROM inventory_items ORDER BY id")).fetchall() == before
        assert conn.execute(text("SELECT count(*) FROM inventory_items WHERE gender IS NOT NULL")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM stock_movements")).scalar() == moves
    assert _line_snapshot(migr_engine) == line_before

    # Only MEN / WOMEN, and only on Allbirds rows.
    for sql in ("UPDATE inventory_items SET gender = 'Men' WHERE warehouse_part = 'PART_1'",
                "UPDATE inventory_items SET gender = 'MEN' WHERE warehouse_part = 'PART_2'"):
        with pytest.raises(Exception, match="ck_inventory_items_gender"):
            with migr_engine.begin() as conn:
                conn.execute(text(sql))
    with migr_engine.begin() as conn:
        conn.execute(text("UPDATE inventory_items SET gender = 'WOMEN' WHERE id = (SELECT min(id) FROM inventory_items)"))

    r = _alembic("downgrade", "0004", ok=False)
    assert r.returncode != 0 and "Downgrade 0004a refused" in r.stderr
    assert _alembic("current").stdout.split()[0] == "0004a"
    with migr_engine.begin() as conn:
        conn.execute(text("UPDATE inventory_items SET gender = NULL"))
    _alembic("downgrade", "0004")
    assert "gender" not in {c["name"] for c in inspect(migr_engine).get_columns("inventory_items")}
    assert _line_snapshot(migr_engine) == line_before


# ---------------------------------------------------------------- 0010: boxes (add-only)

def _all_rows(eng):
    """Every inventory, history, user and location row, every column: identical before and after 0010."""
    with eng.connect() as conn:
        return [conn.execute(text(f"SELECT * FROM {t} ORDER BY 1")).fetchall()
                for t in ("inventory_items", "stock_movements", "warehouse_users", "locations", "location_changes")]


def _seed_0004a(conn):
    conn.execute(text("INSERT INTO warehouse_users (username, full_name, password_hash, role, assigned_zone, "
                      "is_approved) VALUES ('a', 'A', 'x', 'ADMIN', 'ALL_ZONES', 1)"))
    conn.execute(text("INSERT INTO locations (code, location_type, area, row_no, section_no, level_no, created_by) "
                      "VALUES ('R91-S1-L1', 'STORAGE', 'SHELF', 91, 1, 1, 1)"))
    _insert_line_cartons(conn)
    _insert_p2(conn, "VDBP-039", 24)
    conn.execute(text("UPDATE inventory_items SET gender = 'MEN' WHERE warehouse_part = 'PART_1' AND style = 'A12501'"))
    conn.execute(text("INSERT INTO stock_movements (item_id, style, change_amount, quantity_after) "
                      "SELECT id, style, quantity, quantity FROM inventory_items"))


def test_0010_adds_box_tables_without_changing_any_row(migr_engine):
    """From 0004a (production today): 0010 adds empty tables only; down and up again keep every row."""
    _alembic("upgrade", "0004a")
    with migr_engine.begin() as conn:
        _seed_0004a(conn)
    before, line_before = _all_rows(migr_engine), _line_snapshot(migr_engine)

    _alembic("upgrade", "0010")
    assert _alembic("current").stdout.split()[0] == "0010"
    assert _all_rows(migr_engine) == before and _line_snapshot(migr_engine) == line_before
    with migr_engine.connect() as conn:
        for t in ("boxes", "box_lines", "box_events"):
            assert conn.execute(text(f"SELECT count(*) FROM {t}")).scalar() == 0, t
        assert conn.execute(text("SELECT nextval('box_number_seq')")).scalar() == 10000001

    _alembic("downgrade", "0004a")
    for t in ("boxes", "box_lines", "box_events"):
        assert not inspect(migr_engine).has_table(t)
    with migr_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM pg_class WHERE relname = 'box_number_seq'")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM pg_proc WHERE proname IN "
                                 "('boxes_guard', 'box_lines_guard', 'box_events_append_only')")).scalar() == 0
    assert _all_rows(migr_engine) == before and _line_snapshot(migr_engine) == line_before
    _alembic("upgrade", "head")
    assert _all_rows(migr_engine) == before


def _box(conn, number=10000001, state="IN_STOCK", loc=True):
    return conn.execute(text(
        "INSERT INTO boxes (code, number, state, location_id, created_by) VALUES (:c, :n, :s, :l, 1) RETURNING id"),
        {"c": f"LPN{number:08d}", "n": number, "s": state,
         "l": conn.execute(text("SELECT min(id) FROM locations")).scalar() if loc else None}).scalar()


def _refused(eng, sql, match, **params):
    with pytest.raises(Exception, match=match):
        with eng.begin() as conn:
            conn.execute(text(sql), params)


def test_0010_database_rules_for_boxes(migr_engine):
    _alembic("upgrade", "0004a")
    with migr_engine.begin() as conn:
        _seed_0004a(conn)
    _alembic("upgrade", "0010")
    with migr_engine.begin() as conn:
        b = _box(conn)
        conn.execute(text("INSERT INTO box_lines (box_id, line_no, item_id, style, color, size, qty, created_by) "
                          "VALUES (:b, 1, (SELECT min(id) FROM inventory_items WHERE warehouse_part = 'PART_2'), "
                          "'VDBP-039', 'CAMO', 'OS', 24, 1)"), {"b": b})
        conn.execute(text("INSERT INTO box_events (box_id, event, created_by) VALUES (:b, 'LABELLED', 1)"), {"b": b})

    # number range and code = LPN + 8 digits of the number
    _refused(migr_engine, "INSERT INTO boxes (code, number, location_id, created_by) VALUES ('LPN00000001', 1, 1, 1)",
             "ck_boxes_number")
    _refused(migr_engine, "INSERT INTO boxes (code, number, location_id, created_by) VALUES ('LPN10000009', 10000002, 1, 1)",
             "ck_boxes_code")
    _refused(migr_engine, "INSERT INTO boxes (code, number, location_id, created_by) VALUES ('LPN10000001', 10000001, 1, 1)",
             "uq_boxes")
    _refused(migr_engine, "INSERT INTO boxes (code, number, created_by) VALUES ('LPN10000003', 10000003, 1)",
             "ck_boxes_location")
    _refused(migr_engine, "INSERT INTO boxes (code, number, state, location_id, created_by) "
                          "VALUES ('LPN10000004', 10000004, 'LOST', 1, 1)", "ck_boxes_state")
    # never deleted, truncated or renumbered; EMPTY is final
    _refused(migr_engine, "DELETE FROM boxes", "never deleted")
    _refused(migr_engine, "TRUNCATE boxes CASCADE", "never deleted")
    _refused(migr_engine, "UPDATE boxes SET number = 10000005, code = 'LPN10000005'", "never change")
    with migr_engine.begin() as conn:
        conn.execute(text("UPDATE boxes SET state = 'MISSING', updated_at = now(), updated_by = 1"))
        conn.execute(text("UPDATE boxes SET state = 'EMPTY', location_id = NULL"))
    _refused(migr_engine, "UPDATE boxes SET state = 'IN_STOCK', location_id = 1", "EMPTY")
    # lines: never deleted or edited, only marked replaced once; clean upper-case text; qty > 0
    _refused(migr_engine, "DELETE FROM box_lines", "never deleted")
    _refused(migr_engine, "UPDATE box_lines SET qty = 1", "never edited")
    with migr_engine.begin() as conn:
        conn.execute(text("UPDATE box_lines SET replaced_at = now(), replaced_by = 1"))
    _refused(migr_engine, "UPDATE box_lines SET replaced_at = now()", "never edited")
    ins = ("INSERT INTO box_lines (box_id, line_no, style, color, size, qty, created_by) "
           "VALUES ((SELECT min(id) FROM boxes), :n, :s, 'BLACK', 'M', :q, 1)")
    _refused(migr_engine, ins, "ck_box_lines_qty", n=2, s="VDX-1", q=0)
    _refused(migr_engine, ins, "ck_box_lines_style", n=2, s="vdx-1 ", q=1)
    # events: append-only; a reprint needs a reason
    _refused(migr_engine, "UPDATE box_events SET note = 'x'", "append-only")
    _refused(migr_engine, "DELETE FROM box_events", "append-only")
    _refused(migr_engine, "INSERT INTO box_events (box_id, event, created_by) VALUES (1, 'REPRINTED', 1)",
             "ck_box_events_reprint_reason")
    _refused(migr_engine, "INSERT INTO box_events (box_id, event, created_by) VALUES (1, 'SHIPPED', 1)",
             "ck_box_events_event")

    # Downgrade refuses while any box is recorded.
    r = _alembic("downgrade", "0004a", ok=False)
    assert r.returncode != 0 and "Downgrade 0010 refused" in r.stderr
    assert _alembic("current").stdout.split()[0] == "0010"


# ---------------------------------------------------------------- 0011: blank box labels (add-only)

BOX_TABLES = ("boxes", "box_lines", "box_events")


def _box_rows(eng):
    with eng.connect() as conn:
        return [conn.execute(text(f"SELECT * FROM {t} ORDER BY 1")).fetchall() for t in BOX_TABLES]


def _to_0010_with_boxes(eng):
    """0004a data, then 0010 with boxes in every 0010 state (IN_STOCK with a line, MISSING, EMPTY)."""
    _alembic("upgrade", "0004a")
    with eng.begin() as conn:
        _seed_0004a(conn)
    _alembic("upgrade", "0010")
    with eng.begin() as conn:
        a = _box(conn, 10000001)
        conn.execute(text("INSERT INTO box_lines (box_id, line_no, item_id, style, color, size, qty, created_by) "
                          "VALUES (:b, 1, (SELECT min(id) FROM inventory_items WHERE warehouse_part = 'PART_2'), "
                          "'VDBP-039', 'CAMO', 'OS', 24, 1)"), {"b": a})
        conn.execute(text("INSERT INTO box_events (box_id, event, created_by) VALUES (:b, 'LABELLED', 1)"), {"b": a})
        _box(conn, 10000002)
        _box(conn, 10000003)
        conn.execute(text("UPDATE boxes SET state = 'MISSING' WHERE number = 10000002"))
        conn.execute(text("UPDATE boxes SET state = 'EMPTY', location_id = NULL WHERE number = 10000003"))


def test_0011_changes_no_row_and_round_trips(migr_engine):
    """0010 -> 0011 -> 0010 -> 0011: every inventory, history, user, location and box row identical each time."""
    _to_0010_with_boxes(migr_engine)
    before, boxes_before, line_before = _all_rows(migr_engine), _box_rows(migr_engine), _line_snapshot(migr_engine)
    for step in ("0011", "0010", "head"):
        (_alembic("upgrade", step) if step != "0010" else _alembic("downgrade", step))
        assert _all_rows(migr_engine) == before, step
        assert _box_rows(migr_engine) == boxes_before, step
        assert _line_snapshot(migr_engine) == line_before, step
        if step == "0010":     # 0010's rules are back exactly: no blank boxes, no new events, old guard
            _refused(migr_engine, "INSERT INTO boxes (code, number, source, state, created_by) "
                                  "VALUES ('LPN10000009', 10000009, 'PREPRINT', 'BLANK', 1)", "ck_boxes")
            with migr_engine.connect() as conn:
                assert conn.execute(text("SELECT count(*) FROM pg_proc WHERE proname IN "
                                         "('box_lines_insert_guard', 'boxes_waiting_has_lines')")).scalar() == 0
    assert f"{HEAD} (head)" in _alembic("current").stdout


def _blank(conn, number, source="PREPRINT", state="BLANK", loc=None):
    return conn.execute(text(
        "INSERT INTO boxes (code, number, source, state, location_id, created_by) VALUES (:c, :n, :src, :s, :l, 1) "
        "RETURNING id"), {"c": f"LPN{number:08d}", "n": number, "src": source, "s": state, "l": loc}).scalar()


def _line_sql(box_number):
    return ("INSERT INTO box_lines (box_id, line_no, style, color, size, qty, created_by) "
            f"VALUES ((SELECT id FROM boxes WHERE number = {box_number}), "
            f"(SELECT coalesce(max(line_no), 0) + 1 FROM box_lines WHERE box_id = "
            f"(SELECT id FROM boxes WHERE number = {box_number})), 'VDX-1', 'BLACK', 'M', 6, 1)")


def test_0011_database_rules_for_blank_boxes(migr_engine):
    _to_0010_with_boxes(migr_engine)
    _alembic("upgrade", "0011")
    with migr_engine.begin() as conn:
        for n in range(10000011, 10000016):
            _blank(conn, n)
        conn.execute(text("INSERT INTO box_events (box_id, event, note, created_by) "
                          "SELECT id, 'BLANK_CREATED', 'Blank label', 1 FROM boxes WHERE state = 'BLANK'"))
        loc = conn.execute(text("SELECT min(id) FROM locations")).scalar()

    # A new box starts BLANK (source PREPRINT, and only it) or IN_STOCK; a blank has no spot.
    _refused(migr_engine, "INSERT INTO boxes (code, number, source, state, created_by) "
                          "VALUES ('LPN10000020', 10000020, 'SHELF', 'BLANK', 1)", "PREPRINT")
    _refused(migr_engine, "INSERT INTO boxes (code, number, source, state, location_id, created_by) "
                          "VALUES ('LPN10000020', 10000020, 'PREPRINT', 'IN_STOCK', :l, 1)", "PREPRINT", l=loc)
    for state in ("WAITING", "VOID", "MISSING", "EMPTY"):
        _refused(migr_engine, "INSERT INTO boxes (code, number, source, state, location_id, created_by) "
                              "VALUES ('LPN10000020', 10000020, 'SHELF', :s, :l, 1)", "starts BLANK", s=state, l=loc)
    _refused(migr_engine, "INSERT INTO boxes (code, number, source, state, location_id, created_by) "
                          "VALUES ('LPN10000020', 10000020, 'PREPRINT', 'BLANK', :l, 1)", "ck_boxes_location", l=loc)

    # BLANK: no lines; only -> WAITING (with lines, checked at commit) or -> VOID. Never straight to a spot.
    _refused(migr_engine, _line_sql(10000011), "can only be added")
    _refused(migr_engine, "UPDATE boxes SET state = 'IN_STOCK', location_id = :l WHERE number = 10000011",
             "can only be filled", l=loc)
    _refused(migr_engine, "UPDATE boxes SET state = 'MISSING', location_id = :l WHERE number = 10000011",
             "can only be filled", l=loc)
    _refused(migr_engine, "UPDATE boxes SET state = 'WAITING' WHERE number = 10000011", "has no lines")
    _refused(migr_engine, "UPDATE boxes SET state = 'WAITING', location_id = :l WHERE number = 10000011",
             "ck_boxes_location", l=loc)
    with migr_engine.begin() as conn:        # filled: state first, then its lines, in one transaction
        conn.execute(text("UPDATE boxes SET state = 'WAITING', updated_at = now(), updated_by = 1 "
                          "WHERE number = 10000011"))
        conn.execute(text(_line_sql(10000011)))
        conn.execute(text("INSERT INTO box_events (box_id, event, created_by) "
                          "SELECT id, 'FILLED', 1 FROM boxes WHERE number = 10000011"))

    # WAITING: only -> IN_STOCK at a spot. Never back to BLANK, never MISSING / EMPTY / VOID.
    for state, loc_sql, match in (("BLANK", "NULL", "can only be mapped"), ("VOID", "NULL", "can only be mapped"),
                                  ("EMPTY", "NULL", "can only be mapped"), ("MISSING", ":l", "can only be mapped"),
                                  ("IN_STOCK", "NULL", "ck_boxes_location")):
        _refused(migr_engine, f"UPDATE boxes SET state = '{state}', location_id = {loc_sql} WHERE number = 10000011",
                 match, l=loc)
    with migr_engine.begin() as conn:
        conn.execute(text("UPDATE boxes SET state = 'IN_STOCK', location_id = :l WHERE number = 10000011"), {"l": loc})
        conn.execute(text(_line_sql(10000011)))          # a box in stock can get lines, as before

    # Nothing goes back to BLANK / WAITING / VOID except from BLANK.
    for state in ("BLANK", "WAITING", "VOID"):
        _refused(migr_engine, f"UPDATE boxes SET state = '{state}', location_id = NULL WHERE number = 10000011",
                 "only a BLANK box")
        _refused(migr_engine, f"UPDATE boxes SET state = '{state}', location_id = NULL WHERE number = 10000002",
                 "only a BLANK box")

    # VOID: from BLANK, with a reason; final.
    _refused(migr_engine, "INSERT INTO box_events (box_id, event, created_by) "
                          "SELECT id, 'VOIDED', 1 FROM boxes WHERE number = 10000012", "ck_box_events_void_reason")
    with migr_engine.begin() as conn:
        conn.execute(text("UPDATE boxes SET state = 'VOID' WHERE number = 10000012"))
        conn.execute(text("INSERT INTO box_events (box_id, event, note, created_by) "
                          "SELECT id, 'VOIDED', 'printed crooked', 1 FROM boxes WHERE number = 10000012"))
    for state in ("BLANK", "WAITING", "IN_STOCK"):
        _refused(migr_engine, f"UPDATE boxes SET state = '{state}' WHERE number = 10000012", "VOID")
    _refused(migr_engine, _line_sql(10000012), "can only be added")
    _refused(migr_engine, _line_sql(10000003), "can only be added")            # EMPTY box: no new lines either

    # 0010's rules still hold.
    _refused(migr_engine, "DELETE FROM boxes WHERE number = 10000013", "never deleted")
    _refused(migr_engine, "UPDATE boxes SET source = 'SHELF' WHERE number = 10000013", "never change")
    _refused(migr_engine, "UPDATE boxes SET state = 'IN_STOCK', location_id = :l WHERE number = 10000003", "EMPTY",
             l=loc)
    _refused(migr_engine, "DELETE FROM box_events", "append-only")
    with migr_engine.begin() as conn:                  # IN_STOCK <-> MISSING and -> EMPTY unchanged
        conn.execute(text("UPDATE boxes SET state = 'MISSING' WHERE number = 10000001"))
        conn.execute(text("UPDATE boxes SET state = 'IN_STOCK' WHERE number = 10000001"))

    # Downgrade refuses while blank labels are recorded.
    r = _alembic("downgrade", "0010", ok=False)
    assert r.returncode != 0 and "Downgrade 0011 refused" in r.stderr
    assert _alembic("current").stdout.split()[0] == "0011"


# ---------------------------------------------------------------- 0012: review flags (add-only)
def test_0012_changes_no_row_and_round_trips(migr_engine):
    """0011 (with boxes) -> 0012 -> 0011 -> 0012: every existing row identical each time; the new table starts empty."""
    _to_0010_with_boxes(migr_engine)
    _alembic("upgrade", "0011")
    before, boxes_before, line_before = _all_rows(migr_engine), _box_rows(migr_engine), _line_snapshot(migr_engine)
    for step in ("0012", "0011", "0012"):
        (_alembic("upgrade", step) if step == "0012" else _alembic("downgrade", step))
        assert _all_rows(migr_engine) == before, step
        assert _box_rows(migr_engine) == boxes_before, step
        assert _line_snapshot(migr_engine) == line_before, step
        with migr_engine.connect() as conn:
            exists = conn.execute(text("SELECT to_regclass('review_flags') IS NOT NULL")).scalar()
            assert exists == (step == "0012"), step
            if exists:
                assert conn.execute(text("SELECT count(*) FROM review_flags")).scalar() == 0
            else:
                assert conn.execute(text("SELECT count(*) FROM pg_proc WHERE proname = 'review_flags_guard'")
                                    ).scalar() == 0
    assert _alembic("current").stdout.split()[0] == "0012"


def test_0012_database_rules_for_review_flags(migr_engine):
    _to_0010_with_boxes(migr_engine)
    _alembic("upgrade", "0012")
    with migr_engine.begin() as conn:
        loc = conn.execute(text("SELECT min(id) FROM locations")).scalar()
        flag = conn.execute(text(
            "INSERT INTO review_flags (kind, location_id, expected_pcs, counted_pcs, lines, created_by) "
            "VALUES ('RECOUNT', :l, 20, 5, '[{\"style\": \"VDA\"}]', 1) RETURNING id"), {"l": loc}).scalar()
    ins = ("INSERT INTO review_flags (kind, location_id, expected_pcs, counted_pcs, lines, created_by) "
           "VALUES (:k, :l, :e, :c, CAST(:j AS jsonb), 1)")
    _refused(migr_engine, ins, "ck_review_flags_kind", k="OTHER", l=loc, e=1, c=1, j="[]")
    _refused(migr_engine, ins, "ck_review_flags_pcs", k="RECOUNT", l=loc, e=-1, c=1, j="[]")
    _refused(migr_engine, ins, "ck_review_flags_lines", k="RECOUNT", l=loc, e=1, c=1, j="{}")
    _refused(migr_engine, "INSERT INTO review_flags (kind, location_id, expected_pcs, counted_pcs, created_by, "
                          "review_note) VALUES ('RECOUNT', :l, 1, 1, 1, 'x')", "ck_review_flags_note", l=loc)
    # never deleted; nothing but "reviewed" may change, and only once
    _refused(migr_engine, "DELETE FROM review_flags", "never deleted")
    _refused(migr_engine, "TRUNCATE review_flags", "never deleted")
    _refused(migr_engine, "UPDATE review_flags SET counted_pcs = 20 WHERE id = :i", "only", i=flag)
    _refused(migr_engine, "UPDATE review_flags SET review_note = 'x' WHERE id = :i", "only", i=flag)
    _refused(migr_engine, "UPDATE review_flags SET reviewed_at = now(), reviewed_by = 1, counted_pcs = 20 "
                          "WHERE id = :i", "only", i=flag)
    _refused(migr_engine, "UPDATE review_flags SET reviewed_at = now() WHERE id = :i", "ck_review_flags_reviewed",
             i=flag)
    with migr_engine.begin() as conn:
        conn.execute(text("UPDATE review_flags SET reviewed_at = now(), reviewed_by = 1, review_note = 'checked' "
                          "WHERE id = :i"), {"i": flag})
    _refused(migr_engine, "UPDATE review_flags SET review_note = 'again' WHERE id = :i", "already reviewed", i=flag)
    _refused(migr_engine, "UPDATE review_flags SET reviewed_at = NULL, reviewed_by = NULL WHERE id = :i",
             "already reviewed", i=flag)
    # Downgrade refuses while any flag exists.
    r = _alembic("downgrade", "0011", ok=False)
    assert r.returncode != 0 and "Downgrade 0012 refused" in r.stderr
    assert _alembic("current").stdout.split()[0] == "0012"


# ---------------------------------------------------------------- 0013: worker sign-in and sessions (add-only)
SIGN_IN_TABLES = ("floor_devices", "worker_badges", "worker_pins", "user_sessions", "sign_in_failures")
H = ["%064x" % n for n in range(20)]             # valid SHA-256 shaped hashes


def _to_0012_with_data(eng):
    _to_0010_with_boxes(eng)
    _alembic("upgrade", "0012")
    with eng.begin() as conn:
        conn.execute(text("UPDATE warehouse_users SET session_token = 'old-token', last_seen_at = now()"))
        conn.execute(text("INSERT INTO review_flags (kind, location_id, expected_pcs, counted_pcs, created_by) "
                          "SELECT 'RECOUNT', min(id), 20, 5, 1 FROM locations"))


def _flags(eng):
    with eng.connect() as conn:
        return conn.execute(text("SELECT * FROM review_flags ORDER BY id")).fetchall()


def test_0013_changes_no_row_and_round_trips(migr_engine):
    """0012 (Allbirds lines, Part 2, boxes, a flag, a logged-in user) -> 0013 -> 0012 -> 0013: every row identical."""
    _to_0012_with_data(migr_engine)

    def everything():
        return (_all_rows(migr_engine), _box_rows(migr_engine), _line_snapshot(migr_engine), _flags(migr_engine))
    before = everything()
    assert before[2] and before[3] and "old-token" in str(before[0])         # there is something to compare
    for step in ("0013", "0012", "0013"):
        (_alembic("upgrade", step) if step == "0013" else _alembic("downgrade", step))
        assert everything() == before, step
        with migr_engine.connect() as conn:
            for t in SIGN_IN_TABLES:
                assert conn.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": t}).scalar() == (step == "0013"), t
                if step == "0013":
                    assert conn.execute(text(f"SELECT count(*) FROM {t}")).scalar() == 0, t
            functions = conn.execute(text(
                "SELECT count(*) FROM pg_proc WHERE proname IN ('floor_devices_guard', 'worker_badges_guard', "
                "'worker_pins_guard', 'user_sessions_guard', 'sign_in_failures_append_only')")).scalar()
            assert functions == (5 if step == "0013" else 0)
    assert _alembic("current").stdout.split()[0] == "0013"


def test_0013_database_rules(migr_engine):
    _to_0012_with_data(migr_engine)
    _alembic("upgrade", "0013")
    refused = lambda sql, match, **p: _refused(migr_engine, sql, match, **p)     # noqa: E731
    session = ("INSERT INTO user_sessions (user_id, kind, method, badge_id, floor_device_id, token_hash, created_at, "
               "last_seen_at, expires_at, device) VALUES (1, :k, :m, :b, :d, :h, now(), now(), "
               "now() + interval '30 minutes', 'x')")
    pin = "INSERT INTO worker_pins (user_id, pin_hash, created_by) VALUES (1, :p, 1)"
    with migr_engine.begin() as conn:
        conn.execute(text("INSERT INTO floor_devices (name, token_hash, created_by) VALUES ('Phone 1', :h, 1)"), {"h": H[1]})
        conn.execute(text("INSERT INTO worker_badges (user_id, code_hash, created_by) VALUES (1, :h, 1)"), {"h": H[2]})
        conn.execute(text(pin), {"p": "a" * 97})
        conn.execute(text(session), dict(k="OFFICE", m="PASSWORD", b=None, d=None, h=H[3]))
        conn.execute(text(session), dict(k="FLOOR", m="BADGE", b=1, d=1, h=H[4]))
        conn.execute(text(session), dict(k="FLOOR", m="PIN", b=None, d=1, h=H[5]))
        conn.execute(text("INSERT INTO sign_in_failures (method, reason, user_id, device) VALUES ('PIN', 'WRONG_PIN', 1, 'x')"))

    # one active phone name / badge / PIN; hashes only, never the secret itself
    refused("INSERT INTO floor_devices (name, token_hash, created_by) VALUES ('PHONE 1', :h, 1)",
            "uq_floor_devices_active_name", h=H[6])
    refused("INSERT INTO floor_devices (name, token_hash, created_by) VALUES (' ', :h, 1)", "ck_floor_devices_name", h=H[6])
    refused("INSERT INTO worker_badges (user_id, code_hash, created_by) VALUES (1, :h, 1)", "uq_worker_badges_active", h=H[6])
    refused("INSERT INTO worker_badges (user_id, code_hash, created_by) VALUES (1, 'W12345678901234567890', 1)",
            "ck_worker_badges_code_hash")
    refused(pin, "uq_worker_pins_current", p="b" * 97)
    refused(pin, "ck_worker_pins_pin_hash", p="1234")
    # sessions: kind, method, phone and badge fit together; tokens are hashes and unique
    for k, m, b, d, match in (("OFFICE", "PIN", None, None, "ck_user_sessions_method"),
                              ("FLOOR", "PASSWORD", None, 1, "ck_user_sessions_method"),
                              ("FLOOR", "PIN", None, None, "ck_user_sessions_method"),
                              ("OTHER", "PIN", None, 1, "ck_user_sessions_"),
                              ("FLOOR", "BADGE", None, 1, "ck_user_sessions_badge"),
                              ("FLOOR", "PIN", 1, 1, "ck_user_sessions_badge")):
        refused(session, match, k=k, m=m, b=b, d=d, h=H[7])
    refused(session, "uq_user_sessions_token_hash", k="OFFICE", m="PASSWORD", b=None, d=None, h=H[3])
    refused(session, "ck_user_sessions_token_hash", k="OFFICE", m="PASSWORD", b=None, d=None, h="plain-token")
    refused("INSERT INTO user_sessions (user_id, kind, method, token_hash, created_at, last_seen_at, expires_at, device, "
            "ended_at, end_reason) VALUES (1, 'OFFICE', 'PASSWORD', :h, now(), now(), now() + interval '1 day', 'x', now(), "
            "'LOGOUT')", "cannot be ended already", h=H[8])

    # a session: only activity (forward) and one final end
    for change, match in (("user_id = 1, device = 'y'", "only last seen"), ("token_hash = '" + H[9] + "'", "only last seen"),
                          ("kind = 'FLOOR'", "only last seen"), ("last_seen_at = last_seen_at - interval '1 minute'", "forward"),
                          ("expires_at = expires_at - interval '1 minute'", "forward"),
                          ("ended_at = now()", "ck_user_sessions_ended"), ("ended_at = now(), end_reason = 'BORED'",
                                                                          "ck_user_sessions_end_reason")):
        refused(f"UPDATE user_sessions SET {change} WHERE id = 1", match)
    with migr_engine.begin() as conn:
        conn.execute(text("UPDATE user_sessions SET last_seen_at = last_seen_at + interval '1 minute' WHERE id = 1"))
        conn.execute(text("UPDATE user_sessions SET ended_at = now(), end_reason = 'LOGOUT', ended_by = 1 WHERE id = 1"))
    refused("UPDATE user_sessions SET ended_at = NULL, end_reason = NULL, ended_by = NULL WHERE id = 1", "never changes again")

    # PIN: 5 wrong = locked, both or neither; never edited
    refused("UPDATE worker_pins SET failed_count = 5", "ck_worker_pins_locked")
    refused("UPDATE worker_pins SET locked_until = now()", "ck_worker_pins_locked")
    refused("UPDATE worker_pins SET failed_count = 6, locked_until = now()", "ck_worker_pins")
    refused("UPDATE worker_pins SET pin_hash = repeat('c', 97)", "never edited")
    with migr_engine.begin() as conn:
        conn.execute(text("UPDATE worker_pins SET failed_count = 5, locked_until = now() + interval '15 minutes'"))
        conn.execute(text("UPDATE worker_pins SET failed_count = 0, locked_until = NULL"))

    # phone, badge, PIN: ended once, with who and why; then frozen, and a new one is possible
    for table in ("floor_devices", "worker_badges", "worker_pins"):
        refused(f"UPDATE {table} SET ended_at = now(), ended_by = 1, end_reason = ' '", f"ck_{table}_ended")
        refused(f"UPDATE {table} SET ended_at = now(), end_reason = 'x'", f"ck_{table}_ended")
        with migr_engine.begin() as conn:
            conn.execute(text(f"UPDATE {table} SET ended_at = now(), ended_by = 1, end_reason = 'lost'"))
        refused(f"UPDATE {table} SET ended_at = NULL, ended_by = NULL, end_reason = NULL", "never changes again")
    refused("UPDATE worker_badges SET code_hash = :h", "never changes again", h=H[10])
    with migr_engine.begin() as conn:
        conn.execute(text("INSERT INTO worker_badges (user_id, code_hash, created_by) VALUES (1, :h, 1)"), {"h": H[11]})
        conn.execute(text(pin), {"p": "b" * 97})
        conn.execute(text("INSERT INTO floor_devices (name, token_hash, created_by) VALUES ('Phone 1', :h, 1)"), {"h": H[12]})
    refused("UPDATE worker_badges SET code_hash = :h WHERE ended_at IS NULL", "only be ended", h=H[13])
    refused("UPDATE floor_devices SET name = 'Phone 2' WHERE ended_at IS NULL", "only be removed")

    # history is never deleted, and neither are its users
    for table in SIGN_IN_TABLES:
        refused(f"DELETE FROM {table}", "never deleted|append-only")
        refused(f"TRUNCATE {table} CASCADE", "never deleted|append-only")
    refused("UPDATE sign_in_failures SET reason = 'NO_PIN'", "append-only")
    refused("INSERT INTO sign_in_failures (method, reason, device) VALUES ('GUESS', 'WRONG_PIN', 'x')", "ck_sign_in_failures_method")
    refused("INSERT INTO sign_in_failures (method, reason, device) VALUES ('PIN', 'OTHER', 'x')", "ck_sign_in_failures_reason")
    refused("DELETE FROM warehouse_users", "foreign key")

    r = _alembic("downgrade", "0012", ok=False)
    assert r.returncode != 0 and "Downgrade 0013 refused" in r.stderr and "3 in user_sessions" in r.stderr
    assert _alembic("current").stdout.split()[0] == "0013"
