from datetime import datetime
from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Column, Date, Integer, LargeBinary, String, DateTime,
                        ForeignKey, Identity, Index, Text, UniqueConstraint, false, func, text, true)
from sqlalchemy.orm import relationship
from .access import ACCESS_CHANGE_CHECKS
from .database import Base
from .inventory_slots import ACTIVE_SLOT_EXPRESSIONS, ACTIVE_SLOT_INDEX, ACTIVE_SLOT_WHERE
from .location_codes import ITEM_LOCATION_CHECK, ITEM_LOCATION_CHECK_NAME, LOCATION_CHANGE_ACTIONS_CHECK, LOCATION_CHECKS
from .lpn import LPN_CODE_CHECK, LPN_STATUS_CHECK, LPN_VOID_CHECK, MAX_BATCH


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


class LpnLabelBatch(Base):
    """A range of LPN numbers the WMS issued and printed (migration 0005)."""
    __tablename__ = "lpn_label_batches"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    first_no = Column(Integer, nullable=False)
    last_no = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by = Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=False, index=True)
    printed_at = Column(DateTime(timezone=True), nullable=True)   # the batch PDF is handed out once
    printed_by = Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT", name="fk_lpn_label_batches_printed_by"),
                        nullable=True, index=True)

    __table_args__ = (
        CheckConstraint(f"first_no >= 1 AND last_no >= first_no AND last_no - first_no < {MAX_BATCH}",
                        name="ck_lpn_label_batches_range"),
        CheckConstraint("(printed_at IS NULL) = (printed_by IS NULL)", name="ck_lpn_label_batches_printed"),
    )


class LpnReprint(Base):
    """Append-only (DB trigger): one row per reprinted LPN label (who, when, why)."""
    __tablename__ = "lpn_reprints"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    lpn_id = Column(BigInteger, ForeignKey("lpns.id", ondelete="RESTRICT"), nullable=False, index=True)
    reason = Column(Text, nullable=False)
    reprinted_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    reprinted_by = Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=False, index=True)

    __table_args__ = (CheckConstraint("btrim(reason) <> ''", name="ck_lpn_reprints_reason"),)


class Lpn(Base):
    """One printed LPN number. PRINTED -> USED (one box forever) or VOID; enforced by the lpns_guard trigger."""
    __tablename__ = "lpns"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    code = Column(String(11), nullable=False)
    number = Column(Integer, nullable=False)
    batch_id = Column(BigInteger, ForeignKey("lpn_label_batches.id", ondelete="RESTRICT"), nullable=False, index=True)
    status = Column(String(10), nullable=False, server_default="PRINTED")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    used_at = Column(DateTime(timezone=True), nullable=True)
    used_by = Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=True, index=True)
    void_reason = Column(Text, nullable=True)
    voided_at = Column(DateTime(timezone=True), nullable=True)
    voided_by = Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=True, index=True)

    __table_args__ = (
        UniqueConstraint("code", name="uq_lpns_code"),
        UniqueConstraint("number", name="uq_lpns_number"),
        CheckConstraint(LPN_CODE_CHECK, name="ck_lpns_code"),
        CheckConstraint(LPN_STATUS_CHECK, name="ck_lpns_status"),
        CheckConstraint(LPN_VOID_CHECK, name="ck_lpns_void"),
        Index("ix_lpns_status", "status"),
    )


def _user_fk(nullable=True):
    return Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=nullable)


def _upper_text_checks(table, cols):
    return [CheckConstraint(f"{c} = upper(btrim({c})) AND {c} <> ''", name=f"ck_{table}_{c}") for c in cols]


class Receipt(Base):
    """One PO / truck (migration 0006): OPEN -> FINISHED -> APPROVED, with who and when at every step."""
    __tablename__ = "receipts"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    po_number = Column(String(60), nullable=False)
    receipt_date = Column(Date, nullable=False, server_default=func.current_date())
    status = Column(String(12), nullable=False, server_default="OPEN")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_by = _user_fk(nullable=False)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    finished_by = _user_fk()
    approved_at = Column(DateTime(timezone=True), nullable=True)
    approved_by = _user_fk()
    accepted_differences = Column(Boolean, nullable=False, server_default=false())
    approval_note = Column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("po_number = btrim(po_number) AND po_number <> ''", name="ck_receipts_po"),
        CheckConstraint("status IN ('OPEN', 'FINISHED', 'APPROVED')", name="ck_receipts_status"),
        CheckConstraint("status = 'OPEN' OR (finished_at IS NOT NULL AND finished_by IS NOT NULL)",
                        name="ck_receipts_finished"),
        CheckConstraint("status <> 'APPROVED' OR (approved_at IS NOT NULL AND approved_by IS NOT NULL)",
                        name="ck_receipts_approved"),
        CheckConstraint("NOT accepted_differences OR coalesce(btrim(approval_note), '') <> ''",
                        name="ck_receipts_differences_note"),
        *[Index(f"ix_receipts_{c}", c) for c in ("created_by", "finished_by", "approved_by", "status", "po_number")],
    )


class ReceiptFile(Base):
    """Packing list or BOL of a receipt, kept as an attachment (never deleted)."""
    __tablename__ = "receipt_files"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    receipt_id = Column(BigInteger, ForeignKey("receipts.id", ondelete="RESTRICT"), nullable=False)
    kind = Column(String(20), nullable=False)               # PACKING_LIST | BOL
    filename = Column(String(255), nullable=False)
    content_type = Column(String(120), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    data = Column(LargeBinary, nullable=False)
    uploaded_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    uploaded_by = _user_fk(nullable=False)

    __table_args__ = (
        CheckConstraint("kind IN ('PACKING_LIST', 'BOL')", name="ck_receipt_files_kind"),
        CheckConstraint("size_bytes = octet_length(data) AND size_bytes > 0", name="ck_receipt_files_size"),
        Index("ix_receipt_files_receipt_id", "receipt_id"),
        Index("ix_receipt_files_uploaded_by", "uploaded_by"),
    )


class ReceiptExpectedLine(Base):
    """What a packing list says: style / color / size / qty (per file; the latest packing list counts)."""
    __tablename__ = "receipt_expected_lines"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    receipt_id = Column(BigInteger, ForeignKey("receipts.id", ondelete="RESTRICT"), nullable=False)
    file_id = Column(BigInteger, ForeignKey("receipt_files.id", ondelete="RESTRICT"), nullable=False)
    style = Column(String(100), nullable=False)
    color = Column(String(100), nullable=False)
    size = Column(String(50), nullable=False)
    qty = Column(Integer, nullable=False)

    __table_args__ = (
        UniqueConstraint("file_id", "style", "color", "size", name="uq_receipt_expected_lines_item"),
        CheckConstraint("qty > 0", name="ck_receipt_expected_lines_qty"),
        *_upper_text_checks("receipt_expected_lines", ("style", "color", "size")),
        Index("ix_receipt_expected_lines_receipt_id", "receipt_id"),
    )


class ReceiptBox(Base):
    """One received box, identified by its LPN forever (UNIQUE lpn_id)."""
    __tablename__ = "receipt_boxes"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    receipt_id = Column(BigInteger, ForeignKey("receipts.id", ondelete="RESTRICT"), nullable=False)
    lpn_id = Column(BigInteger, ForeignKey("lpns.id", ondelete="RESTRICT"), nullable=False)
    entry_method = Column(String(10), nullable=False)       # PHOTO | MANUAL
    photo = Column(LargeBinary, nullable=True)
    photo_content_type = Column(String(120), nullable=True)
    vision_result = Column(Text, nullable=True)             # what the photo reader returned (style/color/size/qty only)
    confirmed_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    confirmed_by = _user_fk(nullable=False)
    putaway_location_id = Column(BigInteger, ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True)
    putaway_at = Column(DateTime(timezone=True), nullable=True)
    putaway_by = _user_fk()
    removed_at = Column(DateTime(timezone=True), nullable=True)   # removed while the receipt was OPEN (kept on record)
    removed_by = _user_fk()

    __table_args__ = (
        Index("uq_receipt_boxes_active_lpn", "lpn_id", unique=True, postgresql_where=text("removed_at IS NULL")),
        CheckConstraint("(removed_at IS NULL) = (removed_by IS NULL)", name="ck_receipt_boxes_removed"),
        CheckConstraint("removed_at IS NULL OR putaway_at IS NULL", name="ck_receipt_boxes_removed_not_stored"),
        CheckConstraint("entry_method IN ('PHOTO', 'MANUAL')", name="ck_receipt_boxes_method"),
        CheckConstraint("entry_method <> 'PHOTO' OR photo IS NOT NULL", name="ck_receipt_boxes_photo"),
        CheckConstraint("(putaway_location_id IS NULL) = (putaway_at IS NULL) AND (putaway_at IS NULL) = (putaway_by IS NULL)",
                        name="ck_receipt_boxes_putaway"),
        *[Index(f"ix_receipt_boxes_{c}", c) for c in ("receipt_id", "confirmed_by", "putaway_location_id", "putaway_by",
                                                       "removed_by")],
    )


class ReceiptBoxLine(Base):
    """One style / color / size / qty row of a box (a box can hold several sizes)."""
    __tablename__ = "receipt_box_lines"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    box_id = Column(BigInteger, ForeignKey("receipt_boxes.id", ondelete="RESTRICT"), nullable=False)
    line_no = Column(Integer, nullable=False)
    style = Column(String(100), nullable=False)
    color = Column(String(100), nullable=False)
    size = Column(String(50), nullable=False)
    qty = Column(Integer, nullable=False)
    replaced_at = Column(DateTime(timezone=True), nullable=True)  # set when an edit replaced this row (kept on record)

    __table_args__ = (
        UniqueConstraint("box_id", "line_no", name="uq_receipt_box_lines_line"),
        CheckConstraint("qty > 0", name="ck_receipt_box_lines_qty"),
        *_upper_text_checks("receipt_box_lines", ("style", "color", "size")),
        Index("ix_receipt_box_lines_box_id", "box_id"),
    )


class ReceiptBoxChange(Base):
    """Append-only (DB trigger): every box edit / removal while the receipt was OPEN, with the rows before and after."""
    __tablename__ = "receipt_box_changes"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    box_id = Column(BigInteger, ForeignKey("receipt_boxes.id", ondelete="RESTRICT"), nullable=False)
    action = Column(String(10), nullable=False)             # EDIT | REMOVE
    lines_before = Column(Text, nullable=False)             # JSON
    lines_after = Column(Text, nullable=True)               # JSON (EDIT only)
    reason = Column(Text, nullable=True)
    changed_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    changed_by = _user_fk(nullable=False)

    __table_args__ = (
        CheckConstraint("action IN ('EDIT', 'REMOVE')", name="ck_receipt_box_changes_action"),
        CheckConstraint("(action = 'EDIT') = (lines_after IS NOT NULL)", name="ck_receipt_box_changes_after"),
        Index("ix_receipt_box_changes_box_id", "box_id"),
        Index("ix_receipt_box_changes_changed_by", "changed_by"),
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
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(ITEM_LOCATION_CHECK, name=ITEM_LOCATION_CHECK_NAME),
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
      - assigned_zone: ALL_ZONES | PART_1_ALLBIRDS | PART_2_VD_VALENTINO (ENFORCED on every stock write,
        except for ADMIN: see app/access.py)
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
    session_token = Column(String(128), index=True, nullable=True)
    last_seen_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class UserAccessChange(Base):
    """Append-only (DB trigger, migration 0008): every role / zone change an admin made on an existing user."""
    __tablename__ = "user_access_changes"

    id = Column(BigInteger, Identity(always=True), primary_key=True)
    user_id = Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=False, index=True)
    old_role = Column(String(50), nullable=False)
    new_role = Column(String(50), nullable=False)
    old_zone = Column(String(80), nullable=False)
    new_zone = Column(String(80), nullable=False)
    changed_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    changed_by = Column(Integer, ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=False, index=True)

    __table_args__ = tuple(CheckConstraint(sql, name=name) for name, sql in ACCESS_CHANGE_CHECKS.items())


class InboundShipment(Base):
    """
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
