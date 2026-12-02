"""add BOM lifecycle and production costing fields

Revision ID: f2a6d9c81b34
Revises: d61e64b1ef20
Create Date: 2026-12-02 17:30:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f2a6d9c81b34"
down_revision: Union[str, None] = "d61e64b1ef20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("bom", sa.Column("bom_code", sa.String(length=60), nullable=True))
    op.add_column("bom", sa.Column("name", sa.String(length=200), nullable=True))
    op.add_column(
        "bom", sa.Column("batch_size", sa.Numeric(14, 3), nullable=True)
    )
    op.add_column("bom", sa.Column("unit", sa.String(length=24), nullable=True))
    op.add_column(
        "bom",
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="DRAFT",
            nullable=False,
        ),
    )
    op.add_column(
        "bom",
        sa.Column(
            "created_by_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.create_index(op.f("ix_bom_created_by_id"), "bom", ["created_by_id"])
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT product_id FROM bom
                WHERE is_active
                GROUP BY product_id
                HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION
                    'Multiple active BOM versions exist for a product; resolve them before Phase 7 migration';
            END IF;
        END
        $$
        """
    )
    op.execute(
        """
        UPDATE bom
        SET bom_code = 'BOM-' || products.product_code || '-V' || bom.version,
            name = products.name || ' BOM',
            batch_size = bom.output_quantity,
            unit = products.unit_of_measure,
            status = CASE WHEN bom.is_active THEN 'ACTIVE' ELSE 'INACTIVE' END
        FROM products
        WHERE products.id = bom.product_id
        """
    )
    op.alter_column("bom", "bom_code", nullable=False)
    op.alter_column("bom", "name", nullable=False)
    op.alter_column("bom", "batch_size", nullable=False)
    op.alter_column("bom", "unit", nullable=False)
    op.create_unique_constraint(op.f("uq_bom_bom_code"), "bom", ["bom_code"])
    op.create_check_constraint(
        op.f("ck_bom_positive_batch_size"), "bom", "batch_size > 0"
    )
    op.create_check_constraint(
        op.f("ck_bom_valid_status"),
        "bom",
        "status IN ('DRAFT', 'ACTIVE', 'INACTIVE')",
    )
    op.create_index(
        "uq_bom_active_product",
        "bom",
        ["product_id"],
        unique=True,
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )
    op.create_index(
        op.f("ix_bom_status_effective_from"),
        "bom",
        ["status", "effective_from"],
    )

    op.add_column(
        "production_runs",
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "production_runs",
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    for column in ("created_by_id", "completed_by_id"):
        op.add_column(
            "production_runs",
            sa.Column(
                column,
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="RESTRICT"),
                nullable=True,
            ),
        )
        op.create_index(
            op.f(f"ix_production_runs_{column}"), "production_runs", [column]
        )
    for column in (
        "material_cost",
        "labour_cost",
        "utilities_cost",
        "total_production_cost",
    ):
        op.add_column(
            "production_runs",
            sa.Column(
                column,
                sa.Numeric(14, 2),
                server_default="0",
                nullable=False,
            ),
        )
    op.add_column(
        "production_runs",
        sa.Column("cost_per_good_unit", sa.Numeric(14, 3), nullable=True),
    )
    op.execute(
        """
        UPDATE production_runs
        SET completed_at = updated_at
        WHERE status = 'completed' AND completed_at IS NULL
        """
    )
    for column, condition in (
        ("material_cost", "material_cost >= 0"),
        ("labour_cost", "labour_cost >= 0"),
        ("utilities_cost", "utilities_cost >= 0"),
        ("total_production_cost", "total_production_cost >= 0"),
        (
            "cost_per_good_unit",
            "cost_per_good_unit IS NULL OR cost_per_good_unit >= 0",
        ),
        (
            "completed_at_matches_status",
            "(status = 'completed' AND completed_at IS NOT NULL) OR "
            "(status <> 'completed' AND completed_at IS NULL)",
        ),
    ):
        op.create_check_constraint(
            op.f(f"ck_production_runs_{column}"),
            "production_runs",
            condition,
        )
    op.create_index(
        op.f("ix_production_runs_status_date"),
        "production_runs",
        ["status", "production_date"],
    )

    op.add_column(
        "production_run_materials",
        sa.Column(
            "damaged_quantity",
            sa.Numeric(14, 3),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "production_run_materials",
        sa.Column("unit", sa.String(length=24), nullable=True),
    )
    op.execute(
        """
        UPDATE production_run_materials
        SET unit = raw_materials.base_unit
        FROM raw_materials
        WHERE raw_materials.id = production_run_materials.raw_material_id
        """
    )
    op.alter_column("production_run_materials", "unit", nullable=False)
    op.create_check_constraint(
        op.f("ck_production_run_materials_damaged_within_actual_quantity"),
        "production_run_materials",
        "damaged_quantity >= 0 AND damaged_quantity <= actual_quantity",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_production_run_materials_damaged_within_actual_quantity"),
        "production_run_materials",
        type_="check",
    )
    op.drop_column("production_run_materials", "unit")
    op.drop_column("production_run_materials", "damaged_quantity")

    op.drop_index(
        op.f("ix_production_runs_status_date"), table_name="production_runs"
    )
    for constraint_name in (
        "completed_at_matches_status",
        "cost_per_good_unit",
        "total_production_cost",
        "utilities_cost",
        "labour_cost",
        "material_cost",
    ):
        op.drop_constraint(
            op.f(f"ck_production_runs_{constraint_name}"),
            "production_runs",
            type_="check",
        )
    for column in (
        "cost_per_good_unit",
        "total_production_cost",
        "utilities_cost",
        "labour_cost",
        "material_cost",
    ):
        op.drop_column("production_runs", column)
    for column in ("completed_by_id", "created_by_id"):
        op.drop_index(
            op.f(f"ix_production_runs_{column}"), table_name="production_runs"
        )
        op.drop_column("production_runs", column)
    op.drop_column("production_runs", "completed_at")
    op.drop_column("production_runs", "started_at")

    op.drop_index(op.f("ix_bom_status_effective_from"), table_name="bom")
    op.drop_index("uq_bom_active_product", table_name="bom")
    op.drop_constraint(op.f("ck_bom_valid_status"), "bom", type_="check")
    op.drop_constraint(op.f("ck_bom_positive_batch_size"), "bom", type_="check")
    op.drop_constraint(op.f("uq_bom_bom_code"), "bom", type_="unique")
    op.drop_index(op.f("ix_bom_created_by_id"), table_name="bom")
    for column in (
        "created_by_id",
        "status",
        "unit",
        "batch_size",
        "name",
        "bom_code",
    ):
        op.drop_column("bom", column)
