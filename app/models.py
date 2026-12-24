from datetime import datetime
from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Column, Integer, String, DateTime, ForeignKey, Identity,
                        Index, Text, UniqueConstraint, func, text, true)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship
from .database import Base
from .inventory_slots import ACTIVE_SLOT_EXPRESSIONS, ACTIVE_SLOT_INDEX, ACTIVE_SLOT_WHERE
from .location_codes import ITEM_LOCATION_CHECK, ITEM_LOCATION_CHECK_NAME, LOCATION_CHANGE_ACTIONS_CHECK, LOCATION_CHECKS


class Location(Base):
    """
    Part 2 location master (migration 0004): one row per physical spot, e.g. R3-S5-L2, R3-GF-L1, W-SB-L2, R-RECV.
    Codes and their checks: app/location_codes.py. Never deleted: deactivated (is_active = false).
    Part 1 (Allbirds, Lines) keeps using warehouse_locations and is not linked here.
    """
    __tablename__ = "locations"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    code = Column(String(30), nullable=False)
    location_type = Column(String(20), nullable=False)    # STORAGE | RECEIVING | STAGING | DAMAGE
    area = Column(String(20), nullable=True)              # STORAGE only: SHELF | GROUND_FRONT | GROUND_BACK | WALL_FRONT | WALL_BACK
    row_no = Column(Integer, nullable=True)
    section_no = Column(Integer, nullable=True)
    level_no = Column(Integer, nullable=True)
    putaway_sequence = Column(Integer, nullable=True)     # walking order from the dock (later)
    max_cartons = Column(Integer, nullable=True)          # optional capacity, not used yet
    is_active = Column(Boolean, nullable=False, default=True, server_default=true())
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by = Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=True)
    updated_by = Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=True)
    row_version = Column(Integer, nullable=False, server_default=text("1"))

    __table_args__ = (
        UniqueConstraint("code", name="uq_locations_code"),
        Index("ix_locations_created_by", "created_by"),
        Index("ix_locations_updated_by", "updated_by"),
        Index("ix_locations_row_area", "row_no", "area", "section_no", "level_no"),
        *[CheckConstraint(sql, name=name) for name, sql in LOCATION_CHECKS.items()],
    )


class LocationChange(Base):
    """Append-only (DB trigger): who created / deactivated / reactivated a location, when, and from which file."""
    __tablename__ = "location_changes"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    location_id = Column(BigInteger, ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False, index=True)
    action = Column(String(20), nullable=False)           # CREATE | DEACTIVATE | REACTIVATE
    source = Column(String(255), nullable=False)          # e.g. "row-size import part2_row_sizes.xlsx sha256:ab12…"
    changed_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    changed_by = Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=False, index=True)

    __table_args__ = (CheckConstraint(LOCATION_CHANGE_ACTIONS_CHECK, name="ck_location_changes_action"),)


def _user_fk(nullable: bool):
    return Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=nullable)


class Box(Base):
    """
    One physical carton (migrations 0010, 0011): code "LPN" + 8 digits from box_number_seq (LPN10000001 ...).
    state IN_STOCK / MISSING (both at a location) or EMPTY (final). Blank labels (0011): BLANK (printed, nothing in
    it, no spot) -> WAITING (filled, no spot, not in stock yet) -> IN_STOCK (mapped); BLANK -> VOID (spoiled, final).
    source SHELF (labelled from shelf stock), PREPRINT (blank label), RECEIPT reserved for receiving later.
    DB guard: never deleted; code / number / source / creator never change; only the paths above are allowed.
    Boxes are a layer over the stock rows: the rows (inventory_items) stay the true quantities.
    """
    __tablename__ = "boxes"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    code = Column(String(11), nullable=False)
    number = Column(Integer, nullable=False)
    source = Column(String(10), nullable=False, server_default="SHELF")
    state = Column(String(10), nullable=False, server_default="IN_STOCK")
    location_id = Column(BigInteger, ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by = _user_fk(nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=True)
    updated_by = _user_fk(nullable=True)

    __table_args__ = (
        UniqueConstraint("code", name="uq_boxes_code"),
        UniqueConstraint("number", name="uq_boxes_number"),
        CheckConstraint("number BETWEEN 10000001 AND 99999999", name="ck_boxes_number"),
        CheckConstraint("code = 'LPN' || lpad(number::text, 8, '0')", name="ck_boxes_code"),
        CheckConstraint("source IN ('SHELF', 'RECEIPT', 'PREPRINT')", name="ck_boxes_source"),
        CheckConstraint("state IN ('IN_STOCK', 'MISSING', 'EMPTY', 'BLANK', 'WAITING', 'VOID')", name="ck_boxes_state"),
        CheckConstraint("(state IN ('IN_STOCK', 'MISSING') AND location_id IS NOT NULL) OR state = 'EMPTY' "
                        "OR (state IN ('BLANK', 'WAITING', 'VOID') AND location_id IS NULL)", name="ck_boxes_location"),
        CheckConstraint("(updated_at IS NULL) = (updated_by IS NULL)", name="ck_boxes_updated"),
        Index("ix_boxes_location_id", "location_id"),
        Index("ix_boxes_state", "state"),
        Index("ix_boxes_created_by", "created_by"),
        Index("ix_boxes_updated_by", "updated_by"),
    )


class BoxLine(Base):
    """What is in a box: style / color / size / qty and the Part 2 stock row the pieces belong to (item_id).
    Never deleted or edited (DB guard): a change marks the line replaced and adds a new one."""
    __tablename__ = "box_lines"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    box_id = Column(BigInteger, ForeignKey("boxes.id", ondelete="RESTRICT"), nullable=False)
    line_no = Column(Integer, nullable=False)
    item_id = Column(Integer, ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=True)
    style = Column(String(100), nullable=False)
    color = Column(String(100), nullable=False)
    size = Column(String(50), nullable=False)
    qty = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by = _user_fk(nullable=False)
    replaced_at = Column(DateTime(timezone=True), nullable=True)
    replaced_by = _user_fk(nullable=True)

    __table_args__ = (
        UniqueConstraint("box_id", "line_no", name="uq_box_lines_box_line"),
        CheckConstraint("qty > 0", name="ck_box_lines_qty"),
        CheckConstraint("line_no >= 1", name="ck_box_lines_line_no"),
        CheckConstraint("(replaced_at IS NULL) = (replaced_by IS NULL)", name="ck_box_lines_replaced"),
        *[CheckConstraint(f"{c} = upper(btrim({c})) AND {c} <> ''", name=f"ck_box_lines_{c}")
          for c in ("style", "color", "size")],
        Index("ix_box_lines_box_id", "box_id"),
        Index("ix_box_lines_item_id", "item_id"),
        Index("ix_box_lines_created_by", "created_by"),
        Index("ix_box_lines_replaced_by", "replaced_by"),
    )


BOX_EVENTS = ("LABELLED", "LABEL_PRINTED", "REPRINTED", "MAPPED", "MOVED", "COUNTED", "FOUND", "MISSING",
              "CONTENTS_CHANGED", "EMPTIED", "BLANK_CREATED", "FILLED", "VOIDED")


class BoxEvent(Base):
    """Append-only (DB trigger): every box action, who, when, from / to spot, note. A reprint or void needs a reason."""
    __tablename__ = "box_events"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    box_id = Column(BigInteger, ForeignKey("boxes.id", ondelete="RESTRICT"), nullable=False)
    event = Column(String(20), nullable=False)
    from_location_id = Column(BigInteger, ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True)
    to_location_id = Column(BigInteger, ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by = _user_fk(nullable=False)

    __table_args__ = (
        CheckConstraint("event IN (" + ", ".join(f"'{e}'" for e in BOX_EVENTS) + ")", name="ck_box_events_event"),
        CheckConstraint("event <> 'REPRINTED' OR coalesce(btrim(note), '') <> ''", name="ck_box_events_reprint_reason"),
        CheckConstraint("event <> 'VOIDED' OR coalesce(btrim(note), '') <> ''", name="ck_box_events_void_reason"),
        Index("ix_box_events_box_id", "box_id"),
        Index("ix_box_events_created_by", "created_by"),
        Index("ix_box_events_from_location_id", "from_location_id"),
        Index("ix_box_events_to_location_id", "to_location_id"),
    )


class ReviewFlag(Base):
    """Migration 0012: something a manager or admin should look at (shown on the office Dashboard until "Reviewed").
    kind RECOUNT: a floor Recount whose line differences add up to more than 10 pcs (applied at once, flagged after).
    kind TAKE_OUT: a floor Take out of more than 10 pcs for Damaged / Return to vendor / Correction (never blocked).
    DB guard: never deleted; only reviewed_at / reviewed_by / review_note can be set, once."""
    __tablename__ = "review_flags"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    kind = Column(String(20), nullable=False)
    location_id = Column(BigInteger, ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False)
    expected_pcs = Column(Integer, nullable=False)
    counted_pcs = Column(Integer, nullable=False)
    lines = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by = _user_fk(nullable=False)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    reviewed_by = _user_fk(nullable=True)
    review_note = Column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("kind IN ('RECOUNT', 'TAKE_OUT')", name="ck_review_flags_kind"),
        CheckConstraint("expected_pcs >= 0 AND counted_pcs >= 0", name="ck_review_flags_pcs"),
        CheckConstraint("jsonb_typeof(lines) = 'array'", name="ck_review_flags_lines"),
        CheckConstraint("(reviewed_at IS NULL) = (reviewed_by IS NULL)", name="ck_review_flags_reviewed"),
        CheckConstraint("reviewed_at IS NOT NULL OR review_note IS NULL", name="ck_review_flags_note"),
        Index("ix_review_flags_open", "created_at", postgresql_where=text("reviewed_at IS NULL")),
        Index("ix_review_flags_location_id", "location_id"),
        Index("ix_review_flags_created_by", "created_by"),
        Index("ix_review_flags_reviewed_by", "reviewed_by"),
    )


class WarehouseLocation(Base):
    """
    Master physical location map for the 50,000+ sq ft warehouse:
      - PART_1: Allbirds Zone -> 14 Lines (Line 1..14), each 32-35+ Sections, 4 Levels
      - PART_2: Von Dutch & Valentino Zone -> 14 Rows (Row 1..14 + WALL), each 36 Sections
                plus Ground FRONT, Ground BACK, and WALL placements, 4 Levels
    """
    __tablename__ = "warehouse_locations"

    id = Column(Integer, primary_key=True, index=True)
    location_code = Column(String(120), unique=True, index=True, nullable=False)
    warehouse_part = Column(String(30), index=True, nullable=False)   # PART_1 | PART_2
    zone_label = Column(String(100), nullable=False)                  # Allbirds Zone | Von Dutch & Valentino Zone
    aisle_type = Column(String(20), index=True, nullable=False)       # LINE | ROW | WALL
    aisle_number = Column(String(30), index=True, nullable=False)     # 1..14 or WALL
    section = Column(String(50), index=True, nullable=False)          # 1..36, FRONT, BACK, WALL
    level = Column(String(30), index=True, nullable=False)            # 1..4
    placement_type = Column(String(30), index=True, nullable=False)   # RACK | GROUND_FRONT | GROUND_BACK | WALL
    display_location = Column(String(200), index=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class InventoryItem(Base):
    __tablename__ = "inventory_items"

    id = Column(Integer, primary_key=True, index=True)
    style = Column(String(100), index=True, nullable=False)           # e.g. "A12501", "VDSW-2092 SND", "VOSB-028"
    brand = Column(String(60), index=True, default="ALLBIRDS")        # ALLBIRDS | VON DUTCH | VALENTINO | ED HARDY
    warehouse_part = Column(String(30), index=True, default="PART_1") # PART_1 (Lines) | PART_2 (Rows/Ground/Wall)
    placement_type = Column(String(30), index=True, default="RACK")   # RACK | GROUND_FRONT | GROUND_BACK | WALL
    color = Column(String(100), index=True, default="STANDARD")
    size = Column(String(50), index=True, default="OS")
    line = Column(String(50), index=True, nullable=True)              # Part 1: Line 1..14
    section = Column(String(50), index=True, nullable=True)           # Sec 1..36 or FRONT / BACK / WALL
    level = Column(String(50), index=True, nullable=True)             # Lvl 1..4
    row_pos = Column(String(50), index=True, nullable=True)           # Part 2: Row 1..14 or WALL
    box_num = Column(String(50), nullable=True)                       # Box # / Cartons
    location_code = Column(String(120), index=True, nullable=True)    # Links to WarehouseLocation.location_code
    location = Column(String(200), index=True, nullable=False, default="Unassigned")
    pcs_per_box = Column(Integer, nullable=True)
    quantity = Column(Integer, default=0, nullable=False, index=True)
    # False = deactivated: hidden from lookups/maps/picking, kept for its stock history (never deleted).
    is_active = Column(Boolean, nullable=False, default=True, server_default=true(), index=True)
    # Part 2 only (DB check): link to the locations master. Empty until a recorded linking step fills it.
    location_id = Column(BigInteger, ForeignKey("locations.id", ondelete="RESTRICT",
                                                 name="fk_inventory_items_location_id"), nullable=True, index=True)
    # Allbirds only (DB checks): MEN / WOMEN or empty (migration 0004a). Shown as Men / Women.
    gender = Column(String(10), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(ITEM_LOCATION_CHECK, name=ITEM_LOCATION_CHECK_NAME),
        CheckConstraint("gender IS NULL OR gender IN ('MEN', 'WOMEN')", name="ck_inventory_items_gender_values"),
        CheckConstraint("gender IS NULL OR warehouse_part = 'PART_1'", name="ck_inventory_items_gender_part1_only"),
        Index("idx_item_style_loc", "style", "location"),
        Index("idx_item_style_size_color", "style", "size", "color"),
        Index("idx_item_part_line_sec", "warehouse_part", "line", "row_pos", "section", "level"),
        # Part 2 only: one ACTIVE row per location + style + color + size + pack size. Migration 0003;
        # definition shared with app/inventory_slots.py. Part 1 (Lines) keeps one row per carton.
        Index(
            ACTIVE_SLOT_INDEX,
            *[text(expr) for expr in ACTIVE_SLOT_EXPRESSIONS],
            unique=True,
            postgresql_where=text(ACTIVE_SLOT_WHERE),
        ),
    )

    # History is never deleted with its item: the DB foreign key is ON DELETE RESTRICT and
    # passive_deletes="all" stops the ORM from touching movements when an item is deleted.
    movements = relationship(
        "StockMovement",
        back_populates="item",
        cascade="save-update, merge",
        passive_deletes="all",
        order_by="desc(StockMovement.created_at)"
    )


class StockMovement(Base):
    __tablename__ = "stock_movements"

    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False, index=True)
    style = Column(String(100), index=True, nullable=False)
    change_amount = Column(Integer, nullable=False)
    quantity_after = Column(Integer, nullable=False)
    movement_type = Column(String(50), default="QUICK_ADJUST")
    reason = Column(String(255), nullable=True)
    staff_name = Column(String(100), default="Manager")
    created_at = Column(DateTime, default=datetime.utcnow, index=True)

    item = relationship("InventoryItem", back_populates="movements")


class WarehouseUser(Base):
    """
    User accounts & access control for Warehouse OS:
      - role: ADMIN | MANAGER | PART_1_LEAD | PART_2_LEAD | STAFF
      - assigned_zone: ALL_ZONES | PART_1_ALLBIRDS | PART_2_VD_VALENTINO
      - is_approved: 1 (Approved/Active), 0 (Pending Admin Approval), -1 (Revoked/Blocked)
    """
    __tablename__ = "warehouse_users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(100), unique=True, index=True, nullable=False)
    email = Column(String(150), unique=True, index=True, nullable=True)
    full_name = Column(String(120), nullable=False)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(50), default="STAFF", nullable=False)
    assigned_zone = Column(String(80), default="ALL_ZONES", nullable=False)
    is_approved = Column(Integer, default=0, nullable=False, index=True)  # 1=Active, 0=Pending, -1=Revoked
    # RETIRED (migration 0013): never read; sessions are in user_sessions. Dropped by a later migration.
    session_token = Column(String(128), index=True, nullable=True)
    last_seen_at = Column(DateTime, nullable=True)       # before 0013 only; now user_sessions.last_seen_at
    created_at = Column(DateTime, default=datetime.utcnow)


# ------------------------------------------------------------------------------- worker sign-in + sessions (0013)
_HEX64 = "~ '^[0-9a-f]{64}$'"


def _ended_check(table: str):
    return CheckConstraint("(ended_at IS NULL AND ended_by IS NULL AND end_reason IS NULL) OR "
                           "(ended_at IS NOT NULL AND ended_by IS NOT NULL AND coalesce(btrim(end_reason), '') <> '')",
                           name=f"ck_{table}_ended")


class FloorDevice(Base):
    """A phone / scanner an admin set up once (cookie, only its hash here). Badge and PIN sign-in work only there.
    DB guard: never deleted; can only be removed (ended), once."""
    __tablename__ = "floor_devices"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    name = Column(String(60), nullable=False)
    token_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by = _user_fk(nullable=False)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    ended_by = _user_fk(nullable=True)
    end_reason = Column(String(200), nullable=True)

    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_floor_devices_token_hash"),
        CheckConstraint("name = btrim(name) AND name <> ''", name="ck_floor_devices_name"),
        CheckConstraint(f"token_hash {_HEX64}", name="ck_floor_devices_token_hash"),
        _ended_check("floor_devices"),
        Index("uq_floor_devices_active_name", text("lower(name)"), unique=True,
              postgresql_where=text("ended_at IS NULL")),
        Index("ix_floor_devices_created_by", "created_by"),
        Index("ix_floor_devices_ended_by", "ended_by"),
    )


class WorkerBadge(Base):
    """A printed badge (Code 128 "W" + 20 random digits; only the SHA-256 is kept). One active badge per worker.
    DB guard: never deleted; can only be ended (reprinted, revoked), once."""
    __tablename__ = "worker_badges"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    user_id = _user_fk(nullable=False)
    code_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by = _user_fk(nullable=False)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    ended_by = _user_fk(nullable=True)
    end_reason = Column(String(200), nullable=True)

    __table_args__ = (
        UniqueConstraint("code_hash", name="uq_worker_badges_code_hash"),
        CheckConstraint(f"code_hash {_HEX64}", name="ck_worker_badges_code_hash"),
        _ended_check("worker_badges"),
        Index("uq_worker_badges_active", "user_id", unique=True, postgresql_where=text("ended_at IS NULL")),
        Index("ix_worker_badges_user_id", "user_id"),
        Index("ix_worker_badges_created_by", "created_by"),
        Index("ix_worker_badges_ended_by", "ended_by"),
    )


class WorkerPin(Base):
    """A worker's 4-digit PIN (salted hash). One current PIN per worker; a reset ends it and adds a new row.
    failed_count 5 = locked until locked_until. DB guard: never deleted, the hash never changes."""
    __tablename__ = "worker_pins"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    user_id = _user_fk(nullable=False)
    pin_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by = _user_fk(nullable=False)
    failed_count = Column(Integer, nullable=False, default=0, server_default=text("0"))
    locked_until = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    ended_by = _user_fk(nullable=True)
    end_reason = Column(String(200), nullable=True)

    __table_args__ = (
        CheckConstraint("length(pin_hash) > 64", name="ck_worker_pins_pin_hash"),
        CheckConstraint("failed_count BETWEEN 0 AND 5", name="ck_worker_pins_failed_count"),
        CheckConstraint("(failed_count = 5) = (locked_until IS NOT NULL)", name="ck_worker_pins_locked"),
        _ended_check("worker_pins"),
        Index("uq_worker_pins_current", "user_id", unique=True, postgresql_where=text("ended_at IS NULL")),
        Index("ix_worker_pins_user_id", "user_id"),
        Index("ix_worker_pins_created_by", "created_by"),
        Index("ix_worker_pins_ended_by", "ended_by"),
    )


class UserSession(Base):
    """One sign-in on one device (logic: app/sessions.py). kind OFFICE (password) or FLOOR (badge / PIN: floor rights
    only). Active = not ended and expires_at in the future. A session that timed out keeps ended_at empty.
    DB guard: never deleted; last seen / expiry only move forward; ended once, final."""
    __tablename__ = "user_sessions"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    user_id = _user_fk(nullable=False)
    kind = Column(String(10), nullable=False)
    method = Column(String(10), nullable=False)
    badge_id = Column(BigInteger, ForeignKey("worker_badges.id", ondelete="RESTRICT"), nullable=True)
    floor_device_id = Column(BigInteger, ForeignKey("floor_devices.id", ondelete="RESTRICT"), nullable=True)
    token_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)
    last_seen_at = Column(DateTime(timezone=True), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    device = Column(String(80), nullable=False)             # "iPhone · Safari"
    user_agent = Column(String(400), nullable=True)
    ip = Column(String(45), nullable=True)                  # shown only, never used for a decision
    ended_at = Column(DateTime(timezone=True), nullable=True)
    ended_by = _user_fk(nullable=True)
    end_reason = Column(String(20), nullable=True)

    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_user_sessions_token_hash"),
        CheckConstraint(f"token_hash {_HEX64}", name="ck_user_sessions_token_hash"),
        CheckConstraint("kind IN ('OFFICE', 'FLOOR')", name="ck_user_sessions_kind"),
        CheckConstraint("(kind = 'OFFICE' AND method = 'PASSWORD' AND floor_device_id IS NULL) OR "
                        "(kind = 'FLOOR' AND method IN ('BADGE', 'PIN') AND floor_device_id IS NOT NULL)",
                        name="ck_user_sessions_method"),
        CheckConstraint("(method = 'BADGE') = (badge_id IS NOT NULL)", name="ck_user_sessions_badge"),
        CheckConstraint("last_seen_at >= created_at AND expires_at > created_at", name="ck_user_sessions_times"),
        CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL) AND (ended_at IS NOT NULL OR ended_by IS NULL)",
                        name="ck_user_sessions_ended"),
        CheckConstraint("end_reason IN ('LOGOUT', 'SWITCHED', 'SIGNED_OUT', 'SIGNED_OUT_ALL', 'ACCESS_REVOKED', "
                        "'PASSWORD_RESET', 'BADGE_ENDED', 'PIN_RESET', 'DEVICE_REMOVED')",
                        name="ck_user_sessions_end_reason"),
        Index("ix_user_sessions_open", "user_id", "expires_at", postgresql_where=text("ended_at IS NULL")),
        Index("ix_user_sessions_user_id", "user_id"),
        Index("ix_user_sessions_created_at", "created_at"),
        Index("ix_user_sessions_badge_id", "badge_id"),
        Index("ix_user_sessions_floor_device_id", "floor_device_id"),
        Index("ix_user_sessions_ended_by", "ended_by"),
    )


class SignInFailure(Base):
    """Append-only (DB trigger): every refused sign-in. Never what was typed (people type passwords in the name box)."""
    __tablename__ = "sign_in_failures"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    method = Column(String(20), nullable=False)
    reason = Column(String(20), nullable=False)
    user_id = _user_fk(nullable=True)
    floor_device_id = Column(BigInteger, ForeignKey("floor_devices.id", ondelete="RESTRICT"), nullable=True)
    device = Column(String(80), nullable=False)
    user_agent = Column(String(400), nullable=True)
    ip = Column(String(45), nullable=True)

    __table_args__ = (
        CheckConstraint("method IN ('PASSWORD', 'BADGE', 'PIN', 'DEVICE_SETUP')", name="ck_sign_in_failures_method"),
        CheckConstraint("reason IN ('UNKNOWN_USER', 'WRONG_PASSWORD', 'NOT_APPROVED', 'NOT_ALLOWED', 'WRONG_PIN', "
                        "'PIN_LOCKED', 'NO_PIN', 'UNKNOWN_BADGE', 'BADGE_ENDED')", name="ck_sign_in_failures_reason"),
        Index("ix_sign_in_failures_created_at", "created_at"),
        Index("ix_sign_in_failures_user_id", "user_id"),
        Index("ix_sign_in_failures_floor_device_id", "floor_device_id"),
    )


class InboundShipment(Base):
    """
    FEATURE REMOVED (Add Receiving / Inbound Queue, branch cleanup/header-receiving-photo-ai): no route or page
    uses this any more. The table and its history are kept (no migration); the class stays so the models keep
    matching the migrated schema (tests/test_migrations.py).
    Tracks inbound warehouse shipments (1 to 20 pallets, 8 to 40 boxes/pallet).
    Stores uploaded Packing List & Commercial Invoice document scans/photos,
    AI extracted line items, verified shelf locations, and Admin approval state.
    """
    __tablename__ = "inbound_shipments"

    id = Column(Integer, primary_key=True, index=True)
    shipment_number = Column(String(100), unique=True, index=True, nullable=False)
    po_number = Column(String(100), index=True, nullable=True)
    carrier_vendor = Column(String(150), nullable=True)
    pallets_count = Column(Integer, default=1, nullable=False)
    total_boxes = Column(Integer, default=0, nullable=False)
    total_units = Column(Integer, default=0, nullable=False)
    status = Column(String(50), default="PENDING_APPROVAL", index=True, nullable=False)  # PENDING_APPROVAL | APPROVED | REJECTED | DRAFT
    packing_list_filename = Column(String(255), nullable=True)
    packing_list_data = Column(Text, nullable=True)          # Base64 data URI for instant in-browser preview
    commercial_invoice_filename = Column(String(255), nullable=True)
    commercial_invoice_data = Column(Text, nullable=True)   # Base64 data URI
    ai_extracted_raw = Column(Text, nullable=True)          # Raw JSON from LLM document parser
    notes = Column(Text, nullable=True)
    created_by = Column(String(120), default="Warehouse Manager", nullable=False)
    approved_by = Column(String(120), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    items = relationship(
        "InboundShipmentItem",
        back_populates="shipment",
        cascade="all, delete-orphan",
        order_by="InboundShipmentItem.id"
    )


class InboundShipmentItem(Base):
    """
    FEATURE REMOVED (Add Receiving / Inbound Queue, branch cleanup/header-receiving-photo-ai): no route or page
    uses this any more. The table and its history are kept (no migration); the class stays so the models keep
    matching the migrated schema (tests/test_migrations.py).
    Staged item line in an inbound shipment.
    Records style, color, size, quantity, box count, and physical warehouse shelf location
    entered by the Manager before committing to live inventory.
    """
    __tablename__ = "inbound_shipment_items"

    id = Column(Integer, primary_key=True, index=True)
    shipment_id = Column(Integer, ForeignKey("inbound_shipments.id", ondelete="CASCADE"), nullable=False, index=True)
    style = Column(String(100), index=True, nullable=False)
    brand = Column(String(60), default="ALLBIRDS")
    warehouse_part = Column(String(30), default="PART_1")
    color = Column(String(100), default="STANDARD")
    size = Column(String(50), default="OS")
    line = Column(String(50), nullable=True)
    row_pos = Column(String(50), nullable=True)
    section = Column(String(50), nullable=True)
    level = Column(String(50), nullable=True)
    box_num = Column(String(50), nullable=True)
    box_count = Column(Integer, default=1)
    pcs_per_box = Column(Integer, nullable=True)
    quantity = Column(Integer, default=0, nullable=False)       # Received physical units
    expected_quantity = Column(Integer, nullable=True)          # Quantity per packing list/invoice
    location = Column(String(200), default="Unassigned")
    notes = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    shipment = relationship("InboundShipment", back_populates="items")
