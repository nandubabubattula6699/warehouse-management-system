from datetime import datetime
from typing import Any, Optional, List
from pydantic import BaseModel, ConfigDict, Field

class ItemBase(BaseModel):
    style: str
    brand: Optional[str] = "ALLBIRDS"
    warehouse_part: Optional[str] = "PART_1"
    placement_type: Optional[str] = "RACK"
    location_code: Optional[str] = None
    color: str = "STANDARD"
    size: str = "OS"
    line: Optional[str] = None
    section: Optional[str] = None
    level: Optional[str] = None
    row_pos: Optional[str] = None
    box_num: Optional[str] = None
    location: str
    pcs_per_box: Optional[int] = None
    quantity: int = 0
    gender: Optional[str] = None  # Allbirds only: MEN / WOMEN (input also Men, Women, M, W); empty for Part 2

class ItemCreate(ItemBase):
    pass

class ItemUpdatePayload(BaseModel):
    style: str
    color: str = "STANDARD"
    size: str = "OS"
    line: Optional[str] = None
    section: Optional[str] = None
    level: Optional[str] = None
    row_pos: Optional[str] = None
    box_num: Optional[str] = None
    pcs_per_box: Optional[int] = None
    quantity: int = 0
    gender: Optional[str] = None  # left out = unchanged; "" = clear; Men / Women (Allbirds only)
    staff_name: Optional[str] = "Nandu"

class ItemResponse(ItemBase):
    id: int
    is_active: bool = True
    created_at: datetime
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

class StyleSummary(BaseModel):
    style: str
    total_quantity: int
    location_count: int
    sizes: List[str]
    colors: List[str]

class StockAdjustPayload(BaseModel):
    change_amount: int
    reason: Optional[str] = "Quick Floor Adjust"
    staff_name: Optional[str] = "Manager"
    movement_type: Optional[str] = "QUICK_ADJUST"

class SetQuantityPayload(BaseModel):
    new_quantity: int
    reason: Optional[str] = "Direct Count Update"
    staff_name: Optional[str] = "Manager"

class WarehouseStats(BaseModel):
    total_styles: int
    total_records: int
    total_units: int
    total_locations: int

class SheetRowItem(BaseModel):
    action: str = "IN"  # IN (Add/Receive), OUT (Deduct/Ship), SET (Exact Qty), DELETE (Remove Location)
    style: str
    color: Optional[str] = "STANDARD"
    size: Optional[str] = "OS"
    line: Optional[str] = None
    section: Optional[str] = None
    level: Optional[str] = None
    row_pos: Optional[str] = None
    box_num: Optional[str] = None      # Cartons / Box #
    pcs_per_box: Optional[int] = None  # Pcs per Carton
    quantity: int = 0                  # Total Pieces
    gender: Optional[str] = None       # Allbirds only: Men / Women (or empty)

class SheetSubmitPayload(BaseModel):
    rows: List[SheetRowItem]
    sheet_note: Optional[str] = "Manager Sheet Entry"
    staff_name: Optional[str] = "Nandu"

class BulkDeletePayload(BaseModel):
    item_ids: List[int]
    staff_name: Optional[str] = "Nandu"

class StyleRenamePayload(BaseModel):
    old_style: str
    new_style: str
    staff_name: Optional[str] = "Nandu"


class ReceivingPayload(BaseModel):
    style: str
    brand: Optional[str] = "ALLBIRDS"
    warehouse_part: Optional[str] = "PART_1"
    color: str = "STANDARD"
    size: str = "OS"
    line: Optional[str] = None
    row_pos: Optional[str] = None
    section: Optional[str] = None
    level: Optional[str] = None
    box_num: Optional[str] = None
    pcs_per_box: Optional[int] = None
    quantity: int = Field(..., gt=0)
    po_number: Optional[str] = None
    notes: Optional[str] = None
    staff_name: Optional[str] = "Warehouse Manager"


# ================= INBOUND SHIPMENT & MULTI-PALLET RECEIVING SCHEMAS =================
class InboundItemPayload(BaseModel):
    style: str
    brand: Optional[str] = "ALLBIRDS"
    warehouse_part: Optional[str] = "PART_1"
    color: str = "STANDARD"
    size: str = "OS"
    line: Optional[str] = None
    row_pos: Optional[str] = None
    section: Optional[str] = None
    level: Optional[str] = None
    box_num: Optional[str] = None
    box_count: Optional[int] = 1      # None allowed (blank line); stored as 1 like before
    pcs_per_box: Optional[int] = None
    quantity: Optional[int] = 0       # None allowed (blank line); stored as 0, skipped at approval
    expected_quantity: Optional[int] = None
    location: Optional[str] = None
    notes: Optional[str] = None

class InboundItemResponse(InboundItemPayload):
    id: int
    shipment_id: int
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)

class InboundShipmentCreate(BaseModel):
    shipment_number: Optional[str] = None
    po_number: Optional[str] = None
    carrier_vendor: Optional[str] = None
    pallets_count: int = 1
    total_boxes: Optional[int] = 0
    total_units: Optional[int] = 0
    packing_list_filename: Optional[str] = None
    packing_list_data: Optional[str] = None
    commercial_invoice_filename: Optional[str] = None
    commercial_invoice_data: Optional[str] = None
    ai_extracted_raw: Optional[str] = None
    notes: Optional[str] = None
    created_by: Optional[str] = "Warehouse Manager"
    items: List[InboundItemPayload] = []

class InboundShipmentResponse(BaseModel):
    id: int
    shipment_number: str
    po_number: Optional[str] = None
    carrier_vendor: Optional[str] = None
    pallets_count: int = 1
    total_boxes: int = 0
    total_units: int = 0
    status: str = "PENDING_APPROVAL"
    packing_list_filename: Optional[str] = None
    packing_list_data: Optional[str] = None
    commercial_invoice_filename: Optional[str] = None
    commercial_invoice_data: Optional[str] = None
    ai_extracted_raw: Optional[str] = None
    notes: Optional[str] = None
    created_by: str = "Warehouse Manager"
    approved_by: Optional[str] = None
    approved_at: Optional[datetime] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    items: List[InboundItemResponse] = []
    model_config = ConfigDict(from_attributes=True)

class InboundParseRequest(BaseModel):
    packing_list_data: Optional[str] = None
    commercial_invoice_data: Optional[str] = None
    packing_list_filename: Optional[str] = None
    commercial_invoice_filename: Optional[str] = None
    raw_text: Optional[str] = None

class InboundApprovePayload(BaseModel):
    approved_by: Optional[str] = "Nandu (Admin)"
    notes: Optional[str] = None

class InboundRejectPayload(BaseModel):
    rejected_by: Optional[str] = "Nandu (Admin)"
    reason: str

class GenderImportPayload(BaseModel):
    """Recount gender map (.csv) as base64. plan_hash is required to apply: it must match the preview."""
    filename: str
    data_base64: str
    plan_hash: Optional[str] = None

class LocationImportPayload(BaseModel):
    """Row-size workbook (.xlsx) as base64. plan_hash is required to apply: it must match the preview."""
    filename: str
    data_base64: str
    plan_hash: Optional[str] = None

class EmptyRowsApplyPayload(BaseModel):
    """D0: plan_hash from the preview; include_ids = ticked rows from the 'at existing locations' list."""
    plan_hash: str
    include_ids: List[int] = []

class LinkApplyPayload(BaseModel):
    plan_hash: str

class UnlinkApplyPayload(BaseModel):
    """Undo links: exactly one of run (a D2 link run id) or code (a location code), plus the preview's plan_hash."""
    plan_hash: str
    run: Optional[str] = None
    code: Optional[str] = None

class SpotAddPayload(BaseModel):
    """Add spots (/locations): a row number (or WALL) and its new size; numbers are checked in app/location_spots.py.
    Preview without plan_hash; apply with the preview's plan_hash."""
    row: str = Field(..., max_length=10)
    shelf_sections: Any = None
    shelf_levels: Any = None
    ground_front: Any = None
    ground_back: Any = None
    wall_front: Any = None
    wall_back: Any = None
    note: Optional[str] = Field(None, max_length=150)
    plan_hash: Optional[str] = None


class SpotSwitchPayload(BaseModel):
    """Switch spots off (on=false) or on: codes and ranges as in 'print many'. Apply needs plan_hash and a reason."""
    codes: str = Field(..., max_length=5000)
    on: bool = False
    reason: Optional[str] = Field(None, max_length=150)
    plan_hash: Optional[str] = None


class StockScanLine(BaseModel):
    """A typed stock line (Map, or a found line in Count). Numbers are checked in app/stock_scan.py (never guessed)."""
    style: Optional[str] = None
    color: Optional[str] = None
    size: Optional[str] = None
    pcs_per_box: Any = None
    quantity: Any = None
    boxes: Any = None        # Map only: how many new boxes of pcs_per_box this line makes

class StockScanCounted(BaseModel):
    item_id: Any = None
    counted: Any = None

class StockScanMapPayload(BaseModel):
    """Map location: preview without plan_hash; apply with the preview's plan_hash."""
    code: str = Field(..., max_length=200)
    lines: List[StockScanLine] = []
    boxes: List[str] = Field(default_factory=list, max_length=200)   # scanned box numbers
    note: Optional[str] = Field(None, max_length=150)
    plan_hash: Optional[str] = None

class StockScanCountPayload(BaseModel):
    """Count location: loose pieces for every active row at the spot (counts[].counted), found lines not on record,
    and the scanned boxes."""
    code: str = Field(..., max_length=200)
    counts: List[StockScanCounted] = []
    found: List[StockScanLine] = []
    boxes: List[str] = Field(default_factory=list, max_length=200)   # every box scanned at the spot
    note: Optional[str] = Field(None, max_length=150)
    plan_hash: Optional[str] = None
