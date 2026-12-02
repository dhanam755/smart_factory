from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import SalesOrderStatus
from app.schemas.master_data import PageResponse


class SalesOrderItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0, max_digits=14, decimal_places=3)
    discount_amount: Decimal = Field(
        default=Decimal("0"), ge=0, max_digits=14, decimal_places=2
    )


class SalesOrderCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: int = Field(gt=0)
    order_date: date = Field(default_factory=date.today)
    requested_delivery_date: date | None = None
    notes: str | None = Field(default=None, max_length=2000)
    items: list[SalesOrderItemInput] = Field(min_length=1, max_length=100)

    @field_validator("notes")
    @classmethod
    def trim_notes(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_order(self) -> "SalesOrderCreateRequest":
        if (
            self.requested_delivery_date is not None
            and self.requested_delivery_date < self.order_date
        ):
            raise ValueError("Requested delivery date cannot precede order date")
        product_ids = [item.product_id for item in self.items]
        if len(product_ids) != len(set(product_ids)):
            raise ValueError("Each product may appear only once per order")
        return self


class SalesOrderUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: int | None = Field(default=None, gt=0)
    order_date: date | None = None
    requested_delivery_date: date | None = None
    notes: str | None = Field(default=None, max_length=2000)
    items: list[SalesOrderItemInput] | None = Field(
        default=None, min_length=1, max_length=100
    )

    @field_validator("notes")
    @classmethod
    def trim_notes(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_patch(self) -> "SalesOrderUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update")
        for field_name in (
            "customer_id",
            "order_date",
            "requested_delivery_date",
        ):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name.replace('_', ' ').capitalize()} cannot be null")
        if self.items is not None:
            product_ids = [item.product_id for item in self.items]
            if len(product_ids) != len(set(product_ids)):
                raise ValueError("Each product may appear only once per order")
        if "customer_id" in self.model_fields_set and self.items is None:
            raise ValueError("Customer changes must include the order items")
        return self


class SalesOrderReasonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=1000)

    @field_validator("reason")
    @classmethod
    def trim_reason(cls, value: str) -> str:
        normalized = value.strip()
        if len(normalized) < 3:
            raise ValueError("Reason must contain at least 3 characters")
        return normalized


class SalesOrderItemResponse(BaseModel):
    id: int
    product_id: int
    product_code: str
    product_name: str
    quantity: Decimal
    unit: str
    unit_price: Decimal
    discount_amount: Decimal
    gst_rate: Decimal
    taxable_amount: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    estimated_total: Decimal


class SalesOrderResponse(BaseModel):
    id: int
    order_number: str
    customer_id: int
    customer_name: str
    customer_state_code: str
    customer_gstin: str | None
    salesman_id: int
    salesman_name: str
    order_date: date
    requested_delivery_date: date | None
    status: SalesOrderStatus
    notes: str | None
    rejection_reason: str | None
    taxable_amount: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    estimated_total: Decimal
    created_at: datetime
    updated_at: datetime
    items: list[SalesOrderItemResponse]


class SalesOrderStatusHistoryResponse(BaseModel):
    id: int
    previous_status: SalesOrderStatus | None
    new_status: SalesOrderStatus
    actor_id: int | None
    actor_name: str | None
    reason: str | None
    changed_at: datetime


class StockAvailabilityResponse(BaseModel):
    product_id: int
    product_code: str
    product_name: str
    unit: str
    physical_stock: Decimal
    reserved_stock: Decimal
    available_stock: Decimal
    requested_quantity: Decimal | None = None
    shortage: Decimal = Decimal("0")


SalesOrderPage = PageResponse[SalesOrderResponse]
