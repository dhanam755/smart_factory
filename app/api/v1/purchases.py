from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.permissions import Permission, require_permissions
from app.db.session import get_db_session
from app.models import Purchase, PurchaseItem, PurchaseStatus, Supplier, User
from app.schemas.master_data import PageResponse
from app.schemas.purchases import (
    PurchaseCancelRequest,
    PurchaseCreateRequest,
    PurchaseReceiveRequest,
    PurchaseResponse,
    PurchaseTaxConfigResponse,
    PurchaseUpdateRequest,
)
from app.services.purchase_service import (
    PurchaseConflictError,
    PurchaseNotFoundError,
    PurchaseValidationError,
    approve_purchase,
    cancel_purchase,
    create_purchase,
    load_purchase,
    purchase_response,
    receive_purchase,
    submit_purchase,
    update_purchase,
)

router = APIRouter()
PurchaseReader = Annotated[
    User, Depends(require_permissions(Permission.VIEW_PURCHASES))
]
PurchaseManager = Annotated[
    User, Depends(require_permissions(Permission.MANAGE_PURCHASES))
]


def _raise_purchase_error(error: Exception) -> None:
    if isinstance(error, PurchaseNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Purchase not found",
        ) from None
    if isinstance(error, PurchaseValidationError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(error),
        ) from None
    if isinstance(error, PurchaseConflictError):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(error) or "Purchase conflicts with current state",
        ) from None
    raise error


@router.get("/config", response_model=PurchaseTaxConfigResponse)
def get_purchase_tax_config(
    _reader: PurchaseReader,
) -> PurchaseTaxConfigResponse:
    settings = get_settings()
    return PurchaseTaxConfigResponse(
        default_gst_rate=settings.purchase_default_gst_rate,
        gst_recoverable=settings.purchase_gst_recoverable,
        factory_state_code="33",
        valuation_policy=(
            "Recoverable GST is excluded from inventory value."
            if settings.purchase_gst_recoverable
            else "GST is treated as non-recoverable and included in inventory value."
        ),
    )


@router.post(
    "/",
    response_model=PurchaseResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_purchase_endpoint(
    request: PurchaseCreateRequest,
    actor: PurchaseManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> PurchaseResponse:
    try:
        return purchase_response(create_purchase(session, request, actor))
    except (
        PurchaseConflictError,
        PurchaseNotFoundError,
        PurchaseValidationError,
    ) as error:
        _raise_purchase_error(error)


@router.get("/", response_model=PageResponse[PurchaseResponse])
def list_purchases(
    _reader: PurchaseReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    supplier_id: int | None = None,
    purchase_status: PurchaseStatus | None = Query(default=None, alias="status"),
    date_from: date | None = None,
    date_to: date | None = None,
    sort_by: Literal[
        "purchase_date", "created_at", "purchase_number", "total_amount", "status"
    ] = "purchase_date",
    sort_order: Literal["asc", "desc"] = "desc",
) -> PageResponse[PurchaseResponse]:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="date_from must not be after date_to",
        )

    statement = select(Purchase)
    if supplier_id is not None:
        statement = statement.where(Purchase.supplier_id == supplier_id)
    if purchase_status is not None:
        statement = statement.where(Purchase.status == purchase_status.value)
    if date_from is not None:
        statement = statement.where(Purchase.purchase_date >= date_from)
    if date_to is not None:
        statement = statement.where(Purchase.purchase_date <= date_to)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        statement = statement.join(Purchase.supplier).where(
            or_(
                Purchase.purchase_number.ilike(pattern),
                Purchase.supplier_invoice_number.ilike(pattern),
                Supplier.name.ilike(pattern),
                Supplier.supplier_code.ilike(pattern),
            )
        )

    sort_columns = {
        "purchase_date": Purchase.purchase_date,
        "created_at": Purchase.created_at,
        "purchase_number": Purchase.purchase_number,
        "total_amount": Purchase.total_amount,
        "status": Purchase.status,
    }
    sort_expression = sort_columns[sort_by]
    sort_expression = (
        sort_expression.asc() if sort_order == "asc" else sort_expression.desc()
    )
    total = session.scalar(
        select(func.count()).select_from(statement.order_by(None).subquery())
    ) or 0
    records = list(
        session.scalars(
            statement.options(
                selectinload(Purchase.supplier),
                selectinload(Purchase.items).selectinload(PurchaseItem.raw_material),
            )
            .order_by(sort_expression, Purchase.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return PageResponse[PurchaseResponse](
        items=[purchase_response(record) for record in records],
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/{purchase_id}", response_model=PurchaseResponse)
def get_purchase_endpoint(
    purchase_id: int,
    _reader: PurchaseReader,
    session: Annotated[Session, Depends(get_db_session)],
) -> PurchaseResponse:
    try:
        return purchase_response(load_purchase(session, purchase_id))
    except PurchaseNotFoundError as error:
        _raise_purchase_error(error)


@router.patch("/{purchase_id}", response_model=PurchaseResponse)
def update_purchase_endpoint(
    purchase_id: int,
    request: PurchaseUpdateRequest,
    actor: PurchaseManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> PurchaseResponse:
    try:
        return purchase_response(
            update_purchase(session, purchase_id, request, actor)
        )
    except (
        PurchaseConflictError,
        PurchaseNotFoundError,
        PurchaseValidationError,
    ) as error:
        _raise_purchase_error(error)


@router.post("/{purchase_id}/submit", response_model=PurchaseResponse)
def submit_purchase_endpoint(
    purchase_id: int,
    actor: PurchaseManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> PurchaseResponse:
    try:
        return purchase_response(submit_purchase(session, purchase_id, actor))
    except (
        PurchaseConflictError,
        PurchaseNotFoundError,
    ) as error:
        _raise_purchase_error(error)


@router.post("/{purchase_id}/approve", response_model=PurchaseResponse)
def approve_purchase_endpoint(
    purchase_id: int,
    actor: PurchaseManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> PurchaseResponse:
    try:
        return purchase_response(approve_purchase(session, purchase_id, actor))
    except (
        PurchaseConflictError,
        PurchaseNotFoundError,
    ) as error:
        _raise_purchase_error(error)


@router.post("/{purchase_id}/receive", response_model=PurchaseResponse)
def receive_purchase_endpoint(
    purchase_id: int,
    request: PurchaseReceiveRequest,
    actor: PurchaseManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> PurchaseResponse:
    try:
        return purchase_response(
            receive_purchase(session, purchase_id, request, actor)
        )
    except (
        PurchaseConflictError,
        PurchaseNotFoundError,
        PurchaseValidationError,
    ) as error:
        _raise_purchase_error(error)


@router.post("/{purchase_id}/cancel", response_model=PurchaseResponse)
def cancel_purchase_endpoint(
    purchase_id: int,
    request: PurchaseCancelRequest,
    actor: PurchaseManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> PurchaseResponse:
    try:
        return purchase_response(
            cancel_purchase(session, purchase_id, request.reason, actor)
        )
    except (
        PurchaseConflictError,
        PurchaseNotFoundError,
    ) as error:
        _raise_purchase_error(error)
