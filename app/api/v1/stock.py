from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.core.permissions import Permission, require_permissions
from app.db.session import get_db_session
from app.models import Product, RawMaterial, StockLedgerEntry, User
from app.models.inventory import StockMovementType
from app.schemas.master_data import PageResponse
from app.schemas.purchases import (
    LowStockResponse,
    StockItemResponse,
    StockLedgerResponse,
    StockSummaryResponse,
)
from app.services.stock_service import (
    get_stock_summary,
    list_stock_items,
    load_stock_ledger_entry,
    low_stock_report,
    stock_ledger_response,
)

router = APIRouter()
StockReader = Annotated[User, Depends(require_permissions(Permission.VIEW_STOCK))]


@router.get("/summary", response_model=StockSummaryResponse)
def stock_summary(
    _reader: StockReader,
    session: Annotated[Session, Depends(get_db_session)],
    as_of: date | None = None,
) -> StockSummaryResponse:
    return get_stock_summary(session, as_of)


@router.get("/raw-materials", response_model=PageResponse[StockItemResponse])
def raw_material_stock(
    _reader: StockReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    low_stock_only: bool = False,
    as_of: date | None = None,
    sort_by: Literal["name", "code", "quantity", "value"] = "name",
    sort_order: Literal["asc", "desc"] = "asc",
) -> PageResponse[StockItemResponse]:
    items, total = list_stock_items(
        session,
        "raw_material",
        page=page,
        page_size=page_size,
        search=search,
        low_stock_only=low_stock_only,
        as_of=as_of,
        sort_by=sort_by,
        sort_order=sort_order,
    )
    return PageResponse[StockItemResponse](
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/products", response_model=PageResponse[StockItemResponse])
def product_stock(
    _reader: StockReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    low_stock_only: bool = False,
    as_of: date | None = None,
    sort_by: Literal["name", "code", "quantity", "value"] = "name",
    sort_order: Literal["asc", "desc"] = "asc",
) -> PageResponse[StockItemResponse]:
    items, total = list_stock_items(
        session,
        "product",
        page=page,
        page_size=page_size,
        search=search,
        low_stock_only=low_stock_only,
        as_of=as_of,
        sort_by=sort_by,
        sort_order=sort_order,
    )
    return PageResponse[StockItemResponse](
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/low-stock", response_model=LowStockResponse)
def low_stock(
    _reader: StockReader,
    session: Annotated[Session, Depends(get_db_session)],
    as_of: date | None = None,
) -> LowStockResponse:
    return low_stock_report(session, as_of)


@router.get("/ledger", response_model=PageResponse[StockLedgerResponse])
def stock_ledger(
    _reader: StockReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
    item_type: Literal["raw_material", "product"] | None = None,
    item_id: int | None = Query(default=None, gt=0),
    movement_type: StockMovementType | None = None,
    source_type: Annotated[str | None, Query(max_length=32)] = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
    date_from: date | None = None,
    date_to: date | None = None,
    sort_order: Literal["asc", "desc"] = "desc",
) -> PageResponse[StockLedgerResponse]:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="date_from must not be after date_to",
        )
    statement = select(StockLedgerEntry)
    if item_type == "raw_material":
        statement = statement.where(StockLedgerEntry.raw_material_id.is_not(None))
    elif item_type == "product":
        statement = statement.where(StockLedgerEntry.product_id.is_not(None))
    if item_id is not None:
        id_column = (
            StockLedgerEntry.raw_material_id
            if item_type != "product"
            else StockLedgerEntry.product_id
        )
        statement = statement.where(id_column == item_id)
    if movement_type is not None:
        statement = statement.where(
            StockLedgerEntry.movement_type == movement_type.value
        )
    if source_type:
        statement = statement.where(
            StockLedgerEntry.source_type == source_type.strip()
        )
    if date_from is not None:
        statement = statement.where(
            StockLedgerEntry.movement_at
            >= datetime.combine(date_from, time.min, tzinfo=timezone.utc)
        )
    if date_to is not None:
        statement = statement.where(
            StockLedgerEntry.movement_at
            < datetime.combine(
                date_to + timedelta(days=1), time.min, tzinfo=timezone.utc
            )
        )
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                StockLedgerEntry.reference_number.ilike(pattern),
                StockLedgerEntry.source_reference.ilike(pattern),
                StockLedgerEntry.raw_material.has(
                    or_(
                        RawMaterial.name.ilike(pattern),
                        RawMaterial.material_code.ilike(pattern),
                    )
                ),
                StockLedgerEntry.product.has(
                    or_(
                        Product.name.ilike(pattern),
                        Product.product_code.ilike(pattern),
                    )
                ),
            )
        )
    total = session.scalar(
        select(func.count()).select_from(statement.order_by(None).subquery())
    ) or 0
    ordering = (
        StockLedgerEntry.movement_at.desc()
        if sort_order == "desc"
        else StockLedgerEntry.movement_at.asc()
    )
    entries = list(
        session.scalars(
            statement.options(
                joinedload(StockLedgerEntry.raw_material),
                joinedload(StockLedgerEntry.product),
            )
            .order_by(ordering, StockLedgerEntry.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return PageResponse[StockLedgerResponse](
        items=[stock_ledger_response(entry) for entry in entries],
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/ledger/{entry_id}", response_model=StockLedgerResponse)
def stock_ledger_detail(
    entry_id: int,
    _reader: StockReader,
    session: Annotated[Session, Depends(get_db_session)],
) -> StockLedgerResponse:
    entry = load_stock_ledger_entry(session, entry_id)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Stock ledger entry not found",
        )
    return stock_ledger_response(entry)
