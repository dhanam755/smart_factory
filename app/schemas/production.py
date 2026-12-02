import re
from datetime import date, datetime
from decimal import Decimal
from typing import Generic, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.models import BOMStatus, MaterialUnit, ProductUnit, ProductionRunStatus

_CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,59}$")
RecordT = TypeVar("RecordT")


class PageResponse(BaseModel, Generic[RecordT]):
    items: list[RecordT]
    total: int
    page: int
    page_size: int
    pages: int


class BOMItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_material_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0, max_digits=14, decimal_places=3)
    unit: MaterialUnit


class BOMCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bom_code: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=200)
    product_id: int = Field(gt=0)
    version: int | None = Field(default=None, gt=0)
    batch_size: Decimal = Field(gt=0, max_digits=14, decimal_places=3)
    output_quantity: Decimal = Field(gt=0, max_digits=14, decimal_places=3)
    unit: ProductUnit
    effective_from: date
    notes: str | None = Field(default=None, max_length=2000)
    items: list[BOMItemInput] = Field(min_length=1, max_length=100)

    @field_validator("bom_code")
    @classmethod
    def normalize_bom_code(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not _CODE_PATTERN.fullmatch(normalized):
            raise ValueError("Use letters, numbers, hyphens or underscores in BOM code")
        return normalized

    @field_validator("name", "notes")
    @classmethod
    def trim_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_unique_materials(self) -> "BOMCreateRequest":
        material_ids = [item.raw_material_id for item in self.items]
        if len(material_ids) != len(set(material_ids)):
            raise ValueError("Each raw material may appear only once in a BOM")
        return self


class BOMUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bom_code: str | None = Field(default=None, min_length=1, max_length=60)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    batch_size: Decimal | None = Field(
        default=None, gt=0, max_digits=14, decimal_places=3
    )
    output_quantity: Decimal | None = Field(
        default=None, gt=0, max_digits=14, decimal_places=3
    )
    unit: ProductUnit | None = None
    effective_from: date | None = None
    notes: str | None = Field(default=None, max_length=2000)
    items: list[BOMItemInput] | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("bom_code")
    @classmethod
    def normalize_bom_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if not _CODE_PATTERN.fullmatch(normalized):
            raise ValueError("Use letters, numbers, hyphens or underscores in BOM code")
        return normalized

    @field_validator("name", "notes")
    @classmethod
    def trim_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_patch(self) -> "BOMUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update")
        if "items" in self.model_fields_set and self.items is None:
            raise ValueError("BOM items cannot be null")
        if self.items is not None:
            material_ids = [item.raw_material_id for item in self.items]
            if len(material_ids) != len(set(material_ids)):
                raise ValueError("Each raw material may appear only once in a BOM")
        for field_name in (
            "bom_code",
            "name",
            "batch_size",
            "output_quantity",
            "unit",
            "effective_from",
        ):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class BOMItemResponse(BaseModel):
    id: int
    raw_material_id: int
    material_code: str
    material_name: str
    quantity: Decimal
    unit: MaterialUnit


class BOMResponse(BaseModel):
    id: int
    bom_code: str
    name: str
    product_id: int
    product_code: str
    product_name: str
    version: int
    batch_size: Decimal
    output_quantity: Decimal
    unit: ProductUnit
    effective_from: date
    status: BOMStatus
    is_active: bool
    created_by_id: int | None
    created_at: datetime
    updated_at: datetime
    notes: str | None
    items: list[BOMItemResponse]


class ProductionRunCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bom_id: int = Field(gt=0)
    production_date: date
    planned_output_quantity: Decimal = Field(
        gt=0, max_digits=14, decimal_places=3
    )
    run_number: str | None = Field(default=None, min_length=1, max_length=50)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("run_number", "notes")
    @classmethod
    def trim_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


class ActualMaterialInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_material_id: int = Field(gt=0)
    actual_quantity: Decimal = Field(ge=0, max_digits=14, decimal_places=3)
    damaged_quantity: Decimal = Field(
        default=Decimal("0"), ge=0, max_digits=14, decimal_places=3
    )

    @model_validator(mode="after")
    def validate_damaged_quantity(self) -> "ActualMaterialInput":
        if self.damaged_quantity > self.actual_quantity:
            raise ValueError("Damaged quantity cannot exceed actual consumption")
        return self


class ProductionRunCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    good_output_quantity: Decimal = Field(
        gt=0, max_digits=14, decimal_places=3
    )
    rejected_output_quantity: Decimal = Field(
        default=Decimal("0"), ge=0, max_digits=14, decimal_places=3
    )
    labour_cost: Decimal = Field(
        default=Decimal("0"), ge=0, max_digits=14, decimal_places=2
    )
    utilities_cost: Decimal = Field(
        default=Decimal("0"), ge=0, max_digits=14, decimal_places=2
    )
    notes: str | None = Field(default=None, max_length=2000)
    materials: list[ActualMaterialInput] = Field(min_length=1, max_length=100)

    @field_validator("notes")
    @classmethod
    def trim_notes(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_unique_materials(self) -> "ProductionRunCompleteRequest":
        material_ids = [item.raw_material_id for item in self.materials]
        if len(material_ids) != len(set(material_ids)):
            raise ValueError("Each raw material may appear only once per production run")
        return self


class ProductionRunMaterialResponse(BaseModel):
    id: int
    raw_material_id: int
    material_code: str
    material_name: str
    planned_quantity: Decimal
    actual_quantity: Decimal
    damaged_quantity: Decimal
    unit: MaterialUnit
    unit_cost: Decimal | None
    total_cost: Decimal
    variance_quantity: Decimal


class ProductionRunResponse(BaseModel):
    id: int
    run_number: str
    bom_id: int
    bom_code: str
    bom_version: int
    product_id: int
    product_code: str
    product_name: str
    unit: ProductUnit
    production_date: date
    planned_output_quantity: Decimal
    good_output_quantity: Decimal
    rejected_output_quantity: Decimal
    yield_percentage: Decimal | None
    yield_variance_percentage: Decimal | None
    status: ProductionRunStatus
    started_at: datetime | None
    completed_at: datetime | None
    created_by_id: int | None
    completed_by_id: int | None
    material_cost: Decimal
    labour_cost: Decimal
    utilities_cost: Decimal
    total_production_cost: Decimal
    cost_per_good_unit: Decimal | None
    notes: str | None
    created_at: datetime
    updated_at: datetime
    materials: list[ProductionRunMaterialResponse]
