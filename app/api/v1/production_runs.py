from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.permissions import Permission, require_permissions
from app.db.session import get_db_session
from app.models import (
    BillOfMaterial,
    Product,
    ProductionRun,
    ProductionRunMaterial,
    ProductionRunStatus,
    User,
)
from app.schemas.production import (
    PageResponse,
    ProductionRunCompleteRequest,
    ProductionRunCreateRequest,
    ProductionRunResponse,
)
from app.services.production_service import (
    ProductionConflictError,
    ProductionNotFoundError,
    ProductionValidationError,
    cancel_production_run,
    complete_production_run,
    create_production_run,
    load_production_run,
    production_run_response,
    start_production_run,
)

router = APIRouter()
ProductionReader = Annotated[
    User, Depends(require_permissions(Permission.VIEW_PRODUCTION))
]
ProductionManager = Annotated[
    User, Depends(require_permissions(Permission.MANAGE_PRODUCTION_RUNS))
]


def _raise_production_error(error: Exception) -> None:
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
    response_model=ProductionRunResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_production_run_endpoint(
    request: ProductionRunCreateRequest,
    actor: ProductionManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> ProductionRunResponse:
    try:
        return production_run_response(
            create_production_run(session, request, actor)
        )
    except (
        ProductionConflictError,
        ProductionNotFoundError,
        ProductionValidationError,
    ) as error:
        _raise_production_error(error)


@router.get("/", response_model=PageResponse[ProductionRunResponse])
def list_production_runs(
    _reader: ProductionReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    product_id: int | None = Query(default=None, gt=0),
    run_status: ProductionRunStatus | None = Query(default=None, alias="status"),
    date_from: date | None = None,
    date_to: date | None = None,
    sort_by: Literal[
        "run_number",
        "production_date",
        "created_at",
        "status",
        "product",
        "total_production_cost",
    ] = "production_date",
    sort_order: Literal["asc", "desc"] = "desc",
) -> PageResponse[ProductionRunResponse]:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="date_from must not be after date_to",
        )
    statement = select(ProductionRun)
    if product_id is not None:
        statement = statement.where(ProductionRun.product_id == product_id)
    if run_status is not None:
        statement = statement.where(ProductionRun.status == run_status.value)
    if date_from is not None:
        statement = statement.where(ProductionRun.production_date >= date_from)
    if date_to is not None:
        statement = statement.where(ProductionRun.production_date <= date_to)
    has_search = bool(search and search.strip())
    if has_search:
        pattern = f"%{search.strip()}%"
        statement = statement.join(ProductionRun.product).where(
            or_(
                ProductionRun.run_number.ilike(pattern),
                Product.product_code.ilike(pattern),
                Product.name.ilike(pattern),
                ProductionRun.bom.has(BillOfMaterial.bom_code.ilike(pattern)),
            )
        )
    sort_columns = {
        "run_number": ProductionRun.run_number,
        "production_date": ProductionRun.production_date,
        "created_at": ProductionRun.created_at,
        "status": ProductionRun.status,
        "product": Product.name,
        "total_production_cost": ProductionRun.total_production_cost,
    }
    if sort_by == "product" and not has_search:
        statement = statement.join(ProductionRun.product)
    order_column = sort_columns[sort_by]
    ordering = order_column.asc() if sort_order == "asc" else order_column.desc()
    total = session.scalar(
        select(func.count()).select_from(statement.order_by(None).subquery())
    ) or 0
    records = list(
        session.scalars(
            statement.options(
                selectinload(ProductionRun.product),
                selectinload(ProductionRun.bom),
                selectinload(ProductionRun.material_consumptions).selectinload(
                    ProductionRunMaterial.raw_material
                ),
            )
            .order_by(ordering, ProductionRun.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return PageResponse[ProductionRunResponse](
        items=[production_run_response(record) for record in records],
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/{run_id}", response_model=ProductionRunResponse)
def get_production_run_endpoint(
    run_id: int,
    _reader: ProductionReader,
    session: Annotated[Session, Depends(get_db_session)],
) -> ProductionRunResponse:
    try:
        return production_run_response(load_production_run(session, run_id))
    except ProductionNotFoundError as error:
        _raise_production_error(error)


@router.post("/{run_id}/start", response_model=ProductionRunResponse)
def start_production_run_endpoint(
    run_id: int,
    actor: ProductionManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> ProductionRunResponse:
    try:
        return production_run_response(
            start_production_run(session, run_id, actor)
        )
    except (ProductionConflictError, ProductionNotFoundError) as error:
        _raise_production_error(error)


@router.post("/{run_id}/complete", response_model=ProductionRunResponse)
def complete_production_run_endpoint(
    run_id: int,
    request: ProductionRunCompleteRequest,
    actor: ProductionManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> ProductionRunResponse:
    try:
        return production_run_response(
            complete_production_run(session, run_id, request, actor)
        )
    except (
        ProductionConflictError,
        ProductionNotFoundError,
        ProductionValidationError,
    ) as error:
        _raise_production_error(error)


@router.post("/{run_id}/cancel", response_model=ProductionRunResponse)
def cancel_production_run_endpoint(
    run_id: int,
    actor: ProductionManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> ProductionRunResponse:
    try:
        return production_run_response(
            cancel_production_run(session, run_id, actor)
        )
    except (ProductionConflictError, ProductionNotFoundError) as error:
        _raise_production_error(error)
