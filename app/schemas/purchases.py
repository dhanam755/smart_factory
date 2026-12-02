from datetime import date, datetime
from decimal import Decimal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.models import MaterialUnit, PurchasePaymentStatus, PurchaseStatus
from app.schemas.master_data import PageResponse


class PurchaseItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_material_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0, max_digits=14, decimal_places=3)
    unit: MaterialUnit
    unit_cost: Decimal = Field(gt=0, max_digits=14, decimal_places=3)
    gst_rate: Decimal | None = Field(
        default=None, ge=0, le=100, max_digits=5, decimal_places=2
    )


class PurchaseCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purchase_number: str | None = Field(default=None, min_length=1, max_length=50)
    supplier_id: int = Field(gt=0)
    purchase_date: date
    expected_delivery_date: date | None = None
    supplier_invoice_number: str | None = Field(default=None, max_length=80)
    notes: str | None = Field(default=None, max_length=2000)
    items: list[PurchaseItemInput] = Field(min_length=1, max_length=100)

    @field_validator("purchase_number", "supplier_invoice_number", "notes")
    @classmethod
    def trim_optional_strings(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_delivery_date(self) -> "PurchaseCreateRequest":
        if (
            self.expected_delivery_date is not None
            and self.expected_delivery_date < self.purchase_date
        ):
            raise ValueError("Expected delivery date cannot precede purchase date")
        material_ids = [item.raw_material_id for item in self.items]
        if len(material_ids) != len(set(material_ids)):
            raise ValueError("Each raw material may appear only once per purchase")
        return self


class PurchaseUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier_id: int | None = Field(default=None, gt=0)
    purchase_date: date | None = None
    expected_delivery_date: date | None = None
    supplier_invoice_number: str | None = Field(default=None, max_length=80)
    notes: str | None = Field(default=None, max_length=2000)
    items: list[PurchaseItemInput] | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_patch(self) -> "PurchaseUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update")
        if "supplier_id" in self.model_fields_set and self.supplier_id is None:
            raise ValueError("Supplier cannot be null")
        if "purchase_date" in self.model_fields_set and self.purchase_date is None:
            raise ValueError("Purchase date cannot be null")
        if self.items is not None:
            material_ids = [item.raw_material_id for item in self.items]
            if len(material_ids) != len(set(material_ids)):
                raise ValueError("Each raw material may appear only once per purchase")
        return self


class PurchaseReceiptItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0, max_digits=14, decimal_places=3)


class PurchaseReceiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(min_length=1, max_length=80)
    receipt_date: date
    items: list[PurchaseReceiptItemInput] = Field(min_length=1, max_length=100)

    @field_validator("idempotency_key")
    @classmethod
    def validate_idempotency_key(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Idempotency key must not be blank")
        return normalized

    @model_validator(mode="after")
    def validate_unique_items(self) -> "PurchaseReceiveRequest":
        item_ids = [item.item_id for item in self.items]
        if len(item_ids) != len(set(item_ids)):
            raise ValueError("Receipt item IDs must be unique")
        return self


class PurchaseCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=1000)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        normalized = value.strip()
        if len(normalized) < 3:
            raise ValueError("Cancellation reason must contain at least 3 characters")
        return normalized


class PurchaseItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    raw_material_id: int
    material_code: str
    material_name: str
    quantity: Decimal
    received_quantity: Decimal
    unit: MaterialUnit
    unit_cost: Decimal
    gst_rate: Decimal
    taxable_amount: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    total_amount: Decimal


class PurchaseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    purchase_number: str
    supplier_id: int
    supplier_code: str
    supplier_name: str
    supplier_state_code: str
    purchase_date: date
    expected_delivery_date: date | None
    received_date: date | None
    supplier_invoice_number: str | None
    status: PurchaseStatus
    payment_status: PurchasePaymentStatus
    taxable_amount: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    total_amount: Decimal
    notes: str | None
    created_by_id: int | None
    approved_by_id: int | None
    received_by_id: int | None
    submitted_at: datetime | None
    approved_at: datetime | None
    cancelled_at: datetime | None
    cancellation_reason: str | None
    created_at: datetime
    updated_at: datetime
    items: list[PurchaseItemResponse]


class PurchaseTaxConfigResponse(BaseModel):
    default_gst_rate: Decimal
    gst_recoverable: bool
    factory_state_code: str
    valuation_policy: str


class PurchasePageResponse(PageResponse[PurchaseResponse]):
    pass


class StockItemResponse(BaseModel):
    item_type: str
    item_id: int
    code: str
    name: str
    category: str | None
    unit: str
    current_quantity: Decimal
    minimum_quantity: Decimal
    average_unit_cost: Decimal
    stock_value: Decimal
    is_low_stock: bool


class StockSummaryResponse(BaseModel):
    raw_material_count: int
    raw_material_low_stock_count: int
    finished_product_count: int
    finished_product_low_stock_count: int
    total_inventory_value: Decimal
    as_of: date | None


class StockLedgerResponse(BaseModel):
    id: int
    item_type: str
    item_id: int
    item_code: str
    item_name: str
    movement_type: str
    quantity_in: Decimal
    quantity_out: Decimal
    unit: str
    unit_rate: Decimal | None
    total_value: Decimal | None
    source_type: str
    source_id: int | None
    transaction_date: datetime
    created_at: datetime
    created_by_id: int | None
    reference_number: str | None
    source_reference: str
    notes: str | None


class StockLedgerPageResponse(PageResponse[StockLedgerResponse]):
    pass


class LowStockResponse(BaseModel):
    raw_materials: list[StockItemResponse]
    finished_products: list[StockItemResponse]
    as_of: date | None


class StockReportPageResponse(PageResponse[StockItemResponse]):
    pass
