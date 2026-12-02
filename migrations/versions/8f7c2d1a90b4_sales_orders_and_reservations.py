"""add sales order snapshots, approval history, and reservations

Revision ID: 8f7c2d1a90b4
Revises: f2a6d9c81b34
Create Date: 2026-12-03 12:00:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "8f7c2d1a90b4"
down_revision: Union[str, None] = "f2a6d9c81b34"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ORDER_STATUSES = (
    "'DRAFT', 'SUBMITTED', 'UNDER_REVIEW', 'APPROVED', "
    "'REJECTED', 'PARTIALLY_FULFILLED', 'FULFILLED', 'CANCELLED'"
)


def upgrade() -> None:
    op.drop_constraint(op.f("ck_orders_valid_status"), "orders", type_="check")

    op.add_column(
        "orders",
        sa.Column("customer_state_code", sa.String(length=2), nullable=True),
    )
    op.add_column(
        "orders",
        sa.Column("customer_gstin", sa.String(length=15), nullable=True),
    )
    for column in (
        "taxable_amount",
        "cgst_amount",
        "sgst_amount",
        "igst_amount",
        "estimated_total",
    ):
        op.add_column(
            "orders",
            sa.Column(
                column,
                sa.Numeric(14, 2),
                nullable=False,
                server_default="0",
            ),
        )
    op.alter_column(
        "orders", "status", existing_type=sa.String(length=16), type_=sa.String(24)
    )

    op.add_column("order_items", sa.Column("unit", sa.String(24), nullable=True))
    for column in (
        "discount_amount",
        "taxable_amount",
        "cgst_amount",
        "sgst_amount",
        "igst_amount",
        "estimated_total",
    ):
        op.add_column(
            "order_items",
            sa.Column(
                column,
                sa.Numeric(14, 2),
                nullable=False,
                server_default="0",
            ),
        )

    op.execute(
        """
        UPDATE orders
        SET customer_state_code = customers.state_code,
            customer_gstin = customers.gstin
        FROM customers
        WHERE customers.id = orders.customer_id
        """
    )
    op.execute(
        """
        WITH line_values AS (
            SELECT
                order_items.id,
                products.unit_of_measure AS unit,
                orders.customer_state_code AS state_code,
                ROUND(order_items.quantity * order_items.unit_price, 2) AS taxable,
                ROUND(
                    ROUND(order_items.quantity * order_items.unit_price, 2)
                    * order_items.gst_rate / 100,
                    2
                ) AS tax
            FROM order_items
            JOIN products ON products.id = order_items.product_id
            JOIN orders ON orders.id = order_items.order_id
        )
        UPDATE order_items
        SET unit = line_values.unit,
            taxable_amount = line_values.taxable,
            cgst_amount = CASE
                WHEN line_values.state_code = '33'
                THEN ROUND(line_values.tax / 2, 2)
                ELSE 0
            END,
            sgst_amount = CASE
                WHEN line_values.state_code = '33'
                THEN line_values.tax - ROUND(line_values.tax / 2, 2)
                ELSE 0
            END,
            igst_amount = CASE
                WHEN line_values.state_code <> '33' THEN line_values.tax
                ELSE 0
            END,
            estimated_total = line_values.taxable + line_values.tax
        FROM line_values
        WHERE line_values.id = order_items.id
        """
    )
    op.execute(
        """
        UPDATE orders
        SET status = CASE LOWER(status)
            WHEN 'draft' THEN 'DRAFT'
            WHEN 'submitted' THEN 'SUBMITTED'
            WHEN 'approved' THEN 'APPROVED'
            WHEN 'invoiced' THEN 'APPROVED'
            WHEN 'rejected' THEN 'REJECTED'
            WHEN 'dispatched' THEN 'FULFILLED'
            WHEN 'cancelled' THEN 'CANCELLED'
            ELSE UPPER(status)
        END
        """
    )
    op.execute(
        """
        UPDATE orders
        SET taxable_amount = totals.taxable,
            cgst_amount = totals.cgst,
            sgst_amount = totals.sgst,
            igst_amount = totals.igst,
            estimated_total = totals.total
        FROM (
            SELECT
                order_id,
                COALESCE(SUM(taxable_amount), 0) AS taxable,
                COALESCE(SUM(cgst_amount), 0) AS cgst,
                COALESCE(SUM(sgst_amount), 0) AS sgst,
                COALESCE(SUM(igst_amount), 0) AS igst,
                COALESCE(SUM(estimated_total), 0) AS total
            FROM order_items
            GROUP BY order_id
        ) AS totals
        WHERE totals.order_id = orders.id
        """
    )
    op.alter_column("orders", "customer_state_code", nullable=False)
    op.alter_column("order_items", "unit", nullable=False)

    op.create_check_constraint(
        op.f("ck_orders_valid_status"), "orders", f"status IN ({ORDER_STATUSES})"
    )
    op.create_check_constraint(
        op.f("ck_orders_customer_state_code_length"),
        "orders",
        "length(customer_state_code) = 2",
    )
    for column in (
        "taxable_amount",
        "cgst_amount",
        "sgst_amount",
        "igst_amount",
        "estimated_total",
    ):
        op.create_check_constraint(
            op.f(f"ck_orders_nonnegative_{column}"),
            "orders",
            f"{column} >= 0",
        )
    for column in (
        "discount_amount",
        "taxable_amount",
        "cgst_amount",
        "sgst_amount",
        "igst_amount",
        "estimated_total",
    ):
        op.create_check_constraint(
            op.f(f"ck_order_items_nonnegative_{column}"),
            "order_items",
            f"{column} >= 0",
        )
    op.create_index(
        op.f("ix_orders_salesman_status_date"),
        "orders",
        ["salesman_id", "status", "order_date"],
    )

    op.create_table(
        "order_status_history",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("previous_status", sa.String(length=24), nullable=True),
        sa.Column("new_status", sa.String(length=24), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            f"new_status IN ({ORDER_STATUSES})",
            name=op.f("ck_order_status_history_valid_new_status"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_status_history")),
    )
    op.create_index(
        op.f("ix_order_status_history_order_id"),
        "order_status_history",
        ["order_id"],
    )
    op.create_index(
        op.f("ix_order_status_history_actor_id"),
        "order_status_history",
        ["actor_id"],
    )
    op.create_index(
        op.f("ix_order_status_history_order_changed"),
        "order_status_history",
        ["order_id", "changed_at"],
    )

    op.create_table(
        "order_reservations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("order_item_id", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=8), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 3), nullable=False),
        sa.Column("source_reference", sa.String(length=120), nullable=False),
        sa.Column("created_by_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "action IN ('RESERVE', 'RELEASE')",
            name=op.f("ck_order_reservations_valid_action"),
        ),
        sa.CheckConstraint(
            "quantity > 0", name=op.f("ck_order_reservations_positive_quantity")
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"], ["users.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["order_item_id"], ["order_items.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["product_id"], ["products.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_reservations")),
        sa.UniqueConstraint(
            "order_item_id",
            "action",
            name=op.f("uq_order_reservation_item_action"),
        ),
        sa.UniqueConstraint(
            "source_reference",
            name=op.f("uq_order_reservation_source"),
        ),
    )
    op.create_index(
        op.f("ix_order_reservations_order_id"),
        "order_reservations",
        ["order_id"],
    )
    op.create_index(
        op.f("ix_order_reservations_order_item_id"),
        "order_reservations",
        ["order_item_id"],
    )
    op.create_index(
        op.f("ix_order_reservations_product_id"),
        "order_reservations",
        ["product_id"],
    )
    op.create_index(
        op.f("ix_order_reservations_created_by_id"),
        "order_reservations",
        ["created_by_id"],
    )
    op.create_index(
        op.f("ix_order_reservations_product_created"),
        "order_reservations",
        ["product_id", "created_at"],
    )

    op.execute(
        """
        INSERT INTO order_status_history (
            order_id, previous_status, new_status, changed_at, reason
        )
        SELECT id, NULL, status, updated_at,
               'Existing status captured during Phase 8 migration'
        FROM orders
        """
    )
    op.execute(
        """
        INSERT INTO order_reservations (
            order_id, order_item_id, product_id, action, quantity,
            source_reference, created_at
        )
        SELECT
            orders.id,
            order_items.id,
            order_items.product_id,
            'RESERVE',
            order_items.quantity,
            'phase8-backfill:order-item:' || order_items.id,
            orders.updated_at
        FROM orders
        JOIN order_items ON order_items.order_id = orders.id
        WHERE orders.status = 'APPROVED'
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM order_reservations
            ) OR EXISTS (
                SELECT 1 FROM order_status_history WHERE actor_id IS NOT NULL
            ) OR EXISTS (
                SELECT 1 FROM orders
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade Phase 8 after orders or order activity exist; preserve snapshots, reservations, and history';
            END IF;
        END
        $$
        """
    )
    op.drop_index(
        op.f("ix_order_reservations_product_created"),
        table_name="order_reservations",
    )
    op.drop_index(
        op.f("ix_order_reservations_created_by_id"),
        table_name="order_reservations",
    )
    op.drop_index(
        op.f("ix_order_reservations_product_id"), table_name="order_reservations"
    )
    op.drop_index(
        op.f("ix_order_reservations_order_item_id"),
        table_name="order_reservations",
    )
    op.drop_index(
        op.f("ix_order_reservations_order_id"), table_name="order_reservations"
    )
    op.drop_table("order_reservations")
    op.drop_index(
        op.f("ix_order_status_history_order_changed"),
        table_name="order_status_history",
    )
    op.drop_index(
        op.f("ix_order_status_history_actor_id"),
        table_name="order_status_history",
    )
    op.drop_index(
        op.f("ix_order_status_history_order_id"),
        table_name="order_status_history",
    )
    op.drop_table("order_status_history")

    op.drop_index(op.f("ix_orders_salesman_status_date"), table_name="orders")
    for column in (
        "estimated_total",
        "igst_amount",
        "sgst_amount",
        "cgst_amount",
        "taxable_amount",
    ):
        op.drop_constraint(
            op.f(f"ck_orders_nonnegative_{column}"), "orders", type_="check"
        )
    op.drop_constraint(
        op.f("ck_orders_customer_state_code_length"), "orders", type_="check"
    )
    op.drop_constraint(op.f("ck_orders_valid_status"), "orders", type_="check")

    op.execute(
        """
        UPDATE orders
        SET status = CASE status
            WHEN 'DRAFT' THEN 'draft'
            WHEN 'SUBMITTED' THEN 'submitted'
            WHEN 'UNDER_REVIEW' THEN 'submitted'
            WHEN 'APPROVED' THEN 'approved'
            WHEN 'REJECTED' THEN 'rejected'
            WHEN 'PARTIALLY_FULFILLED' THEN 'dispatched'
            WHEN 'FULFILLED' THEN 'dispatched'
            WHEN 'CANCELLED' THEN 'cancelled'
            ELSE LOWER(status)
        END
        """
    )
    op.alter_column(
        "orders", "status", existing_type=sa.String(24), type_=sa.String(16)
    )
    op.create_check_constraint(
        op.f("ck_orders_valid_status"),
        "orders",
        "status IN ('draft', 'submitted', 'approved', 'rejected', "
        "'invoiced', 'dispatched', 'cancelled')",
    )

    for column in (
        "estimated_total",
        "igst_amount",
        "sgst_amount",
        "cgst_amount",
        "taxable_amount",
    ):
        op.drop_constraint(
            op.f(f"ck_order_items_nonnegative_{column}"),
            "order_items",
            type_="check",
        )
    op.drop_column("order_items", "estimated_total")
    op.drop_column("order_items", "igst_amount")
    op.drop_column("order_items", "sgst_amount")
    op.drop_column("order_items", "cgst_amount")
    op.drop_column("order_items", "taxable_amount")
    op.drop_column("order_items", "discount_amount")
    op.drop_column("order_items", "unit")

    op.drop_column("orders", "estimated_total")
    op.drop_column("orders", "igst_amount")
    op.drop_column("orders", "sgst_amount")
    op.drop_column("orders", "cgst_amount")
    op.drop_column("orders", "taxable_amount")
    op.drop_column("orders", "customer_gstin")
    op.drop_column("orders", "customer_state_code")
