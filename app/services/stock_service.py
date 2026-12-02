from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.models import Product, RawMaterial, StockLedgerEntry
from app.schemas.purchases import (
    LowStockResponse,
    StockItemResponse,
    StockLedgerResponse,
    StockSummaryResponse,
)

StockItemModel = type[RawMaterial] | type[Product]


def _as_of_expression(as_of: date | None):
    if as_of is None:
        return None
    return StockLedgerEntry.movement_at < datetime.combine(
        as_of + timedelta(days=1), time.min, tzinfo=timezone.utc
    )


def _balance_by_item(
    session: Session,
    item_type: Literal["raw_material", "product"],
    as_of: date | None = None,
) -> dict[int, tuple[Decimal, Decimal]]:
    item_column = (
        StockLedgerEntry.raw_material_id
        if item_type == "raw_material"
        else StockLedgerEntry.product_id
    )
    statement = select(
        item_column,
        func.coalesce(func.sum(StockLedgerEntry.quantity_delta), 0),
        func.coalesce(func.sum(StockLedgerEntry.value_delta), 0),
    ).where(item_column.is_not(None))
    as_of_filter = _as_of_expression(as_of)
    if as_of_filter is not None:
        statement = statement.where(as_of_filter)
    rows = session.execute(statement.group_by(item_column))
    return {
        int(item_id): (Decimal(quantity), Decimal(value))
        for item_id, quantity, value in rows
        if item_id is not None
    }


def _stock_item(
    item: RawMaterial | Product,
    item_type: Literal["raw_material", "product"],
    quantity: Decimal,
    value: Decimal,
) -> StockItemResponse:
    if item_type == "raw_material":
        material = item
        assert isinstance(material, RawMaterial)
        code = material.material_code
        unit = material.base_unit
        minimum = material.reorder_level
        category = material.category
    else:
        product = item
        assert isinstance(product, Product)
        code = product.product_code
        unit = product.unit_of_measure
        minimum = product.min_stock_alert_quantity
        category = product.category
    average_cost = (
        (value / quantity).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        if quantity > 0
        else Decimal("0.000")
    )
    return StockItemResponse(
        item_type=item_type,
        item_id=item.id,
        code=code,
        name=item.name,
        category=category,
        unit=unit,
        current_quantity=quantity,
        minimum_quantity=minimum,
        average_unit_cost=average_cost,
        stock_value=value,
        is_low_stock=minimum > 0 and quantity <= minimum,
    )


def list_stock_items(
    session: Session,
    item_type: Literal["raw_material", "product"],
    *,
    page: int = 1,
    page_size: int = 20,
    search: str | None = None,
    low_stock_only: bool = False,
    as_of: date | None = None,
    sort_by: Literal["name", "code", "quantity", "value"] = "name",
    sort_order: Literal["asc", "desc"] = "asc",
) -> tuple[list[StockItemResponse], int]:
    model: StockItemModel = RawMaterial if item_type == "raw_material" else Product
    code_column = (
        RawMaterial.material_code
        if item_type == "raw_material"
        else Product.product_code
    )
    minimum_column = (
        RawMaterial.reorder_level
        if item_type == "raw_material"
        else Product.min_stock_alert_quantity
    )
    statement = select(model)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        statement = statement.where(
            or_(model.name.ilike(pattern), code_column.ilike(pattern))
        )
    if item_type == "raw_material":
        statement = statement.where(RawMaterial.is_active.is_(True))
        statement = statement.where(RawMaterial.base_unit.is_not(None))
    else:
        statement = statement.where(Product.is_active.is_(True))
    if low_stock_only:
        statement = statement.where(minimum_column > 0)

    balances = _balance_by_item(session, item_type, as_of)
    balance_expression = (
        select(func.coalesce(func.sum(StockLedgerEntry.quantity_delta), 0))
        .where(
            (
                StockLedgerEntry.raw_material_id == model.id
                if item_type == "raw_material"
                else StockLedgerEntry.product_id == model.id
            )
        )
    )
    value_expression = (
        select(func.coalesce(func.sum(StockLedgerEntry.value_delta), 0))
        .where(
            (
                StockLedgerEntry.raw_material_id == model.id
                if item_type == "raw_material"
                else StockLedgerEntry.product_id == model.id
            )
        )
    )
    as_of_filter = _as_of_expression(as_of)
    if as_of_filter is not None:
        balance_expression = balance_expression.where(as_of_filter)
        value_expression = value_expression.where(as_of_filter)

    sort_columns = {
        "name": model.name,
        "code": code_column,
        "quantity": balance_expression.scalar_subquery(),
        "value": value_expression.scalar_subquery(),
    }
    sort_expression = sort_columns[sort_by]
    sort_expression = (
        sort_expression.asc() if sort_order == "asc" else sort_expression.desc()
    )
    if low_stock_only:
        low_stock_items = [
            _stock_item(
                item,
                item_type,
                *balances.get(item.id, (Decimal("0"), Decimal("0"))),
            )
            for item in session.scalars(statement.order_by(sort_expression))
        ]
        low_stock_items = [
            item for item in low_stock_items if item.is_low_stock
        ]
        count = len(low_stock_items)
        start = (page - 1) * page_size
        return low_stock_items[start : start + page_size], count

    count = session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    records = list(
        session.scalars(
            statement.order_by(sort_expression)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    stock_items = [
        _stock_item(
            item,
            item_type,
            *balances.get(item.id, (Decimal("0"), Decimal("0"))),
        )
        for item in records
    ]
    return stock_items, count


def get_stock_summary(session: Session, as_of: date | None) -> StockSummaryResponse:
    raw_balances = _balance_by_item(session, "raw_material", as_of)
    product_balances = _balance_by_item(session, "product", as_of)
    materials = list(
        session.scalars(select(RawMaterial).where(RawMaterial.is_active.is_(True)))
    )
    products = list(
        session.scalars(select(Product).where(Product.is_active.is_(True)))
    )
    raw_items = [
        _stock_item(
            item,
            "raw_material",
            *raw_balances.get(item.id, (Decimal("0"), Decimal("0"))),
        )
        for item in materials
    ]
    product_items = [
        _stock_item(
            item,
            "product",
            *product_balances.get(item.id, (Decimal("0"), Decimal("0"))),
        )
        for item in products
    ]
    total_value = sum(
        (item.stock_value for item in [*raw_items, *product_items]),
        Decimal("0.00"),
    )
    return StockSummaryResponse(
        raw_material_count=len(raw_items),
        raw_material_low_stock_count=sum(item.is_low_stock for item in raw_items),
        finished_product_count=len(product_items),
        finished_product_low_stock_count=sum(
            item.is_low_stock for item in product_items
        ),
        total_inventory_value=total_value,
        as_of=as_of,
    )


def low_stock_report(session: Session, as_of: date | None) -> LowStockResponse:
    def list_low(item_type: Literal["raw_material", "product"]):
        model = RawMaterial if item_type == "raw_material" else Product
        minimum = (
            RawMaterial.reorder_level
            if item_type == "raw_material"
            else Product.min_stock_alert_quantity
        )
        statement = select(model).where(model.is_active.is_(True), minimum > 0)
        balances = _balance_by_item(session, item_type, as_of)
        return [
            stock_item
            for item in session.scalars(statement.order_by(model.name))
            if (
                stock_item := _stock_item(
                    item,
                    item_type,
                    *balances.get(item.id, (Decimal("0"), Decimal("0"))),
                )
            ).is_low_stock
        ]

    return LowStockResponse(
        raw_materials=list_low("raw_material"),
        finished_products=list_low("product"),
        as_of=as_of,
    )


def stock_ledger_response(entry: StockLedgerEntry) -> StockLedgerResponse:
    if entry.raw_material_id is not None:
        item_type = "raw_material"
        item = entry.raw_material
        assert item is not None
        code = item.material_code
    else:
        item_type = "product"
        item = entry.product
        assert item is not None
        code = item.product_code
    return StockLedgerResponse(
        id=entry.id,
        item_type=item_type,
        item_id=entry.raw_material_id or entry.product_id or 0,
        item_code=code,
        item_name=item.name,
        movement_type=entry.movement_type,
        quantity_in=max(entry.quantity_delta, Decimal("0")),
        quantity_out=max(-entry.quantity_delta, Decimal("0")),
        unit=entry.unit,
        unit_rate=entry.unit_cost,
        total_value=entry.value_delta,
        source_type=entry.source_type,
        source_id=entry.source_id,
        transaction_date=entry.movement_at,
        created_at=entry.created_at,
        created_by_id=entry.created_by_id,
        reference_number=entry.reference_number,
        source_reference=entry.source_reference,
        notes=entry.notes,
    )


def load_stock_ledger_entry(
    session: Session, entry_id: int
) -> StockLedgerEntry | None:
    return session.scalar(
        select(StockLedgerEntry)
        .where(StockLedgerEntry.id == entry_id)
        .options(
            joinedload(StockLedgerEntry.raw_material),
            joinedload(StockLedgerEntry.product),
        )
    )
