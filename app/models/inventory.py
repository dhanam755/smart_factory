from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


class PurchaseStatus(str, Enum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    APPROVED = "APPROVED"
    PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
    RECEIVED = "RECEIVED"
    CANCELLED = "CANCELLED"


class PurchasePaymentStatus(str, Enum):
    UNPAID = "UNPAID"
    PARTIALLY_PAID = "PARTIALLY_PAID"
    PAID = "PAID"


class StockMovementType(str, Enum):
    OPENING_STOCK = "OPENING_STOCK"
    PURCHASE_RECEIPT = "PURCHASE_RECEIPT"
    PRODUCTION_ISSUE = "PRODUCTION_ISSUE"
    PRODUCTION_OUTPUT = "PRODUCTION_OUTPUT"
    SALES_DISPATCH = "SALES_DISPATCH"
    SALES_RETURN = "SALES_RETURN"
    PURCHASE_RETURN = "PURCHASE_RETURN"
    STOCK_ADJUSTMENT = "STOCK_ADJUSTMENT"


class BOMStatus(str, Enum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"


class ProductionRunStatus(str, Enum):
    PLANNED = "planned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class BillOfMaterial(TimestampMixin, Base):
    __tablename__ = "bom"
    __table_args__ = (
        UniqueConstraint("product_id", "version", name="uq_bom_product_version"),
        CheckConstraint("version > 0", name="positive_version"),
        CheckConstraint("batch_size > 0", name="positive_batch_size"),
        CheckConstraint("output_quantity > 0", name="positive_output_quantity"),
        CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'INACTIVE')", name="valid_status"
        ),
        Index(
            "uq_bom_active_product",
            "product_id",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
            sqlite_where=text("status = 'ACTIVE'"),
        ),
        Index("ix_bom_status_effective_from", "status", "effective_from"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    bom_code: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(nullable=False)
    batch_size: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    output_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(24), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="DRAFT", server_default="DRAFT"
    )
    is_active: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    notes: Mapped[str | None] = mapped_column(Text)

    product: Mapped["Product"] = relationship(back_populates="boms")
    items: Mapped[list["BOMItem"]] = relationship(back_populates="bom")
    production_runs: Mapped[list["ProductionRun"]] = relationship(back_populates="bom")
    created_by: Mapped["User | None"] = relationship()


class BOMItem(Base):
    __tablename__ = "bom_items"
    __table_args__ = (
        UniqueConstraint("bom_id", "raw_material_id", name="uq_bom_item_material"),
        CheckConstraint("quantity > 0", name="positive_quantity"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    bom_id: Mapped[int] = mapped_column(
        ForeignKey("bom.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    raw_material_id: Mapped[int] = mapped_column(
        ForeignKey("raw_materials.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(24), nullable=False)

    bom: Mapped["BillOfMaterial"] = relationship(back_populates="items")
    raw_material: Mapped["RawMaterial"] = relationship(back_populates="bom_items")


class Purchase(TimestampMixin, Base):
    __tablename__ = "purchases"
    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'SUBMITTED', 'APPROVED', "
            "'PARTIALLY_RECEIVED', 'RECEIVED', 'CANCELLED')",
            name="valid_status",
        ),
        CheckConstraint(
            "payment_status IN ('UNPAID', 'PARTIALLY_PAID', 'PAID')",
            name="valid_payment_status",
        ),
        CheckConstraint("taxable_amount >= 0", name="nonnegative_taxable_amount"),
        CheckConstraint("cgst_amount >= 0", name="nonnegative_cgst_amount"),
        CheckConstraint("sgst_amount >= 0", name="nonnegative_sgst_amount"),
        CheckConstraint("igst_amount >= 0", name="nonnegative_igst_amount"),
        CheckConstraint("total_amount >= 0", name="nonnegative_total_amount"),
        CheckConstraint(
            "received_date IS NULL OR status IN "
            "('PARTIALLY_RECEIVED', 'RECEIVED')",
            name="received_date_matches_status",
        ),
        Index("ix_purchases_purchase_date", "purchase_date"),
        Index("ix_purchases_status_date", "status", "purchase_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    purchase_number: Mapped[str] = mapped_column(
        String(50), unique=True, nullable=False
    )
    supplier_id: Mapped[int] = mapped_column(
        ForeignKey("suppliers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    purchase_date: Mapped[date] = mapped_column(Date, nullable=False)
    supplier_invoice_number: Mapped[str | None] = mapped_column(String(80))
    expected_delivery_date: Mapped[date | None] = mapped_column(Date)
    received_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default=PurchaseStatus.DRAFT.value,
        server_default=PurchaseStatus.DRAFT.value,
    )
    payment_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=PurchasePaymentStatus.UNPAID.value,
        server_default=PurchasePaymentStatus.UNPAID.value,
    )
    taxable_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    cgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    sgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    igst_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    approved_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    received_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_reason: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)

    supplier: Mapped["Supplier"] = relationship(back_populates="purchases")
    items: Mapped[list["PurchaseItem"]] = relationship(back_populates="purchase")
    receipts: Mapped[list["PurchaseReceipt"]] = relationship(
        back_populates="purchase"
    )
    created_by: Mapped["User | None"] = relationship(foreign_keys=[created_by_id])
    approved_by: Mapped["User | None"] = relationship(foreign_keys=[approved_by_id])
    received_by: Mapped["User | None"] = relationship(foreign_keys=[received_by_id])


class PurchaseItem(Base):
    __tablename__ = "purchase_items"
    __table_args__ = (
        UniqueConstraint(
            "purchase_id", "raw_material_id", name="uq_purchase_item_material"
        ),
        CheckConstraint("quantity > 0", name="positive_quantity"),
        CheckConstraint("unit_cost >= 0", name="nonnegative_unit_cost"),
        CheckConstraint("gst_rate >= 0 AND gst_rate <= 100", name="valid_gst_rate"),
        CheckConstraint(
            "received_quantity >= 0 AND received_quantity <= quantity",
            name="received_within_ordered_quantity",
        ),
        CheckConstraint("taxable_amount >= 0", name="nonnegative_taxable_amount"),
        CheckConstraint("cgst_amount >= 0", name="nonnegative_cgst_amount"),
        CheckConstraint("sgst_amount >= 0", name="nonnegative_sgst_amount"),
        CheckConstraint("igst_amount >= 0", name="nonnegative_igst_amount"),
        CheckConstraint("total_amount >= 0", name="nonnegative_total_amount"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    purchase_id: Mapped[int] = mapped_column(
        ForeignKey("purchases.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    raw_material_id: Mapped[int] = mapped_column(
        ForeignKey("raw_materials.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    received_quantity: Mapped[Decimal] = mapped_column(
        Numeric(14, 3), nullable=False, default=Decimal("0"), server_default="0"
    )
    unit: Mapped[str] = mapped_column(String(24), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    gst_rate: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    taxable_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    cgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    sgst_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    igst_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )

    purchase: Mapped["Purchase"] = relationship(back_populates="items")
    raw_material: Mapped["RawMaterial"] = relationship(back_populates="purchase_items")


class PurchaseReceipt(Base):
    __tablename__ = "purchase_receipts"
    __table_args__ = (
        UniqueConstraint(
            "purchase_id", "idempotency_key", name="uq_receipt_purchase_key"
        ),
        CheckConstraint("length(idempotency_key) BETWEEN 1 AND 80", name="valid_key"),
        Index("ix_purchase_receipts_received_at", "received_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    purchase_id: Mapped[int] = mapped_column(
        ForeignKey("purchases.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(80), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    receipt_date: Mapped[date] = mapped_column(Date, nullable=False)
    received_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )

    purchase: Mapped[Purchase] = relationship(back_populates="receipts")
    received_by: Mapped["User | None"] = relationship()


class ProductionRun(TimestampMixin, Base):
    __tablename__ = "production_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('planned', 'in_progress', 'completed', 'cancelled')",
            name="valid_status",
        ),
        CheckConstraint("planned_output_quantity > 0", name="positive_planned_output"),
        CheckConstraint("good_output_quantity >= 0", name="nonnegative_good_output"),
        CheckConstraint(
            "rejected_output_quantity >= 0", name="nonnegative_rejected_output"
        ),
        CheckConstraint("material_cost >= 0", name="nonnegative_material_cost"),
        CheckConstraint("labour_cost >= 0", name="nonnegative_labour_cost"),
        CheckConstraint("utilities_cost >= 0", name="nonnegative_utilities_cost"),
        CheckConstraint(
            "total_production_cost >= 0", name="nonnegative_total_production_cost"
        ),
        CheckConstraint(
            "cost_per_good_unit IS NULL OR cost_per_good_unit >= 0",
            name="nonnegative_cost_per_good_unit",
        ),
        CheckConstraint(
            "(status = 'completed' AND completed_at IS NOT NULL) OR "
            "(status <> 'completed' AND completed_at IS NULL)",
            name="completed_at_matches_status",
        ),
        Index("ix_production_runs_production_date", "production_date"),
        Index("ix_production_runs_status_date", "status", "production_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_number: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    bom_id: Mapped[int] = mapped_column(
        ForeignKey("bom.id", ondelete="RESTRICT"), nullable=False
    )
    production_date: Mapped[date] = mapped_column(Date, nullable=False)
    planned_output_quantity: Mapped[Decimal] = mapped_column(
        Numeric(14, 3), nullable=False
    )
    good_output_quantity: Mapped[Decimal] = mapped_column(
        Numeric(14, 3), nullable=False, default=Decimal("0"), server_default="0"
    )
    rejected_output_quantity: Mapped[Decimal] = mapped_column(
        Numeric(14, 3), nullable=False, default=Decimal("0"), server_default="0"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="planned", server_default="planned"
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    completed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    material_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    labour_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    utilities_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    total_production_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    cost_per_good_unit: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    notes: Mapped[str | None] = mapped_column(Text)

    product: Mapped["Product"] = relationship(back_populates="production_runs")
    bom: Mapped["BillOfMaterial"] = relationship(back_populates="production_runs")
    created_by: Mapped["User | None"] = relationship(foreign_keys=[created_by_id])
    completed_by: Mapped["User | None"] = relationship(foreign_keys=[completed_by_id])
    material_consumptions: Mapped[list["ProductionRunMaterial"]] = relationship(
        back_populates="production_run"
    )


class ProductionRunMaterial(Base):
    __tablename__ = "production_run_materials"
    __table_args__ = (
        UniqueConstraint(
            "production_run_id", "raw_material_id", name="uq_run_material"
        ),
        CheckConstraint("planned_quantity >= 0", name="nonnegative_planned_quantity"),
        CheckConstraint("actual_quantity >= 0", name="nonnegative_actual_quantity"),
        CheckConstraint(
            "damaged_quantity >= 0 AND damaged_quantity <= actual_quantity",
            name="damaged_within_actual_quantity",
        ),
        CheckConstraint(
            "unit_cost IS NULL OR unit_cost >= 0", name="nonnegative_unit_cost"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    production_run_id: Mapped[int] = mapped_column(
        ForeignKey("production_runs.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    raw_material_id: Mapped[int] = mapped_column(
        ForeignKey("raw_materials.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    planned_quantity: Mapped[Decimal] = mapped_column(
        Numeric(14, 3), nullable=False
    )
    actual_quantity: Mapped[Decimal] = mapped_column(
        Numeric(14, 3), nullable=False, default=Decimal("0"), server_default="0"
    )
    damaged_quantity: Mapped[Decimal] = mapped_column(
        Numeric(14, 3), nullable=False, default=Decimal("0"), server_default="0"
    )
    unit: Mapped[str] = mapped_column(String(24), nullable=False)
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))

    production_run: Mapped["ProductionRun"] = relationship(
        back_populates="material_consumptions"
    )
    raw_material: Mapped["RawMaterial"] = relationship(
        back_populates="production_consumptions"
    )


class StockLedgerEntry(Base):
    __tablename__ = "stock_ledger"
    __table_args__ = (
        CheckConstraint(
            "(raw_material_id IS NOT NULL AND product_id IS NULL) OR "
            "(raw_material_id IS NULL AND product_id IS NOT NULL)",
            name="exactly_one_stock_item",
        ),
        CheckConstraint("quantity_delta <> 0", name="nonzero_quantity_delta"),
        CheckConstraint(
            "unit_cost IS NULL OR unit_cost >= 0", name="nonnegative_unit_cost"
        ),
        CheckConstraint(
            "length(source_reference) > 0", name="required_source_reference"
        ),
        CheckConstraint(
            "movement_type IN ('OPENING_STOCK', 'PURCHASE_RECEIPT', "
            "'PRODUCTION_ISSUE', 'PRODUCTION_OUTPUT', 'SALES_DISPATCH', "
            "'SALES_RETURN', 'PURCHASE_RETURN', 'STOCK_ADJUSTMENT')",
            name="valid_movement_type",
        ),
        Index("ix_stock_ledger_material_date", "raw_material_id", "movement_at"),
        Index("ix_stock_ledger_product_date", "product_id", "movement_at"),
        Index("ix_stock_ledger_source", "source_type", "source_reference"),
        UniqueConstraint(
            "source_type", "source_reference", name="uq_stock_source_reference"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    raw_material_id: Mapped[int | None] = mapped_column(
        ForeignKey("raw_materials.id", ondelete="RESTRICT")
    )
    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id", ondelete="RESTRICT")
    )
    movement_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    quantity_delta: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    value_delta: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    unit: Mapped[str] = mapped_column(String(24), nullable=False)
    movement_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_id: Mapped[int | None] = mapped_column(Integer)
    source_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    reference_number: Mapped[str | None] = mapped_column(String(80))
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    notes: Mapped[str | None] = mapped_column(Text)

    raw_material: Mapped["RawMaterial | None"] = relationship(
        back_populates="stock_entries"
    )
    product: Mapped["Product | None"] = relationship(back_populates="stock_entries")
    created_by: Mapped["User | None"] = relationship()
