"""add master data management fields

Revision ID: b70215c62e41
Revises: c4eb841557e1
Create Date: 2026-11-25 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b70215c62e41"
down_revision: Union[str, None] = "c4eb841557e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "customers",
        sa.Column("contact_person", sa.String(length=160), nullable=True),
    )
    op.add_column("customers", sa.Column("shipping_address", sa.Text(), nullable=True))
    op.add_column("customers", sa.Column("city", sa.String(length=120), nullable=True))
    op.add_column("customers", sa.Column("state", sa.String(length=80), nullable=True))
    op.add_column(
        "customers", sa.Column("pincode", sa.String(length=10), nullable=True)
    )
    op.add_column(
        "customers",
        sa.Column(
            "customer_type",
            sa.String(length=24),
            server_default="Retailer",
            nullable=False,
        ),
    )
    op.execute(
        """
        UPDATE customers
        SET customer_type = 'Distributor'
        WHERE customer_code = 'DISTRIBUTOR-B'
        """
    )
    op.execute(
        """
        UPDATE customers
        SET state = CASE state_code
            WHEN '33' THEN 'Tamil Nadu'
            WHEN '29' THEN 'Karnataka'
            ELSE state
        END
        WHERE state IS NULL
        """
    )
    op.create_check_constraint(
        op.f("ck_customers_valid_customer_type"),
        "customers",
        "customer_type IN ('Retailer', 'Distributor', 'Wholesaler')",
    )

    op.add_column("products", sa.Column("description", sa.Text(), nullable=True))
    op.add_column(
        "products", sa.Column("category", sa.String(length=100), nullable=True)
    )
    op.add_column(
        "products", sa.Column("barcode", sa.String(length=80), nullable=True)
    )
    op.add_column(
        "products",
        sa.Column(
            "min_stock_alert_quantity",
            sa.Numeric(precision=14, scale=3),
            server_default="0",
            nullable=False,
        ),
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM products WHERE selling_price <= 0) THEN
                RAISE EXCEPTION
                    'Cannot require positive product prices while nonpositive prices exist';
            END IF;
        END
        $$
        """
    )
    op.drop_constraint(
        op.f("ck_products_nonnegative_selling_price"),
        "products",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_products_positive_selling_price"),
        "products",
        "selling_price > 0",
    )
    op.create_check_constraint(
        op.f("ck_products_valid_unit_of_measure"),
        "products",
        "unit_of_measure IN ('piece', 'packet', 'kg', 'g', 'litre', 'ml')",
    )
    op.create_check_constraint(
        op.f("ck_products_nonnegative_min_stock_alert_quantity"),
        "products",
        "min_stock_alert_quantity >= 0",
    )
    op.create_unique_constraint(
        op.f("uq_products_barcode"),
        "products",
        ["barcode"],
    )
    op.execute(
        """
        UPDATE products
        SET category = 'Snacks'
        WHERE product_code = 'MURUKKU-200G' AND category IS NULL
        """
    )

    op.add_column(
        "raw_materials", sa.Column("category", sa.String(length=100), nullable=True)
    )
    op.add_column("raw_materials", sa.Column("description", sa.Text(), nullable=True))
    op.add_column(
        "raw_materials",
        sa.Column("preferred_supplier_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_raw_materials_preferred_supplier_id_suppliers"),
        "raw_materials",
        "suppliers",
        ["preferred_supplier_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        op.f("ix_raw_materials_preferred_supplier_id"),
        "raw_materials",
        ["preferred_supplier_id"],
        unique=False,
    )
    op.create_check_constraint(
        op.f("ck_raw_materials_valid_base_unit"),
        "raw_materials",
        "base_unit IN ('kg', 'litre', 'piece')",
    )
    op.execute(
        """
        UPDATE raw_materials
        SET category = CASE
            WHEN material_code IN ('POUCH-200G', 'CARTON') THEN 'Packaging'
            ELSE 'Ingredient'
        END
        WHERE category IS NULL
        """
    )

    op.add_column(
        "suppliers", sa.Column("contact_person", sa.String(length=160), nullable=True)
    )
    op.add_column("suppliers", sa.Column("city", sa.String(length=120), nullable=True))
    op.add_column("suppliers", sa.Column("state", sa.String(length=80), nullable=True))
    op.add_column(
        "suppliers", sa.Column("pincode", sa.String(length=10), nullable=True)
    )
    op.execute(
        """
        UPDATE suppliers
        SET state = CASE state_code
            WHEN '33' THEN 'Tamil Nadu'
            WHEN '29' THEN 'Karnataka'
            ELSE state
        END
        WHERE state IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("suppliers", "pincode")
    op.drop_column("suppliers", "state")
    op.drop_column("suppliers", "city")
    op.drop_column("suppliers", "contact_person")

    op.drop_constraint(
        op.f("ck_raw_materials_valid_base_unit"),
        "raw_materials",
        type_="check",
    )
    op.drop_index(
        op.f("ix_raw_materials_preferred_supplier_id"),
        table_name="raw_materials",
    )
    op.drop_constraint(
        op.f("fk_raw_materials_preferred_supplier_id_suppliers"),
        "raw_materials",
        type_="foreignkey",
    )
    op.drop_column("raw_materials", "preferred_supplier_id")
    op.drop_column("raw_materials", "description")
    op.drop_column("raw_materials", "category")

    op.drop_constraint(
        op.f("uq_products_barcode"),
        "products",
        type_="unique",
    )
    op.drop_constraint(
        op.f("ck_products_nonnegative_min_stock_alert_quantity"),
        "products",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_products_valid_unit_of_measure"),
        "products",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_products_positive_selling_price"),
        "products",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_products_nonnegative_selling_price"),
        "products",
        "selling_price >= 0",
    )
    op.drop_column("products", "min_stock_alert_quantity")
    op.drop_column("products", "barcode")
    op.drop_column("products", "category")
    op.drop_column("products", "description")

    op.drop_constraint(
        op.f("ck_customers_valid_customer_type"),
        "customers",
        type_="check",
    )
    op.drop_column("customers", "customer_type")
    op.drop_column("customers", "pincode")
    op.drop_column("customers", "state")
    op.drop_column("customers", "city")
    op.drop_column("customers", "shipping_address")
    op.drop_column("customers", "contact_person")
