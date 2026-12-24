"""Worker sign-in and sessions (floor app F5). Add-only: five new, empty tables; no existing table or row changes
(Allbirds data and warehouse_users untouched).

  floor_devices     a phone / scanner an admin set up once: badge and PIN sign-in work only there
  worker_badges     a printed badge: only the SHA-256 of its random code; one active badge per worker
  worker_pins       a worker's 4-digit PIN, salted hash; one current PIN per worker; 5 wrong -> locked_until
  user_sessions     one row per sign-in on one device: hashed token, login, last seen, expiry, device, IP, how it ended
  sign_in_failures  append-only: every refused sign-in (never what was typed)

DB guards: nothing in these tables is ever deleted or truncated. A session can only move last_seen_at / expires_at
forward and be ended once (final). A badge, PIN or phone can only be ended once; on a PIN the wrong-count and the lock can
also change while it is current. Everything else is frozen.

warehouse_users.session_token (the old single plain-text token) is NOT read by the app any more: everyone signs in once
after the deploy. The column stays, untouched, and is dropped by a later migration.
Every statement is written out here (not imported from app code), so this file never changes once released.
Downgrade refuses while any of the five tables has a row.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-24
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0013'
down_revision: Union[str, None] = '0012'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = ("floor_devices", "worker_badges", "worker_pins", "user_sessions", "sign_in_failures")   # creation order

FLOOR_DEVICES_GUARD = """
CREATE FUNCTION floor_devices_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'floor devices are never deleted (% refused)', TG_OP;
  END IF;
  IF OLD.ended_at IS NOT NULL THEN
    RAISE EXCEPTION 'floor device % was removed: it never changes again', OLD.id;
  END IF;
  IF NEW.ended_at IS NULL
     OR NEW.id IS DISTINCT FROM OLD.id OR NEW.name IS DISTINCT FROM OLD.name
     OR NEW.token_hash IS DISTINCT FROM OLD.token_hash
     OR NEW.created_at IS DISTINCT FROM OLD.created_at OR NEW.created_by IS DISTINCT FROM OLD.created_by THEN
    RAISE EXCEPTION 'floor device %: it can only be removed, once', OLD.id;
  END IF;
  RETURN NEW;
END $$
"""

WORKER_BADGES_GUARD = """
CREATE FUNCTION worker_badges_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'worker badges are never deleted (% refused)', TG_OP;
  END IF;
  IF OLD.ended_at IS NOT NULL THEN
    RAISE EXCEPTION 'worker badge % was ended: it never changes again', OLD.id;
  END IF;
  IF NEW.ended_at IS NULL
     OR NEW.id IS DISTINCT FROM OLD.id OR NEW.user_id IS DISTINCT FROM OLD.user_id
     OR NEW.code_hash IS DISTINCT FROM OLD.code_hash
     OR NEW.created_at IS DISTINCT FROM OLD.created_at OR NEW.created_by IS DISTINCT FROM OLD.created_by THEN
    RAISE EXCEPTION 'worker badge %: it can only be ended, once', OLD.id;
  END IF;
  RETURN NEW;
END $$
"""

WORKER_PINS_GUARD = """
CREATE FUNCTION worker_pins_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'worker PINs are never deleted (% refused)', TG_OP;
  END IF;
  IF OLD.ended_at IS NOT NULL THEN
    RAISE EXCEPTION 'worker PIN % was ended: it never changes again', OLD.id;
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.user_id IS DISTINCT FROM OLD.user_id
     OR NEW.pin_hash IS DISTINCT FROM OLD.pin_hash
     OR NEW.created_at IS DISTINCT FROM OLD.created_at OR NEW.created_by IS DISTINCT FROM OLD.created_by THEN
    RAISE EXCEPTION 'worker PIN %: a PIN is never edited (reset it: a new row)', OLD.id;
  END IF;
  RETURN NEW;
END $$
"""

USER_SESSIONS_GUARD = """
CREATE FUNCTION user_sessions_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'sessions are never deleted (% refused)', TG_OP;
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.ended_at IS NOT NULL THEN
      RAISE EXCEPTION 'a new session cannot be ended already';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.ended_at IS NOT NULL THEN
    RAISE EXCEPTION 'session % is ended: it never changes again', OLD.id;
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.user_id IS DISTINCT FROM OLD.user_id OR NEW.kind IS DISTINCT FROM OLD.kind
     OR NEW.method IS DISTINCT FROM OLD.method OR NEW.badge_id IS DISTINCT FROM OLD.badge_id
     OR NEW.floor_device_id IS DISTINCT FROM OLD.floor_device_id OR NEW.token_hash IS DISTINCT FROM OLD.token_hash
     OR NEW.created_at IS DISTINCT FROM OLD.created_at OR NEW.device IS DISTINCT FROM OLD.device
     OR NEW.user_agent IS DISTINCT FROM OLD.user_agent OR NEW.ip IS DISTINCT FROM OLD.ip THEN
    RAISE EXCEPTION 'session %: only last seen, expiry and the end can change', OLD.id;
  END IF;
  IF NEW.last_seen_at < OLD.last_seen_at OR NEW.expires_at < OLD.expires_at THEN
    RAISE EXCEPTION 'session %: last seen and expiry only move forward', OLD.id;
  END IF;
  RETURN NEW;
END $$
"""

SIGN_IN_FAILURES_APPEND_ONLY = """
CREATE FUNCTION sign_in_failures_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'sign_in_failures is append-only (% refused)', TG_OP; END $$
"""

HEX64 = "~ '^[0-9a-f]{64}$'"


def _id():
    return sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True)


def _user_fk(name, nullable):
    return sa.Column(name, sa.Integer(), sa.ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=nullable)


def _at(name, nullable=False, default=False):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable,
                     server_default=sa.func.now() if default else None)


def _ended(table):
    """ended_at / ended_by / end_reason: all empty (current) or all filled (ended)."""
    return [
        _at("ended_at", nullable=True), _user_fk("ended_by", nullable=True),
        sa.Column("end_reason", sa.String(200), nullable=True),
        sa.CheckConstraint("(ended_at IS NULL AND ended_by IS NULL AND end_reason IS NULL) OR "
                           "(ended_at IS NOT NULL AND ended_by IS NOT NULL AND coalesce(btrim(end_reason), '') <> '')",
                           name=f"ck_{table}_ended"),
    ]


def _guard(table, function):
    op.execute(f"CREATE TRIGGER trg_{table}_guard BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW "
               f"EXECUTE FUNCTION {function}()")
    op.execute(f"CREATE TRIGGER trg_{table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT "
               f"EXECUTE FUNCTION {function}()")


def upgrade() -> None:
    op.create_table(
        "floor_devices",
        _id(),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        _at("created_at", default=True),
        _user_fk("created_by", nullable=False),
        *_ended("floor_devices"),
        sa.UniqueConstraint("token_hash", name="uq_floor_devices_token_hash"),
        sa.CheckConstraint("name = btrim(name) AND name <> ''", name="ck_floor_devices_name"),
        sa.CheckConstraint(f"token_hash {HEX64}", name="ck_floor_devices_token_hash"),
    )
    op.create_index("uq_floor_devices_active_name", "floor_devices", [sa.text("lower(name)")], unique=True,
                    postgresql_where=sa.text("ended_at IS NULL"))
    op.create_index("ix_floor_devices_created_by", "floor_devices", ["created_by"])
    op.create_index("ix_floor_devices_ended_by", "floor_devices", ["ended_by"])

    op.create_table(
        "worker_badges",
        _id(),
        _user_fk("user_id", nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        _at("created_at", default=True),
        _user_fk("created_by", nullable=False),
        *_ended("worker_badges"),
        sa.UniqueConstraint("code_hash", name="uq_worker_badges_code_hash"),
        sa.CheckConstraint(f"code_hash {HEX64}", name="ck_worker_badges_code_hash"),
    )
    op.create_index("uq_worker_badges_active", "worker_badges", ["user_id"], unique=True,
                    postgresql_where=sa.text("ended_at IS NULL"))
    op.create_index("ix_worker_badges_user_id", "worker_badges", ["user_id"])
    op.create_index("ix_worker_badges_created_by", "worker_badges", ["created_by"])
    op.create_index("ix_worker_badges_ended_by", "worker_badges", ["ended_by"])

    op.create_table(
        "worker_pins",
        _id(),
        _user_fk("user_id", nullable=False),
        sa.Column("pin_hash", sa.String(255), nullable=False),
        _at("created_at", default=True),
        _user_fk("created_by", nullable=False),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        _at("locked_until", nullable=True),
        *_ended("worker_pins"),
        sa.CheckConstraint("length(pin_hash) > 64", name="ck_worker_pins_pin_hash"),     # salt$hash, never a plain PIN
        sa.CheckConstraint("failed_count BETWEEN 0 AND 5", name="ck_worker_pins_failed_count"),
        sa.CheckConstraint("(failed_count = 5) = (locked_until IS NOT NULL)", name="ck_worker_pins_locked"),
    )
    op.create_index("uq_worker_pins_current", "worker_pins", ["user_id"], unique=True,
                    postgresql_where=sa.text("ended_at IS NULL"))
    op.create_index("ix_worker_pins_user_id", "worker_pins", ["user_id"])
    op.create_index("ix_worker_pins_created_by", "worker_pins", ["created_by"])
    op.create_index("ix_worker_pins_ended_by", "worker_pins", ["ended_by"])

    op.create_table(
        "user_sessions",
        _id(),
        _user_fk("user_id", nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("method", sa.String(10), nullable=False),
        sa.Column("badge_id", sa.BigInteger(), sa.ForeignKey("worker_badges.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("floor_device_id", sa.BigInteger(), sa.ForeignKey("floor_devices.id", ondelete="RESTRICT"),
                  nullable=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        _at("created_at"),
        _at("last_seen_at"),
        _at("expires_at"),
        sa.Column("device", sa.String(80), nullable=False),
        sa.Column("user_agent", sa.String(400), nullable=True),
        sa.Column("ip", sa.String(45), nullable=True),
        _at("ended_at", nullable=True),
        _user_fk("ended_by", nullable=True),
        sa.Column("end_reason", sa.String(20), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_user_sessions_token_hash"),
        sa.CheckConstraint(f"token_hash {HEX64}", name="ck_user_sessions_token_hash"),
        sa.CheckConstraint("kind IN ('OFFICE', 'FLOOR')", name="ck_user_sessions_kind"),
        sa.CheckConstraint("(kind = 'OFFICE' AND method = 'PASSWORD' AND floor_device_id IS NULL) OR "
                           "(kind = 'FLOOR' AND method IN ('BADGE', 'PIN') AND floor_device_id IS NOT NULL)",
                           name="ck_user_sessions_method"),
        sa.CheckConstraint("(method = 'BADGE') = (badge_id IS NOT NULL)", name="ck_user_sessions_badge"),
        sa.CheckConstraint("last_seen_at >= created_at AND expires_at > created_at", name="ck_user_sessions_times"),
        sa.CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL) AND (ended_at IS NOT NULL OR ended_by IS NULL)",
                           name="ck_user_sessions_ended"),
        sa.CheckConstraint("end_reason IN ('LOGOUT', 'SWITCHED', 'SIGNED_OUT', 'SIGNED_OUT_ALL', 'ACCESS_REVOKED', "
                           "'PASSWORD_RESET', 'BADGE_ENDED', 'PIN_RESET', 'DEVICE_REMOVED')",
                           name="ck_user_sessions_end_reason"),
    )
    op.create_index("ix_user_sessions_open", "user_sessions", ["user_id", "expires_at"],
                    postgresql_where=sa.text("ended_at IS NULL"))
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_index("ix_user_sessions_created_at", "user_sessions", ["created_at"])
    op.create_index("ix_user_sessions_badge_id", "user_sessions", ["badge_id"])
    op.create_index("ix_user_sessions_floor_device_id", "user_sessions", ["floor_device_id"])
    op.create_index("ix_user_sessions_ended_by", "user_sessions", ["ended_by"])

    op.create_table(
        "sign_in_failures",
        _id(),
        _at("created_at", default=True),
        sa.Column("method", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(20), nullable=False),
        _user_fk("user_id", nullable=True),
        sa.Column("floor_device_id", sa.BigInteger(), sa.ForeignKey("floor_devices.id", ondelete="RESTRICT"),
                  nullable=True),
        sa.Column("device", sa.String(80), nullable=False),
        sa.Column("user_agent", sa.String(400), nullable=True),
        sa.Column("ip", sa.String(45), nullable=True),
        sa.CheckConstraint("method IN ('PASSWORD', 'BADGE', 'PIN', 'DEVICE_SETUP')", name="ck_sign_in_failures_method"),
        sa.CheckConstraint("reason IN ('UNKNOWN_USER', 'WRONG_PASSWORD', 'NOT_APPROVED', 'NOT_ALLOWED', 'WRONG_PIN', "
                           "'PIN_LOCKED', 'NO_PIN', 'UNKNOWN_BADGE', 'BADGE_ENDED')",
                           name="ck_sign_in_failures_reason"),
    )
    op.create_index("ix_sign_in_failures_created_at", "sign_in_failures", ["created_at"])
    op.create_index("ix_sign_in_failures_user_id", "sign_in_failures", ["user_id"])
    op.create_index("ix_sign_in_failures_floor_device_id", "sign_in_failures", ["floor_device_id"])

    op.execute(FLOOR_DEVICES_GUARD)
    _guard("floor_devices", "floor_devices_guard")
    op.execute(WORKER_BADGES_GUARD)
    _guard("worker_badges", "worker_badges_guard")
    op.execute(WORKER_PINS_GUARD)
    _guard("worker_pins", "worker_pins_guard")
    op.execute(USER_SESSIONS_GUARD)
    _guard("user_sessions", "user_sessions_guard")
    op.execute("CREATE TRIGGER trg_user_sessions_insert_guard BEFORE INSERT ON user_sessions FOR EACH ROW "
               "EXECUTE FUNCTION user_sessions_guard()")
    op.execute(SIGN_IN_FAILURES_APPEND_ONLY)
    op.execute("CREATE TRIGGER trg_sign_in_failures_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON sign_in_failures "
               "FOR EACH STATEMENT EXECUTE FUNCTION sign_in_failures_append_only()")


def downgrade() -> None:
    conn = op.get_bind()
    counts = {t: conn.execute(sa.text(f"SELECT count(*) FROM {t}")).scalar() for t in TABLES}
    if any(counts.values()):
        found = ", ".join(f"{n} in {t}" for t, n in counts.items() if n)
        raise RuntimeError(f"Downgrade 0013 refused: sign-in history is recorded ({found}). Nothing changed.")
    for table in reversed(TABLES):
        op.drop_table(table)              # its triggers go with it
    for fn in ("sign_in_failures_append_only", "user_sessions_guard", "worker_pins_guard", "worker_badges_guard",
               "floor_devices_guard"):
        op.execute(f"DROP FUNCTION {fn}()")
