from decimal import Decimal

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models import (
    BOMItem,
    BillOfMaterial,
    Customer,
    Product,
    RawMaterial,
    StockLedgerEntry,
    User,
)
from app.seed import seed_benchmark


def test_model_metadata_contains_phase_two_tables():
    expected_tables = {
        "users",
        "customers",
        "products",
        "raw_materials",
        "bom",
        "bom_items",
        "suppliers",
        "purchases",
        "purchase_items",
        "production_runs",
        "stock_ledger",
        "orders",
        "order_items",
        "invoices",
        "invoice_items",
        "dispatches",
        "payments",
        "overheads",
        "audit_logs",
    }

    assert expected_tables.issubset(Base.metadata.tables)


def test_benchmark_seed_is_realistic_and_idempotent():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session, session.begin():
        seed_benchmark(session)
    with Session(engine) as session, session.begin():
        seed_benchmark(session)

    with Session(engine) as session:
        product = session.scalar(select(Product).where(
            Product.product_code == "MURUKKU-200G"
        ))
        assert product is not None
        assert product.selling_price == Decimal("50.00")
        assert product.category == "Snacks"
        retailer = session.scalar(select(Customer).where(
            Customer.customer_code == "RETAILER-A"
        ))
        distributor = session.scalar(select(Customer).where(
            Customer.customer_code == "DISTRIBUTOR-B"
        ))
        assert retailer is not None
        assert distributor is not None
        assert retailer.state_code == "33"
        assert retailer.customer_type == "Retailer"
        assert distributor.state_code == "29"
        assert distributor.customer_type == "Distributor"
        assert session.scalar(select(BillOfMaterial)).output_quantity == Decimal("200")
        assert len(session.scalars(select(BOMItem)).all()) == 5
        assert len(session.scalars(select(StockLedgerEntry)).all()) == 7
        assert len(session.scalars(select(User)).all()) == 6
        material_balances = dict(
            session.execute(
                select(
                    RawMaterial.material_code,
                    func.sum(StockLedgerEntry.quantity_delta),
                )
                .join(
                    StockLedgerEntry,
                    StockLedgerEntry.raw_material_id == RawMaterial.id,
                )
                .group_by(RawMaterial.material_code)
            ).all()
        )
        assert material_balances == {
            "FLOUR": Decimal("160.000"),
            "OIL": Decimal("30.000"),
            "SPICE": Decimal("5.000"),
            "POUCH-200G": Decimal("500.000"),
            "CARTON": Decimal("30.000"),
        }
        material_categories = dict(
            session.execute(
                select(RawMaterial.material_code, RawMaterial.category)
            ).all()
        )
        assert material_categories == {
            "FLOUR": "Ingredient",
            "OIL": "Ingredient",
            "SPICE": "Ingredient",
            "POUCH-200G": "Packaging",
            "CARTON": "Packaging",
        }
        bom_quantities = dict(
            session.execute(
                select(RawMaterial.material_code, BOMItem.quantity)
                .join(BOMItem, BOMItem.raw_material_id == RawMaterial.id)
            ).all()
        )
        assert bom_quantities == {
            "FLOUR": Decimal("40.000"),
            "OIL": Decimal("10.000"),
            "SPICE": Decimal("1.200"),
            "POUCH-200G": Decimal("200.000"),
            "CARTON": Decimal("10.000"),
        }
        assert all(
            user.password_hash is None and not user.is_active
            for user in session.scalars(select(User)).all()
        )
        flour_value = session.scalar(
            select(func.sum(StockLedgerEntry.value_delta)).where(
                StockLedgerEntry.raw_material_id
                == session.scalar(
                    select(RawMaterial.id).where(RawMaterial.material_code == "FLOUR")
                )
            )
        )
        assert flour_value == Decimal("6900.00")

    engine.dispose()
