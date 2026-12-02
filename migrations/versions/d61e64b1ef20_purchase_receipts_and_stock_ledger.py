"""purchase receipts, workflow and immutable inventory ledger

Revision ID: d61e64b1ef20
Revises: b70215c62e41
Create Date: 2026-11-25 08:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d61e64b1ef20"
down_revision: Union[str, None] = "b70215c62e41"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "purchases",
        sa.Column("expected_delivery_date", sa.Date(), nullable=True),
    )
    op.add_column(
        "purchases",
        sa.Column("received_date", sa.Date(), nullable=True),
    )
    op.add_column(
        "purchases",
        sa.Column(
            "payment_status",
            sa.String(length=24),
            server_default="UNPAID",
            nullable=False,
        ),
    )
    for column in ("taxable_amount", "cgst_amount", "sgst_amount", "igst_amount", "total_amount"):
        op.add_column(
            "purchases",
            sa.Column(
                column,
                sa.Numeric(precision=14, scale=2),
                server_default="0",
                nullable=False,
            ),
        )
    for column in ("created_by_id", "approved_by_id", "received_by_id"):
        op.add_column(
            "purchases",
            sa.Column(
                column,
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="RESTRICT"),
                nullable=True,
            ),
        )
        op.create_index(op.f(f"ix_purchases_{column}"), "purchases", [column])
    op.add_column(
        "purchases",
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "purchases",
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "purchases",
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "purchases",
        sa.Column("cancellation_reason", sa.Text(), nullable=True),
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM purchases WHERE lower(status) = 'received'
            ) THEN
                RAISE EXCEPTION
                    'Legacy received purchases need stock-ledger reconciliation before Phase 6 migration';
            END IF;
        END
        $$
        """
    )
    op.drop_constraint(
        op.f("ck_purchases_valid_status"), "purchases", type_="check"
    )
    op.execute(
        """
        UPDATE purchases
        SET status = CASE status
            WHEN 'draft' THEN 'DRAFT'
            WHEN 'cancelled' THEN 'CANCELLED'
            ELSE status
        END
        """
    )
    op.alter_column(
        "purchases", "status", existing_type=sa.String(length=16), type_=sa.String(24)
    )
    op.create_check_constraint(
        op.f("ck_purchases_valid_status"),
        "purchases",
        "status IN ('DRAFT', 'SUBMITTED', 'APPROVED', "
        "'PARTIALLY_RECEIVED', 'RECEIVED', 'CANCELLED')",
    )
    op.create_check_constraint(
        op.f("ck_purchases_valid_payment_status"),
        "purchases",
        "payment_status IN ('UNPAID', 'PARTIALLY_PAID', 'PAID')",
    )
    for constraint_name, expression in (
        ("nonnegative_taxable_amount", "taxable_amount >= 0"),
        ("nonnegative_cgst_amount", "cgst_amount >= 0"),
        ("nonnegative_sgst_amount", "sgst_amount >= 0"),
        ("nonnegative_igst_amount", "igst_amount >= 0"),
        ("nonnegative_total_amount", "total_amount >= 0"),
        (
            "received_date_matches_status",
            "received_date IS NULL OR status IN "
            "('PARTIALLY_RECEIVED', 'RECEIVED')",
        ),
    ):
        op.create_check_constraint(
            op.f(f"ck_purchases_{constraint_name}"),
            "purchases",
            expression,
        )
    op.create_index(
        op.f("ix_purchases_status_date"),
        "purchases",
        ["status", "purchase_date"],
    )

    op.add_column(
        "purchase_items",
        sa.Column(
            "received_quantity",
            sa.Numeric(precision=14, scale=3),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "purchase_items", sa.Column("unit", sa.String(length=24), nullable=True)
    )
    for column in ("taxable_amount", "cgst_amount", "sgst_amount", "igst_amount", "total_amount"):
        op.add_column(
            "purchase_items",
            sa.Column(
                column,
                sa.Numeric(precision=14, scale=2),
                server_default="0",
                nullable=False,
            ),
        )
    op.execute(
        """
        UPDATE purchase_items
        SET unit = raw_materials.base_unit
        FROM raw_materials
        WHERE purchase_items.raw_material_id = raw_materials.id
        """
    )
    op.alter_column("purchase_items", "unit", nullable=False)
    op.execute(
        """
        UPDATE purchase_items
        SET taxable_amount = ROUND(quantity * unit_cost, 2)
        """
    )
    op.execute(
        """
        UPDATE purchase_items
        SET cgst_amount = CASE
                WHEN suppliers.state_code = '33'
                THEN ROUND(ROUND(quantity * unit_cost, 2) * gst_rate / 200, 2)
                ELSE 0
            END,
            sgst_amount = CASE
                WHEN suppliers.state_code = '33'
                THEN ROUND(quantity * unit_cost, 2) * gst_rate / 100
                     - ROUND(ROUND(quantity * unit_cost, 2) * gst_rate / 200, 2)
                ELSE 0
            END,
            igst_amount = CASE
                WHEN suppliers.state_code <> '33'
                THEN ROUND(ROUND(quantity * unit_cost, 2) * gst_rate / 100, 2)
                ELSE 0
            END
        FROM purchases
        JOIN suppliers ON suppliers.id = purchases.supplier_id
        WHERE purchases.id = purchase_items.purchase_id
        """
    )
    op.execute(
        """
        UPDATE purchase_items
        SET total_amount = taxable_amount + cgst_amount + sgst_amount + igst_amount
        """
    )
    op.execute(
        """
        UPDATE purchases
        SET taxable_amount = totals.taxable,
            cgst_amount = totals.cgst,
            sgst_amount = totals.sgst,
            igst_amount = totals.igst,
            total_amount = totals.grand_total
        FROM (
            SELECT purchase_id,
                   SUM(taxable_amount) AS taxable,
                   SUM(cgst_amount) AS cgst,
                   SUM(sgst_amount) AS sgst,
                   SUM(igst_amount) AS igst,
                   SUM(total_amount) AS grand_total
            FROM purchase_items
            GROUP BY purchase_id
        ) AS totals
        WHERE purchases.id = totals.purchase_id
        """
    )
    op.create_check_constraint(
        op.f("ck_purchase_items_received_within_ordered_quantity"),
        "purchase_items",
        "received_quantity >= 0 AND received_quantity <= quantity",
    )
    for constraint_name, expression in (
        ("nonnegative_taxable_amount", "taxable_amount >= 0"),
        ("nonnegative_cgst_amount", "cgst_amount >= 0"),
        ("nonnegative_sgst_amount", "sgst_amount >= 0"),
        ("nonnegative_igst_amount", "igst_amount >= 0"),
        ("nonnegative_total_amount", "total_amount >= 0"),
    ):
        op.create_check_constraint(
            op.f(f"ck_purchase_items_{constraint_name}"),
            "purchase_items",
            expression,
        )
    op.create_unique_constraint(
        "uq_purchase_item_material",
        "purchase_items",
        ["purchase_id", "raw_material_id"],
    )

    op.create_table(
        "purchase_receipts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("purchase_id", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=80), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("receipt_date", sa.Date(), nullable=False),
        sa.Column("received_by_id", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "length(idempotency_key) BETWEEN 1 AND 80",
            name=op.f("ck_purchase_receipts_valid_key"),
        ),
        sa.ForeignKeyConstraint(
            ["purchase_id"], ["purchases.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["received_by_id"], ["users.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_purchase_receipts")),
        sa.UniqueConstraint(
            "purchase_id",
            "idempotency_key",
            name="uq_receipt_purchase_key",
        ),
    )
    op.create_index(
        op.f("ix_purchase_receipts_purchase_id"),
        "purchase_receipts",
        ["purchase_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_purchase_receipts_received_by_id"),
        "purchase_receipts",
        ["received_by_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_purchase_receipts_received_at"),
        "purchase_receipts",
        ["received_at"],
        unique=False,
    )

    op.add_column(
        "stock_ledger",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.add_column(
        "stock_ledger", sa.Column("unit", sa.String(length=24), nullable=True)
    )
    op.add_column(
        "stock_ledger", sa.Column("movement_type", sa.String(length=32), nullable=True)
    )
    op.add_column(
        "stock_ledger", sa.Column("source_id", sa.Integer(), nullable=True)
    )
    op.add_column(
        "stock_ledger",
        sa.Column("reference_number", sa.String(length=80), nullable=True),
    )
    op.add_column(
        "stock_ledger",
        sa.Column(
            "created_by_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.create_index(
        op.f("ix_stock_ledger_created_by_id"),
        "stock_ledger",
        ["created_by_id"],
        unique=False,
    )
    op.execute(
        """
        UPDATE stock_ledger
        SET unit = raw_materials.base_unit
        FROM raw_materials
        WHERE stock_ledger.raw_material_id = raw_materials.id
        """
    )
    op.execute(
        """
        UPDATE stock_ledger
        SET unit = products.unit_of_measure
        FROM products
        WHERE stock_ledger.product_id = products.id
        """
    )
    op.execute(
        """
        UPDATE stock_ledger
        SET movement_type = CASE
            WHEN source_type = 'opening_balance' THEN 'OPENING_STOCK'
            ELSE 'STOCK_ADJUSTMENT'
        END
        """
    )
    op.alter_column("stock_ledger", "unit", nullable=False)
    op.alter_column("stock_ledger", "movement_type", nullable=False)
    op.create_check_constraint(
        op.f("ck_stock_ledger_valid_movement_type"),
        "stock_ledger",
        "movement_type IN ('OPENING_STOCK', 'PURCHASE_RECEIPT', "
        "'PRODUCTION_ISSUE', 'PRODUCTION_OUTPUT', 'SALES_DISPATCH', "
        "'SALES_RETURN', 'PURCHASE_RETURN', 'STOCK_ADJUSTMENT')",
    )
    op.create_unique_constraint(
        "uq_stock_source_reference",
        "stock_ledger",
        ["source_type", "source_reference"],
    )
    op.execute(
        """
        CREATE FUNCTION prevent_stock_ledger_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'stock_ledger is append-only; post a reversal or adjustment'
                USING ERRCODE = '55000';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER stock_ledger_append_only
        BEFORE UPDATE OR DELETE ON stock_ledger
        FOR EACH ROW EXECUTE FUNCTION prevent_stock_ledger_mutation()
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM purchase_receipts)
                OR EXISTS (
                    SELECT 1 FROM stock_ledger
                    WHERE source_type = 'purchase_receipt'
                ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade Phase 6 after purchase receipts have posted stock';
            END IF;
        END
        $$
        """
    )
    op.execute("DROP TRIGGER stock_ledger_append_only ON stock_ledger")
    op.execute("DROP FUNCTION prevent_stock_ledger_mutation()")
    op.drop_constraint(
        "uq_stock_source_reference", "stock_ledger", type_="unique"
    )
    op.drop_constraint(
        op.f("ck_stock_ledger_valid_movement_type"), "stock_ledger", type_="check"
    )
    op.drop_index(op.f("ix_stock_ledger_created_by_id"), table_name="stock_ledger")
    for column in (
        "created_by_id",
        "reference_number",
        "source_id",
        "movement_type",
        "unit",
        "created_at",
    ):
        op.drop_column("stock_ledger", column)

    op.drop_index(
        op.f("ix_purchase_receipts_received_at"), table_name="purchase_receipts"
    )
    op.drop_index(
        op.f("ix_purchase_receipts_received_by_id"), table_name="purchase_receipts"
    )
    op.drop_index(
        op.f("ix_purchase_receipts_purchase_id"), table_name="purchase_receipts"
    )
    op.drop_table("purchase_receipts")

    op.drop_constraint(
        "uq_purchase_item_material", "purchase_items", type_="unique"
    )
    for constraint_name in (
        "nonnegative_total_amount",
        "nonnegative_igst_amount",
        "nonnegative_sgst_amount",
        "nonnegative_cgst_amount",
        "nonnegative_taxable_amount",
        "received_within_ordered_quantity",
    ):
        op.drop_constraint(
            op.f(f"ck_purchase_items_{constraint_name}"),
            "purchase_items",
            type_="check",
        )
    for column in (
        "total_amount",
        "igst_amount",
        "sgst_amount",
        "cgst_amount",
        "taxable_amount",
        "unit",
        "received_quantity",
    ):
        op.drop_column("purchase_items", column)

    op.drop_index(op.f("ix_purchases_status_date"), table_name="purchases")
    for constraint_name in (
        "received_date_matches_status",
        "nonnegative_total_amount",
        "nonnegative_igst_amount",
        "nonnegative_sgst_amount",
        "nonnegative_cgst_amount",
        "nonnegative_taxable_amount",
        "valid_payment_status",
        "valid_status",
    ):
        op.drop_constraint(
            op.f(f"ck_purchases_{constraint_name}"), "purchases", type_="check"
        )
    op.create_check_constraint(
        op.f("ck_purchases_valid_status"),
        "purchases",
        "status IN ('draft', 'received', 'cancelled')",
    )
    op.alter_column(
        "purchases", "status", existing_type=sa.String(length=24), type_=sa.String(16)
    )
    op.execute(
        """
        UPDATE purchases
        SET status = CASE status
            WHEN 'DRAFT' THEN 'draft'
            WHEN 'CANCELLED' THEN 'cancelled'
            ELSE status
        END
        """
    )
    for column in (
        "cancellation_reason",
        "cancelled_at",
        "approved_at",
        "submitted_at",
        "received_by_id",
        "approved_by_id",
        "created_by_id",
        "total_amount",
        "igst_amount",
        "sgst_amount",
        "cgst_amount",
        "taxable_amount",
        "payment_status",
        "received_date",
        "expected_delivery_date",
    ):
        if column in {"created_by_id", "approved_by_id", "received_by_id"}:
            op.drop_index(op.f(f"ix_purchases_{column}"), table_name="purchases")
        op.drop_column("purchases", column)
