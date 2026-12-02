import re
from datetime import datetime
from decimal import Decimal
from typing import Generic, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from app.models import CustomerType, MaterialUnit, ProductUnit

FACTORY_STATE_CODE = "33"
_CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,39}$")
_GSTIN_PATTERN = re.compile(
    r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$"
)
_PINCODE_PATTERN = re.compile(r"^[0-9]{6}$")
_INDIAN_PHONE_PATTERN = re.compile(r"^[6-9][0-9]{9}$")

RecordT = TypeVar("RecordT")


class MasterDataSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def trim_strings(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip()
            return normalized or None
        return value


class PageResponse(BaseModel, Generic[RecordT]):
    items: list[RecordT]
    total: int
    page: int
    page_size: int
    pages: int


def _normalize_code(value: str) -> str:
    normalized = value.upper()
    if not _CODE_PATTERN.fullmatch(normalized):
        raise ValueError("Use letters, numbers, hyphens or underscores in the code")
    return normalized


def _normalize_gstin(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.upper()
    if not _GSTIN_PATTERN.fullmatch(normalized):
        raise ValueError("Enter a valid 15-character Indian GSTIN")
    return normalized


def _validate_gstin_state(gstin: str | None, state_code: str) -> None:
    if gstin and gstin[:2] != state_code:
        raise ValueError("GSTIN state code must match the selected state code")


def _normalize_phone(value: str | None) -> str | None:
    if value is None:
        return None
    compact = re.sub(r"[\s()-]", "", value)
    if compact.startswith("+91"):
        compact = compact[3:]
    elif compact.startswith("91") and len(compact) == 12:
        compact = compact[2:]
    if not _INDIAN_PHONE_PATTERN.fullmatch(compact):
        raise ValueError("Enter a valid 10-digit Indian mobile number")
    return f"+91{compact}"


def _normalize_pincode(value: str | None) -> str | None:
    if value is not None and not _PINCODE_PATTERN.fullmatch(value):
        raise ValueError("Pincode must contain exactly six digits")
    return value


def _normalize_state_code(value: str) -> str:
    if not re.fullmatch(r"[0-9]{2}", value):
        raise ValueError("State code must contain exactly two digits")
    return value


class CustomerCreateRequest(MasterDataSchema):
    name: str = Field(min_length=1, max_length=200)
    customer_code: str = Field(min_length=1, max_length=40)
    contact_person: str | None = Field(default=None, max_length=160)
    phone: str | None = Field(default=None, max_length=32)
    email: EmailStr | None = None
    billing_address: str | None = None
    shipping_address: str | None = None
    city: str | None = Field(default=None, max_length=120)
    state: str = Field(min_length=1, max_length=80)
    pincode: str | None = Field(default=None, max_length=10)
    gstin: str | None = Field(default=None, max_length=15)
    customer_type: CustomerType
    state_code: str = Field(pattern=r"^[0-9]{2}$")

    @field_validator("customer_code")
    @classmethod
    def validate_customer_code(cls, value: str) -> str:
        return _normalize_code(value)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str | None) -> str | None:
        return _normalize_phone(value)

    @field_validator("pincode")
    @classmethod
    def validate_pincode(cls, value: str | None) -> str | None:
        return _normalize_pincode(value)

    @field_validator("state_code")
    @classmethod
    def validate_state_code(cls, value: str) -> str:
        return _normalize_state_code(value)

    @field_validator("gstin")
    @classmethod
    def validate_gstin(cls, value: str | None) -> str | None:
        return _normalize_gstin(value)

    @model_validator(mode="after")
    def validate_gstin_state(self) -> "CustomerCreateRequest":
        _validate_gstin_state(self.gstin, self.state_code)
        return self


class CustomerUpdateRequest(MasterDataSchema):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    customer_code: str | None = Field(default=None, min_length=1, max_length=40)
    contact_person: str | None = Field(default=None, max_length=160)
    phone: str | None = Field(default=None, max_length=32)
    email: EmailStr | None = None
    billing_address: str | None = None
    shipping_address: str | None = None
    city: str | None = Field(default=None, max_length=120)
    state: str | None = Field(default=None, min_length=1, max_length=80)
    pincode: str | None = Field(default=None, max_length=10)
    gstin: str | None = Field(default=None, max_length=15)
    customer_type: CustomerType | None = None
    state_code: str | None = Field(default=None, pattern=r"^[0-9]{2}$")

    @field_validator("customer_code")
    @classmethod
    def validate_customer_code(cls, value: str | None) -> str | None:
        return _normalize_code(value) if value is not None else None

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str | None) -> str | None:
        return _normalize_phone(value)

    @field_validator("pincode")
    @classmethod
    def validate_pincode(cls, value: str | None) -> str | None:
        return _normalize_pincode(value)

    @field_validator("state_code")
    @classmethod
    def validate_state_code(cls, value: str | None) -> str | None:
        return _normalize_state_code(value) if value is not None else None

    @field_validator("gstin")
    @classmethod
    def validate_gstin(cls, value: str | None) -> str | None:
        return _normalize_gstin(value)

    @model_validator(mode="after")
    def validate_patch(self) -> "CustomerUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update")
        for field_name in (
            "name",
            "customer_code",
            "state",
            "customer_type",
            "state_code",
        ):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class CustomerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int
    name: str
    customer_code: str
    contact_person: str | None
    phone: str | None
    email: str | None
    billing_address: str | None = Field(validation_alias="address")
    shipping_address: str | None
    city: str | None
    state: str | None
    pincode: str | None
    gstin: str | None
    customer_type: CustomerType
    state_code: str
    is_active: bool
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def is_interstate(self) -> bool:
        return self.state_code != FACTORY_STATE_CODE


class ProductCreateRequest(MasterDataSchema):
    name: str = Field(min_length=1, max_length=200)
    product_code: str = Field(min_length=1, max_length=40)
    description: str | None = None
    category: str = Field(min_length=1, max_length=100)
    pack_size_g: int = Field(gt=0)
    unit_of_measure: ProductUnit
    selling_price: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    gst_rate: Decimal = Field(ge=0, le=100, max_digits=5, decimal_places=2)
    barcode: str | None = Field(default=None, max_length=80)
    minimum_stock_alert_quantity: Decimal = Field(
        default=Decimal("0"), ge=0, max_digits=14, decimal_places=3
    )

    @field_validator("product_code")
    @classmethod
    def validate_product_code(cls, value: str) -> str:
        return _normalize_code(value)


class ProductUpdateRequest(MasterDataSchema):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    product_code: str | None = Field(default=None, min_length=1, max_length=40)
    description: str | None = None
    category: str | None = Field(default=None, min_length=1, max_length=100)
    pack_size_g: int | None = Field(default=None, gt=0)
    unit_of_measure: ProductUnit | None = None
    selling_price: Decimal | None = Field(
        default=None, gt=0, max_digits=14, decimal_places=2
    )
    gst_rate: Decimal | None = Field(
        default=None, ge=0, le=100, max_digits=5, decimal_places=2
    )
    barcode: str | None = Field(default=None, max_length=80)
    minimum_stock_alert_quantity: Decimal | None = Field(
        default=None, ge=0, max_digits=14, decimal_places=3
    )

    @field_validator("product_code")
    @classmethod
    def validate_product_code(cls, value: str | None) -> str | None:
        return _normalize_code(value) if value is not None else None

    @model_validator(mode="after")
    def validate_patch(self) -> "ProductUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update")
        for field_name in (
            "name",
            "product_code",
            "category",
            "pack_size_g",
            "unit_of_measure",
            "selling_price",
            "gst_rate",
            "minimum_stock_alert_quantity",
        ):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int
    name: str
    product_code: str
    description: str | None
    category: str | None
    pack_size_g: int | None
    unit_of_measure: ProductUnit
    selling_price: Decimal
    gst_rate: Decimal
    barcode: str | None
    minimum_stock_alert_quantity: Decimal = Field(
        validation_alias="min_stock_alert_quantity"
    )
    is_active: bool
    created_at: datetime
    updated_at: datetime


class RawMaterialCreateRequest(MasterDataSchema):
    name: str = Field(min_length=1, max_length=200)
    material_code: str = Field(min_length=1, max_length=40)
    category: str = Field(min_length=1, max_length=100)
    base_unit: MaterialUnit
    description: str | None = None
    minimum_stock_alert_quantity: Decimal = Field(
        default=Decimal("0"), ge=0, max_digits=14, decimal_places=3
    )
    preferred_supplier_id: int | None = Field(default=None, gt=0)

    @field_validator("material_code")
    @classmethod
    def validate_material_code(cls, value: str) -> str:
        return _normalize_code(value)


class RawMaterialUpdateRequest(MasterDataSchema):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    material_code: str | None = Field(default=None, min_length=1, max_length=40)
    category: str | None = Field(default=None, min_length=1, max_length=100)
    base_unit: MaterialUnit | None = None
    description: str | None = None
    minimum_stock_alert_quantity: Decimal | None = Field(
        default=None, ge=0, max_digits=14, decimal_places=3
    )
    preferred_supplier_id: int | None = Field(default=None, gt=0)

    @field_validator("material_code")
    @classmethod
    def validate_material_code(cls, value: str | None) -> str | None:
        return _normalize_code(value) if value is not None else None

    @model_validator(mode="after")
    def validate_patch(self) -> "RawMaterialUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update")
        for field_name in (
            "name",
            "material_code",
            "category",
            "base_unit",
            "minimum_stock_alert_quantity",
        ):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class RawMaterialResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: int
    name: str
    material_code: str
    category: str | None
    base_unit: MaterialUnit
    description: str | None
    minimum_stock_alert_quantity: Decimal = Field(validation_alias="reorder_level")
    preferred_supplier_id: int | None
    current_stock: Decimal = Decimal("0")
    is_active: bool
    created_at: datetime
    updated_at: datetime


class SupplierCreateRequest(MasterDataSchema):
    name: str = Field(min_length=1, max_length=200)
    supplier_code: str = Field(min_length=1, max_length=40)
    contact_person: str | None = Field(default=None, max_length=160)
    phone: str | None = Field(default=None, max_length=32)
    email: EmailStr | None = None
    address: str | None = None
    city: str | None = Field(default=None, max_length=120)
    state: str = Field(min_length=1, max_length=80)
    pincode: str | None = Field(default=None, max_length=10)
    gstin: str | None = Field(default=None, max_length=15)
    state_code: str = Field(pattern=r"^[0-9]{2}$")

    @field_validator("supplier_code")
    @classmethod
    def validate_supplier_code(cls, value: str) -> str:
        return _normalize_code(value)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str | None) -> str | None:
        return _normalize_phone(value)

    @field_validator("pincode")
    @classmethod
    def validate_pincode(cls, value: str | None) -> str | None:
        return _normalize_pincode(value)

    @field_validator("state_code")
    @classmethod
    def validate_state_code(cls, value: str) -> str:
        return _normalize_state_code(value)

    @field_validator("gstin")
    @classmethod
    def validate_gstin(cls, value: str | None) -> str | None:
        return _normalize_gstin(value)

    @model_validator(mode="after")
    def validate_gstin_state(self) -> "SupplierCreateRequest":
        _validate_gstin_state(self.gstin, self.state_code)
        return self


class SupplierUpdateRequest(MasterDataSchema):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    supplier_code: str | None = Field(default=None, min_length=1, max_length=40)
    contact_person: str | None = Field(default=None, max_length=160)
    phone: str | None = Field(default=None, max_length=32)
    email: EmailStr | None = None
    address: str | None = None
    city: str | None = Field(default=None, max_length=120)
    state: str | None = Field(default=None, min_length=1, max_length=80)
    pincode: str | None = Field(default=None, max_length=10)
    gstin: str | None = Field(default=None, max_length=15)
    state_code: str | None = Field(default=None, pattern=r"^[0-9]{2}$")

    @field_validator("supplier_code")
    @classmethod
    def validate_supplier_code(cls, value: str | None) -> str | None:
        return _normalize_code(value) if value is not None else None

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str | None) -> str | None:
        return _normalize_phone(value)

    @field_validator("pincode")
    @classmethod
    def validate_pincode(cls, value: str | None) -> str | None:
        return _normalize_pincode(value)

    @field_validator("state_code")
    @classmethod
    def validate_state_code(cls, value: str | None) -> str | None:
        return _normalize_state_code(value) if value is not None else None

    @field_validator("gstin")
    @classmethod
    def validate_gstin(cls, value: str | None) -> str | None:
        return _normalize_gstin(value)

    @model_validator(mode="after")
    def validate_patch(self) -> "SupplierUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update")
        for field_name in ("name", "supplier_code", "state", "state_code"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class SupplierResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    supplier_code: str
    contact_person: str | None
    phone: str | None
    email: str | None
    address: str | None
    city: str | None
    state: str | None
    pincode: str | None
    gstin: str | None
    state_code: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class StatusUpdateRequest(MasterDataSchema):
    is_active: bool
