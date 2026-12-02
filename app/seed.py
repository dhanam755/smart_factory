from datetime import date, datetime, time, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from typing import TypeVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import (
    BOMItem,
    BillOfMaterial,
    Customer,
    Product,
    RawMaterial,
    Purchase,
    PurchaseItem,
    PurchaseReceipt,
    PurchasePaymentStatus,
    PurchaseStatus,
    StockLedgerEntry,
    StockMovementType,
    Supplier,
    User,
)

BENCHMARK_OPENING_DATE = date(2026, 1, 1)
ModelT = TypeVar("ModelT", bound=Base)


def _get_or_create(
    session: Session,
    model: type[ModelT],
    lookup: dict[str, object],
    values: dict[str, object],
) -> ModelT:
    record = session.scalar(select(model).filter_by(**lookup))
    if record is None:
        record = model(**values)
        session.add(record)
        session.flush()
    return record


def seed_benchmark(session: Session) -> None:
    benchmark_users = (
        ("salesman_a", "Salesman A", "SALESMAN"),
        ("salesman_b", "Salesman B", "SALESMAN"),
        ("factory_admin", "Factory Admin", "ADMIN"),
        ("production_supervisor", "Production Supervisor", "PRODUCTION_SUPERVISOR"),
        ("accountant", "Accountant/Auditor", "ACCOUNTANT"),
        ("owner", "Owner", "OWNER"),
    )
    for username, full_name, role in benchmark_users:
        _get_or_create(
            session,
            User,
            {"username": username},
            {
                "username": username,
                "full_name": full_name,
                "email": f"{username}@example.invalid",
                "role": role,
                "password_hash": None,
                "is_active": False,
            },
        )

    _get_or_create(
        session,
        Customer,
        {"customer_code": "RETAILER-A"},
        {
            "customer_code": "RETAILER-A",
            "name": "Retailer A",
            "state_code": "33",
            "state": "Tamil Nadu",
            "customer_type": "Retailer",
        },
    )
    _get_or_create(
        session,
        Customer,
        {"customer_code": "DISTRIBUTOR-B"},
        {
            "customer_code": "DISTRIBUTOR-B",
            "name": "Distributor B",
            "state_code": "29",
            "state": "Karnataka",
            "customer_type": "Distributor",
        },
    )
    _get_or_create(
        session,
        Supplier,
        {"supplier_code": "BENCHMARK-SUPPLIER"},
        {
            "supplier_code": "BENCHMARK-SUPPLIER",
            "name": "Benchmark Supplier",
            "state_code": "33",
            "state": "Tamil Nadu",
        },
    )
    product = _get_or_create(
        session,
        Product,
        {"product_code": "MURUKKU-200G"},
        {
            "product_code": "MURUKKU-200G",
            "name": "Murukku 200g",
            "description": "200 g packet of Murukku",
            "category": "Snacks",
            "pack_size_g": 200,
            "unit_of_measure": "packet",
            "selling_price": Decimal("50.00"),
            "gst_rate": Decimal("5.00"),
        },
    )

    material_specs = (
        ("FLOUR", "Flour", "kg", Decimal("100"), Decimal("42.000")),
        ("OIL", "Oil", "litre", Decimal("30"), Decimal("140.000")),
        ("SPICE", "Salt and spice", "kg", Decimal("5"), Decimal("200.000")),
        ("POUCH-200G", "Murukku 200g pouch", "piece", Decimal("500"), Decimal("2.500")),
        ("CARTON", "Carton", "piece", Decimal("30"), Decimal("15.000")),
    )
    materials: dict[str, RawMaterial] = {}
    for code, name, unit, opening_quantity, opening_unit_cost in material_specs:
        material = _get_or_create(
            session,
            RawMaterial,
            {"material_code": code},
            {
                "material_code": code,
                "name": name,
                "category": (
                    "Packaging"
                    if code in {"POUCH-200G", "CARTON"}
                    else "Ingredient"
                ),
                "base_unit": unit,
                "reorder_level": Decimal("0"),
            },
        )
        materials[code] = material
        source_reference = (
            f"benchmark-opening-{BENCHMARK_OPENING_DATE.isoformat()}-{code}"
        )
        existing_entry = session.scalar(
            select(StockLedgerEntry).where(
                StockLedgerEntry.source_type == "opening_balance",
                StockLedgerEntry.source_reference == source_reference,
            )
        )
        if existing_entry is None:
            session.add(
                StockLedgerEntry(
                    raw_material=material,
                    movement_at=datetime.combine(
                        BENCHMARK_OPENING_DATE, time.min, tzinfo=timezone.utc
                    ),
                    quantity_delta=opening_quantity,
                    unit_cost=opening_unit_cost,
                    value_delta=(opening_quantity * opening_unit_cost).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    ),
                    unit=unit,
                    movement_type=StockMovementType.OPENING_STOCK.value,
                    source_type="opening_balance",
                    source_reference=source_reference,
                    reference_number=source_reference,
                    notes="Benchmark opening inventory",
                )
            )

    bill_of_material = _get_or_create(
        session,
        BillOfMaterial,
        {"product_id": product.id, "version": 1},
        {
            "product": product,
            "bom_code": "BOM-MURUKKU-200G-V1",
            "name": "Murukku 200g Standard Recipe",
            "version": 1,
            "batch_size": Decimal("200"),
            "output_quantity": Decimal("200"),
            "unit": product.unit_of_measure,
            "effective_from": BENCHMARK_OPENING_DATE,
            "status": "ACTIVE",
            "is_active": True,
            "notes": "Benchmark recipe for 200 packets.",
        },
    )
    bom_specs = (
        ("FLOUR", Decimal("40")),
        ("OIL", Decimal("10")),
        ("SPICE", Decimal("1.2")),
        ("POUCH-200G", Decimal("200")),
        ("CARTON", Decimal("10")),
    )
    for material_code, quantity in bom_specs:
        existing_item = session.scalar(
            select(BOMItem).where(
                BOMItem.bom_id == bill_of_material.id,
                BOMItem.raw_material_id == materials[material_code].id,
            )
        )
        if existing_item is None:
            session.add(
                BOMItem(
                    bom=bill_of_material,
                    raw_material=materials[material_code],
                    quantity=quantity,
                    unit=materials[material_code].base_unit,
                )
            )

    opening_finished_goods = "benchmark-opening-2026-01-01-MURUKKU-200G"
    if session.scalar(
        select(StockLedgerEntry).where(
            StockLedgerEntry.source_type == "opening_balance",
            StockLedgerEntry.source_reference == opening_finished_goods,
        )
    ) is None:
        session.add(
            StockLedgerEntry(
                product=product,
                movement_at=datetime.combine(
                    BENCHMARK_OPENING_DATE, time.min, tzinfo=timezone.utc
                ),
                quantity_delta=Decimal("50"),
                unit_cost=None,
                value_delta=None,
                unit=product.unit_of_measure,
                movement_type=StockMovementType.OPENING_STOCK.value,
                source_type="opening_balance",
                source_reference=opening_finished_goods,
                reference_number=opening_finished_goods,
                notes="Benchmark opening finished goods; historical cost not provided.",
            )
        )

    _seed_benchmark_purchase(session, materials)


def _seed_benchmark_purchase(
    session: Session,
    materials: dict[str, RawMaterial],
) -> None:
    purchase_number = "BENCHMARK-PURCHASE-FLOUR-60KG"
    if session.scalar(
        select(Purchase.id).where(Purchase.purchase_number == purchase_number)
    ) is not None:
        return

    settings = get_settings()
    supplier = session.scalar(
        select(Supplier).where(Supplier.supplier_code == "BENCHMARK-SUPPLIER")
    )
    creator = session.scalar(
        select(User).where(User.username == "factory_admin")
    )
    if supplier is None or creator is None:
        raise RuntimeError("Benchmark supplier and administrator seed are required")

    flour = materials["FLOUR"]
    quantity = Decimal("60")
    unit_cost = Decimal("45.000")
    taxable_amount = (quantity * unit_cost).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    gst_amount = (taxable_amount * settings.purchase_default_gst_rate / 100).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    if supplier.state_code == "33":
        cgst_amount = (gst_amount / 2).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        sgst_amount = gst_amount - cgst_amount
        igst_amount = Decimal("0")
    else:
        cgst_amount = Decimal("0")
        sgst_amount = Decimal("0")
        igst_amount = gst_amount
    total_amount = taxable_amount + gst_amount
    inventory_value = taxable_amount + (
        gst_amount if not settings.purchase_gst_recoverable else Decimal("0")
    )
    inventory_unit_cost = inventory_value / quantity
    receipt_day = date(2026, 1, 2)

    purchase = Purchase(
        purchase_number=purchase_number,
        supplier_id=supplier.id,
        purchase_date=receipt_day,
        expected_delivery_date=receipt_day,
        received_date=receipt_day,
        supplier_invoice_number="BENCHMARK-FLOUR-60KG",
        status=PurchaseStatus.RECEIVED.value,
        payment_status=PurchasePaymentStatus.UNPAID.value,
        taxable_amount=taxable_amount,
        cgst_amount=cgst_amount,
        sgst_amount=sgst_amount,
        igst_amount=igst_amount,
        total_amount=total_amount,
        created_by_id=creator.id,
        approved_by_id=creator.id,
        received_by_id=creator.id,
        submitted_at=datetime.combine(receipt_day, time.min, tzinfo=timezone.utc),
        approved_at=datetime.combine(receipt_day, time.min, tzinfo=timezone.utc),
        notes="Idempotent benchmark receipt: 60 kg flour at 45 INR/kg.",
    )
    session.add(purchase)
    session.flush()

    item = PurchaseItem(
        purchase_id=purchase.id,
        raw_material_id=flour.id,
        quantity=quantity,
        received_quantity=quantity,
        unit=flour.base_unit,
        unit_cost=unit_cost,
        gst_rate=settings.purchase_default_gst_rate,
        taxable_amount=taxable_amount,
        cgst_amount=cgst_amount,
        sgst_amount=sgst_amount,
        igst_amount=igst_amount,
        total_amount=total_amount,
    )
    session.add(item)
    session.flush()

    receipt_key = "benchmark-initial-receipt"
    receipt_request = {"items": [{"item_id": item.id, "quantity": str(quantity)}]}
    request_hash = hashlib.sha256(
        json.dumps(receipt_request, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    receipt = PurchaseReceipt(
        purchase_id=purchase.id,
        idempotency_key=receipt_key,
        request_hash=request_hash,
        receipt_date=receipt_day,
        received_by_id=creator.id,
    )
    session.add(receipt)
    session.flush()

    session.add(
        StockLedgerEntry(
            raw_material_id=flour.id,
            movement_at=datetime.combine(receipt_day, time.min, tzinfo=timezone.utc),
            quantity_delta=quantity,
            unit_cost=inventory_unit_cost,
            value_delta=inventory_value.quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            ),
            unit=flour.base_unit,
            movement_type=StockMovementType.PURCHASE_RECEIPT.value,
            source_type="purchase_receipt",
            source_id=receipt.id,
            source_reference=f"purchase-receipt:{receipt.id}:item:{item.id}",
            reference_number=purchase.purchase_number,
            created_by_id=creator.id,
            notes="Benchmark accepted quantity; recoverable GST excluded from inventory valuation.",
        )
    )


def main() -> None:
    with SessionLocal.begin() as session:
        seed_benchmark(session)
    print("Benchmark master data and opening stock are ready.")


if __name__ == "__main__":
    main()
