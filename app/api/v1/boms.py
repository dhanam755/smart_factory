from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.permissions import Permission, require_permissions
from app.db.session import get_db_session
from app.models import BillOfMaterial, BOMItem, BOMStatus, Product, User
from app.schemas.production import BOMCreateRequest, BOMResponse, BOMUpdateRequest
from app.schemas.production import PageResponse as ProductionPageResponse
from app.services.production_service import (
    ProductionConflictError,
    ProductionNotFoundError,
    ProductionValidationError,
    activate_bom,
    bom_response,
    create_bom,
    deactivate_bom,
    load_bom,
    update_bom,
)

router = APIRouter()
BOMReader = Annotated[
    User, Depends(require_permissions(Permission.VIEW_PRODUCTION))
]
BOMManager = Annotated[User, Depends(require_permissions(Permission.MANAGE_BOMS))]


def _raise_bom_error(error: Exception) -> None:
    if isinstance(error, ProductionNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(error),
        ) from None
    if isinstance(error, ProductionValidationError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(error),
        ) from None
    if isinstance(error, ProductionConflictError):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(error),
        ) from None
    raise error


@router.post(
    "/",
    response_model=BOMResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_bom_endpoint(
    request: BOMCreateRequest,
    actor: BOMManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> BOMResponse:
    try:
        return bom_response(create_bom(session, request, actor))
    except (
        ProductionConflictError,
        ProductionNotFoundError,
        ProductionValidationError,
    ) as error:
        _raise_bom_error(error)


@router.get("/", response_model=ProductionPageResponse[BOMResponse])
def list_boms(
    _reader: BOMReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    product_id: int | None = Query(default=None, gt=0),
    bom_status: BOMStatus | None = Query(default=None, alias="status"),
    effective_from: date | None = None,
    sort_by: Literal[
        "bom_code", "name", "product", "version", "effective_from", "status"
    ] = "bom_code",
    sort_order: Literal["asc", "desc"] = "asc",
) -> ProductionPageResponse[BOMResponse]:
    statement = select(BillOfMaterial)
    if product_id is not None:
        statement = statement.where(BillOfMaterial.product_id == product_id)
    if bom_status is not None:
        statement = statement.where(BillOfMaterial.status == bom_status.value)
    if effective_from is not None:
        statement = statement.where(
            BillOfMaterial.effective_from <= effective_from
        )
    has_search = bool(search and search.strip())
    if has_search:
        pattern = f"%{search.strip()}%"
        statement = statement.join(BillOfMaterial.product).where(
            or_(
                BillOfMaterial.bom_code.ilike(pattern),
                BillOfMaterial.name.ilike(pattern),
                Product.product_code.ilike(pattern),
                Product.name.ilike(pattern),
            )
        )
    sort_columns = {
        "bom_code": BillOfMaterial.bom_code,
        "name": BillOfMaterial.name,
        "product": Product.name,
        "version": BillOfMaterial.version,
        "effective_from": BillOfMaterial.effective_from,
        "status": BillOfMaterial.status,
    }
    if sort_by == "product":
        if not has_search:
            statement = statement.join(BillOfMaterial.product)
        sort_column = sort_columns[sort_by]
    else:
        sort_column = sort_columns[sort_by]
    ordering = sort_column.asc() if sort_order == "asc" else sort_column.desc()
    total = session.scalar(
        select(func.count()).select_from(statement.order_by(None).subquery())
    ) or 0
    records = list(
        session.scalars(
            statement.options(
                selectinload(BillOfMaterial.product),
                selectinload(BillOfMaterial.items).selectinload(
                    BOMItem.raw_material
                ),
            )
            .order_by(ordering, BillOfMaterial.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return ProductionPageResponse[BOMResponse](
        items=[bom_response(record) for record in records],
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/{bom_id}", response_model=BOMResponse)
def get_bom_endpoint(
    bom_id: int,
    _reader: BOMReader,
    session: Annotated[Session, Depends(get_db_session)],
) -> BOMResponse:
    try:
        return bom_response(load_bom(session, bom_id))
    except ProductionNotFoundError as error:
        _raise_bom_error(error)


@router.patch("/{bom_id}", response_model=BOMResponse)
def update_bom_endpoint(
    bom_id: int,
    request: BOMUpdateRequest,
    actor: BOMManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> BOMResponse:
    try:
        return bom_response(update_bom(session, bom_id, request, actor))
    except (
        ProductionConflictError,
        ProductionNotFoundError,
        ProductionValidationError,
    ) as error:
        _raise_bom_error(error)


@router.post("/{bom_id}/activate", response_model=BOMResponse)
def activate_bom_endpoint(
    bom_id: int,
    actor: BOMManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> BOMResponse:
    try:
        return bom_response(activate_bom(session, bom_id, actor))
    except (
        ProductionConflictError,
        ProductionNotFoundError,
        ProductionValidationError,
    ) as error:
        _raise_bom_error(error)


@router.post("/{bom_id}/deactivate", response_model=BOMResponse)
def deactivate_bom_endpoint(
    bom_id: int,
    actor: BOMManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> BOMResponse:
    try:
        return bom_response(deactivate_bom(session, bom_id, actor))
    except (
        ProductionConflictError,
        ProductionNotFoundError,
        ProductionValidationError,
    ) as error:
        _raise_bom_error(error)
