from __future__ import annotations

from decimal import Decimal
from enum import Enum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin
from app.models.roles import UserRole


class CustomerType(str, Enum):
    RETAILER = "Retailer"
    DISTRIBUTOR = "Distributor"
    WHOLESALER = "Wholesaler"


class ProductUnit(str, Enum):
    PIECE = "piece"
    PACKET = "packet"
    KG = "kg"
    G = "g"
    LITRE = "litre"
    ML = "ml"


class MaterialUnit(str, Enum):
    KG = "kg"
    LITRE = "litre"
    PIECE = "piece"


class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ("
            + ", ".join(f"'{role.value}'" for role in UserRole)
            + ")",
            name="valid_role",
        ),
        CheckConstraint("token_version >= 0", name="nonnegative_token_version"),
        CheckConstraint(
            "NOT is_active OR (email IS NOT NULL AND password_hash IS NOT NULL "
            "AND length(password_hash) > 0)",
            name="active_user_has_credentials",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(254), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    email: Mapped[str | None] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    token_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    sales_orders: Mapped[list["SalesOrder"]] = relationship(
        back_populates="salesman"
    )
    audit_logs: Mapped[list["AuditLog"]] = relationship(back_populates="actor")
    recorded_overheads: Mapped[list["Overhead"]] = relationship(
        back_populates="recorded_by"
    )
    revoked_tokens: Mapped[list["AuthTokenRevocation"]] = relationship(
        back_populates="user"
    )


class Customer(TimestampMixin, Base):
    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint("length(state_code) = 2", name="state_code_length"),
        CheckConstraint(
            "customer_type IN ('Retailer', 'Distributor', 'Wholesaler')",
            name="valid_customer_type",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    gstin: Mapped[str | None] = mapped_column(String(15), unique=True)
    state_code: Mapped[str] = mapped_column(String(2), nullable=False)
    address: Mapped[str | None] = mapped_column(Text)
    shipping_address: Mapped[str | None] = mapped_column(Text)
    contact_person: Mapped[str | None] = mapped_column(String(160))
    phone: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(254))
    city: Mapped[str | None] = mapped_column(String(120))
    state: Mapped[str | None] = mapped_column(String(80))
    pincode: Mapped[str | None] = mapped_column(String(10))
    customer_type: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=CustomerType.RETAILER.value,
        server_default=CustomerType.RETAILER.value,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    sales_orders: Mapped[list["SalesOrder"]] = relationship(back_populates="customer")
    invoices: Mapped[list["Invoice"]] = relationship(back_populates="customer")
    payments: Mapped[list["Payment"]] = relationship(back_populates="customer")


class Product(TimestampMixin, Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("selling_price > 0", name="positive_selling_price"),
        CheckConstraint("gst_rate >= 0 AND gst_rate <= 100", name="valid_gst_rate"),
        CheckConstraint(
            "pack_size_g IS NULL OR pack_size_g > 0", name="positive_pack_size"
        ),
        CheckConstraint(
            "unit_of_measure IN ('piece', 'packet', 'kg', 'g', 'litre', 'ml')",
            name="valid_unit_of_measure",
        ),
        CheckConstraint(
            "min_stock_alert_quantity >= 0",
            name="nonnegative_min_stock_alert_quantity",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    product_code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(100))
    pack_size_g: Mapped[int | None] = mapped_column(Integer)
    unit_of_measure: Mapped[str] = mapped_column(
        String(24), nullable=False, default="piece", server_default="piece"
    )
    selling_price: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False
    )
    gst_rate: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    barcode: Mapped[str | None] = mapped_column(String(80), unique=True)
    min_stock_alert_quantity: Mapped[Decimal] = mapped_column(
        Numeric(14, 3), nullable=False, default=Decimal("0"), server_default="0"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    boms: Mapped[list["BillOfMaterial"]] = relationship(back_populates="product")
    sales_order_items: Mapped[list["SalesOrderItem"]] = relationship(
        back_populates="product"
    )
    invoice_items: Mapped[list["InvoiceItem"]] = relationship(back_populates="product")
    production_runs: Mapped[list["ProductionRun"]] = relationship(
        back_populates="product"
    )
    stock_entries: Mapped[list["StockLedgerEntry"]] = relationship(
        back_populates="product"
    )


class RawMaterial(TimestampMixin, Base):
    __tablename__ = "raw_materials"
    __table_args__ = (
        CheckConstraint("reorder_level >= 0", name="nonnegative_reorder_level"),
        CheckConstraint(
            "base_unit IN ('kg', 'litre', 'piece')",
            name="valid_base_unit",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    material_code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str | None] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    base_unit: Mapped[str] = mapped_column(String(24), nullable=False)
    reorder_level: Mapped[Decimal] = mapped_column(
        Numeric(14, 3), nullable=False, default=Decimal("0"), server_default="0"
    )
    preferred_supplier_id: Mapped[int | None] = mapped_column(
        ForeignKey("suppliers.id", ondelete="RESTRICT"), index=True
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    bom_items: Mapped[list["BOMItem"]] = relationship(back_populates="raw_material")
    purchase_items: Mapped[list["PurchaseItem"]] = relationship(
        back_populates="raw_material"
    )
    production_consumptions: Mapped[list["ProductionRunMaterial"]] = relationship(
        back_populates="raw_material"
    )
    stock_entries: Mapped[list["StockLedgerEntry"]] = relationship(
        back_populates="raw_material"
    )
    preferred_supplier: Mapped["Supplier | None"] = relationship(
        back_populates="preferred_for_materials"
    )


class Supplier(TimestampMixin, Base):
    __tablename__ = "suppliers"
    __table_args__ = (
        CheckConstraint("length(state_code) = 2", name="state_code_length"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    supplier_code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    gstin: Mapped[str | None] = mapped_column(String(15), unique=True)
    state_code: Mapped[str] = mapped_column(String(2), nullable=False)
    contact_person: Mapped[str | None] = mapped_column(String(160))
    phone: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(254))
    address: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(String(120))
    state: Mapped[str | None] = mapped_column(String(80))
    pincode: Mapped[str | None] = mapped_column(String(10))
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    purchases: Mapped[list["Purchase"]] = relationship(back_populates="supplier")
    preferred_for_materials: Mapped[list[RawMaterial]] = relationship(
        back_populates="preferred_supplier"
    )
