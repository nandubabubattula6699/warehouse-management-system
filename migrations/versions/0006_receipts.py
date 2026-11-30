"""Part 2 receiving: receipts, their files (packing list, BOL), expected lines, boxes (one per LPN) and box lines.

  receipts                one per PO / truck: OPEN -> FINISHED -> APPROVED, with who and when at every step
  receipt_files           packing list / BOL kept as attachments (bytes in the database; never deleted)
  receipt_expected_lines  style / color / size / qty from a packing list (per file, so a re-upload keeps history)
  receipt_boxes           one ACTIVE box per LPN; photo or manual entry; put-away location later. While the receipt is
                          OPEN a box can be removed: it stays recorded (removed_at / removed_by), its LPN can be reused
  receipt_box_lines       style / color / size / qty rows of a box (a box can hold several sizes); an edit marks the old
                          rows replaced (replaced_at) and adds the new ones, nothing is deleted
  receipt_box_changes     append-only record of every box edit / removal: who, when, rows before and after
Stock only changes at approval and put-away, through recorded stock_movements. Changes no existing data.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0006'
down_revision: Union[str, None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UPPER_TEXT = "{c} = upper(btrim({c})) AND {c} <> ''"
BOX_CHANGES_APPEND_ONLY = (
    "CREATE FUNCTION receipt_box_changes_append_only() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "BEGIN RAISE EXCEPTION 'receipt_box_changes is append-only (% refused)', TG_OP; END $$"
)


def _user(name, nullable=True):
    return sa.Column(name, sa.Integer(), sa.ForeignKey("warehouse_users.id", ondelete="RESTRICT"), nullable=nullable)


def _ts(name, nullable=True):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable,
                     **({"server_default": sa.func.now()} if not nullable else {}))


def upgrade() -> None:
    op.create_table(
        "receipts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("po_number", sa.String(length=60), nullable=False),
        sa.Column("receipt_date", sa.Date(), server_default=sa.func.current_date(), nullable=False),
        sa.Column("status", sa.String(length=12), server_default="OPEN", nullable=False),
        _ts("created_at", nullable=False), _user("created_by", nullable=False),
        _ts("finished_at"), _user("finished_by"),
        _ts("approved_at"), _user("approved_by"),
        sa.Column("accepted_differences", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("approval_note", sa.Text(), nullable=True),
        sa.CheckConstraint("po_number = btrim(po_number) AND po_number <> ''", name="ck_receipts_po"),
        sa.CheckConstraint("status IN ('OPEN', 'FINISHED', 'APPROVED')", name="ck_receipts_status"),
        sa.CheckConstraint("status = 'OPEN' OR (finished_at IS NOT NULL AND finished_by IS NOT NULL)",
                           name="ck_receipts_finished"),
        sa.CheckConstraint("status <> 'APPROVED' OR (approved_at IS NOT NULL AND approved_by IS NOT NULL)",
                           name="ck_receipts_approved"),
        sa.CheckConstraint("NOT accepted_differences OR coalesce(btrim(approval_note), '') <> ''",
                           name="ck_receipts_differences_note"),
    )
    for col in ("created_by", "finished_by", "approved_by", "status", "po_number"):
        op.create_index(f"ix_receipts_{col}", "receipts", [col])

    op.create_table(
        "receipt_files",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("receipt_id", sa.BigInteger(), sa.ForeignKey("receipts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=120), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        _ts("uploaded_at", nullable=False), _user("uploaded_by", nullable=False),
        sa.CheckConstraint("kind IN ('PACKING_LIST', 'BOL')", name="ck_receipt_files_kind"),
        sa.CheckConstraint("size_bytes = octet_length(data) AND size_bytes > 0", name="ck_receipt_files_size"),
    )
    op.create_index("ix_receipt_files_receipt_id", "receipt_files", ["receipt_id"])
    op.create_index("ix_receipt_files_uploaded_by", "receipt_files", ["uploaded_by"])

    op.create_table(
        "receipt_expected_lines",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("receipt_id", sa.BigInteger(), sa.ForeignKey("receipts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("file_id", sa.BigInteger(), sa.ForeignKey("receipt_files.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("style", sa.String(length=100), nullable=False),
        sa.Column("color", sa.String(length=100), nullable=False),
        sa.Column("size", sa.String(length=50), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.UniqueConstraint("file_id", "style", "color", "size", name="uq_receipt_expected_lines_item"),
        sa.CheckConstraint("qty > 0", name="ck_receipt_expected_lines_qty"),
        *[sa.CheckConstraint(UPPER_TEXT.format(c=c), name=f"ck_receipt_expected_lines_{c}") for c in ("style", "color", "size")],
    )
    op.create_index("ix_receipt_expected_lines_receipt_id", "receipt_expected_lines", ["receipt_id"])

    op.create_table(
        "receipt_boxes",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("receipt_id", sa.BigInteger(), sa.ForeignKey("receipts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("lpn_id", sa.BigInteger(), sa.ForeignKey("lpns.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("entry_method", sa.String(length=10), nullable=False),
        sa.Column("photo", sa.LargeBinary(), nullable=True),
        sa.Column("photo_content_type", sa.String(length=120), nullable=True),
        sa.Column("vision_result", sa.Text(), nullable=True),
        _ts("confirmed_at", nullable=False), _user("confirmed_by", nullable=False),
        sa.Column("putaway_location_id", sa.BigInteger(), sa.ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True),
        _ts("putaway_at"), _user("putaway_by"),
        _ts("removed_at"), _user("removed_by"),
        sa.CheckConstraint("entry_method IN ('PHOTO', 'MANUAL')", name="ck_receipt_boxes_method"),
        sa.CheckConstraint("entry_method <> 'PHOTO' OR photo IS NOT NULL", name="ck_receipt_boxes_photo"),
        sa.CheckConstraint("(putaway_location_id IS NULL) = (putaway_at IS NULL) AND (putaway_at IS NULL) = (putaway_by IS NULL)",
                           name="ck_receipt_boxes_putaway"),
        sa.CheckConstraint("(removed_at IS NULL) = (removed_by IS NULL)", name="ck_receipt_boxes_removed"),
        sa.CheckConstraint("removed_at IS NULL OR putaway_at IS NULL", name="ck_receipt_boxes_removed_not_stored"),
    )
    for col in ("receipt_id", "confirmed_by", "putaway_location_id", "putaway_by", "removed_by"):
        op.create_index(f"ix_receipt_boxes_{col}", "receipt_boxes", [col])
    # one ACTIVE box per LPN; a removed box stays on record and its LPN can be used again
    op.create_index("uq_receipt_boxes_active_lpn", "receipt_boxes", ["lpn_id"], unique=True,
                    postgresql_where=sa.text("removed_at IS NULL"))

    op.create_table(
        "receipt_box_lines",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("box_id", sa.BigInteger(), sa.ForeignKey("receipt_boxes.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("style", sa.String(length=100), nullable=False),
        sa.Column("color", sa.String(length=100), nullable=False),
        sa.Column("size", sa.String(length=50), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        _ts("replaced_at"),
        sa.UniqueConstraint("box_id", "line_no", name="uq_receipt_box_lines_line"),
        sa.CheckConstraint("qty > 0", name="ck_receipt_box_lines_qty"),
        *[sa.CheckConstraint(UPPER_TEXT.format(c=c), name=f"ck_receipt_box_lines_{c}") for c in ("style", "color", "size")],
    )
    op.create_index("ix_receipt_box_lines_box_id", "receipt_box_lines", ["box_id"])

    op.create_table(
        "receipt_box_changes",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("box_id", sa.BigInteger(), sa.ForeignKey("receipt_boxes.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("action", sa.String(length=10), nullable=False),
        sa.Column("lines_before", sa.Text(), nullable=False),
        sa.Column("lines_after", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        _ts("changed_at", nullable=False), _user("changed_by", nullable=False),
        sa.CheckConstraint("action IN ('EDIT', 'REMOVE')", name="ck_receipt_box_changes_action"),
        sa.CheckConstraint("(action = 'EDIT') = (lines_after IS NOT NULL)", name="ck_receipt_box_changes_after"),
    )
    op.create_index("ix_receipt_box_changes_box_id", "receipt_box_changes", ["box_id"])
    op.create_index("ix_receipt_box_changes_changed_by", "receipt_box_changes", ["changed_by"])
    op.execute(BOX_CHANGES_APPEND_ONLY)
    op.execute("CREATE TRIGGER trg_receipt_box_changes_append_only BEFORE UPDATE OR DELETE OR TRUNCATE "
               "ON receipt_box_changes FOR EACH STATEMENT EXECUTE FUNCTION receipt_box_changes_append_only()")


def downgrade() -> None:
    n = op.get_bind().execute(sa.text("SELECT count(*) FROM receipts")).scalar()
    if n:
        raise RuntimeError(f"Downgrade 0006 refused: {n} receipt(s) exist. Nothing changed.")
    op.drop_table("receipt_box_changes")  # drops its trigger
    op.execute("DROP FUNCTION receipt_box_changes_append_only()")
    op.drop_table("receipt_box_lines")
    op.drop_table("receipt_boxes")
    op.drop_table("receipt_expected_lines")
    op.drop_table("receipt_files")
    op.drop_table("receipts")
