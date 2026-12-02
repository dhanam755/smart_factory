from datetime import date
from typing import Annotated, Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.dependencies import get_current_user
from app.core.permissions import Permission, require_permissions
from app.db.session import get_db_session
from app.models import (
    Customer,
    SalesOrder,
    SalesOrderItem,
    SalesOrderStatus,
    SalesOrderStatusHistory,
    User,
    UserRole,
)
from app.schemas.master_data import PageResponse
from app.schemas.sales import (
    SalesOrderCreateRequest,
    SalesOrderReasonRequest,
    SalesOrderResponse,
    SalesOrderStatusHistoryResponse,
    SalesOrderUpdateRequest,
    StockAvailabilityResponse,
)
from app.services.sales_order_service import (
    SalesOrderConflictError,
    SalesOrderNotFoundError,
    SalesOrderStockShortageError,
    SalesOrderValidationError,
    approve_sales_order,
    cancel_sales_order,
    create_sales_order,
    list_sales_order_status_history,
    list_stock_availability,
    load_sales_order,
    reject_sales_order,
    review_sales_order,
    sales_order_response,
    submit_sales_order,
    update_sales_order,
)

router = APIRouter()

OrderReader = Annotated[User, Depends(get_current_user)]
OrderCreator = Annotated[
    User, Depends(require_permissions(Permission.CREATE_SALES_ORDERS))
]
OrderApprover = Annotated[
    User, Depends(require_permissions(Permission.APPROVE_ORDERS))
]
ProductReader = Annotated[
    User, Depends(require_permissions(Permission.VIEW_PRODUCTS))
]
ORDER_READ_ROLES = {
    UserRole.ADMIN.value,
    UserRole.SALESMAN.value,
    UserRole.OWNER.value,
    UserRole.ACCOUNTANT.value,
}


def _require_reader(user: User) -> None:
    if user.role not in ORDER_READ_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )


def _map_service_error(exc: Exception) -> NoReturn:
    if isinstance(exc, SalesOrderNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from None
    if isinstance(exc, SalesOrderConflictError):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from None
    if isinstance(exc, SalesOrderValidationError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None
    if isinstance(exc, SalesOrderStockShortageError):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": str(exc),
                "shortages": [
                    item.model_dump(mode="json") for item in exc.shortages
                ],
            },
        ) from None
    raise exc


def _list_orders(
    session: Session,
    user: User,
    *,
    page: int,
    page_size: int,
    search: str | None,
    order_status: SalesOrderStatus | None,
    customer_id: int | None,
    date_from: date | None,
    date_to: date | None,
    sort_by: str,
    sort_order: str,
    pending_only: bool = False,
) -> PageResponse[SalesOrderResponse]:
    _require_reader(user)
    statement = select(SalesOrder).join(Customer)
    if user.role == UserRole.SALESMAN.value:
        statement = statement.where(SalesOrder.salesman_id == user.id)
    if order_status is not None:
        statement = statement.where(SalesOrder.status == order_status.value)
    if pending_only:
        statement = statement.where(
            SalesOrder.status.in_(
                [
                    SalesOrderStatus.SUBMITTED.value,
                    SalesOrderStatus.UNDER_REVIEW.value,
                ]
            )
        )
    if customer_id is not None:
        statement = statement.where(SalesOrder.customer_id == customer_id)
    if date_from is not None:
        statement = statement.where(SalesOrder.order_date >= date_from)
    if date_to is not None:
        statement = statement.where(SalesOrder.order_date <= date_to)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                SalesOrder.order_number.ilike(pattern),
                Customer.name.ilike(pattern),
            )
        )

    sort_columns = {
        "order_date": SalesOrder.order_date,
        "order_number": SalesOrder.order_number,
        "status": SalesOrder.status,
        "estimated_total": SalesOrder.estimated_total,
        "created_at": SalesOrder.created_at,
    }
    count = session.scalar(
        select(func.count()).select_from(statement.order_by(None).subquery())
    ) or 0
    sort_column = sort_columns[sort_by]
    sort_expression = sort_column.asc() if sort_order == "asc" else sort_column.desc()
    records = session.scalars(
        statement.options(
            joinedload(SalesOrder.customer),
            joinedload(SalesOrder.salesman),
            selectinload(SalesOrder.items).joinedload(SalesOrderItem.product),
        )
        .order_by(sort_expression, SalesOrder.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return PageResponse[SalesOrderResponse](
        items=[sales_order_response(order) for order in records],
        total=count,
        page=page,
        page_size=page_size,
        pages=(count + page_size - 1) // page_size,
    )


@router.post(
    "/", response_model=SalesOrderResponse, status_code=status.HTTP_201_CREATED
)
def create_order(
    request: SalesOrderCreateRequest,
    actor: OrderCreator,
    session: Annotated[Session, Depends(get_db_session)],
) -> SalesOrderResponse:
    try:
        return create_sales_order(session, actor, request)
    except (
        SalesOrderConflictError,
        SalesOrderNotFoundError,
        SalesOrderValidationError,
    ) as exc:
        _map_service_error(exc)


@router.get("/", response_model=PageResponse[SalesOrderResponse])
def list_orders(
    user: OrderReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    order_status: SalesOrderStatus | None = Query(default=None, alias="status"),
    customer_id: int | None = Query(default=None, gt=0),
    date_from: date | None = None,
    date_to: date | None = None,
    sort_by: Literal[
        "order_date", "order_number", "status", "estimated_total", "created_at"
    ] = "order_date",
    sort_order: Literal["asc", "desc"] = "desc",
) -> PageResponse[SalesOrderResponse]:
    if date_from is not None and date_to is not None and date_to < date_from:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="date_to cannot precede date_from",
        )
    return _list_orders(
        session,
        user,
        page=page,
        page_size=page_size,
        search=search,
        order_status=order_status,
        customer_id=customer_id,
        date_from=date_from,
        date_to=date_to,
        sort_by=sort_by,
        sort_order=sort_order,
    )


@router.get("/my-orders", response_model=PageResponse[SalesOrderResponse])
def my_orders(
    user: OrderCreator,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    order_status: SalesOrderStatus | None = Query(default=None, alias="status"),
    date_from: date | None = None,
    date_to: date | None = None,
    sort_by: Literal[
        "order_date", "order_number", "status", "estimated_total", "created_at"
    ] = "order_date",
    sort_order: Literal["asc", "desc"] = "desc",
) -> PageResponse[SalesOrderResponse]:
    if user.role != UserRole.SALESMAN.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This endpoint is for salesmen",
        )
    if date_from is not None and date_to is not None and date_to < date_from:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="date_to cannot precede date_from",
        )
    return _list_orders(
        session,
        user,
        page=page,
        page_size=page_size,
        search=search,
        order_status=order_status,
        customer_id=None,
        date_from=date_from,
        date_to=date_to,
        sort_by=sort_by,
        sort_order=sort_order,
    )


@router.get("/pending", response_model=PageResponse[SalesOrderResponse])
def pending_orders(
    user: OrderApprover,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
) -> PageResponse[SalesOrderResponse]:
    return _list_orders(
        session,
        user,
        page=page,
        page_size=page_size,
        search=search,
        order_status=None,
        customer_id=None,
        date_from=None,
        date_to=None,
        sort_by="created_at",
        sort_order="asc",
        pending_only=True,
    )


@router.get("/stock-availability", response_model=PageResponse[StockAvailabilityResponse])
def stock_availability(
    _user: ProductReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
) -> PageResponse[StockAvailabilityResponse]:
    items, total = list_stock_availability(
        session, page=page, page_size=page_size, search=search
    )
    return PageResponse[StockAvailabilityResponse](
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/{order_id}", response_model=SalesOrderResponse)
def get_order(
    order_id: int,
    user: OrderReader,
    session: Annotated[Session, Depends(get_db_session)],
) -> SalesOrderResponse:
    _require_reader(user)
    try:
        order = load_sales_order(session, order_id)
        if (
            user.role == UserRole.SALESMAN.value
            and order.salesman_id != user.id
        ):
            raise SalesOrderNotFoundError("Sales order not found")
        return sales_order_response(order)
    except SalesOrderNotFoundError as exc:
        _map_service_error(exc)


@router.patch("/{order_id}", response_model=SalesOrderResponse)
def patch_order(
    order_id: int,
    request: SalesOrderUpdateRequest,
    actor: OrderCreator,
    session: Annotated[Session, Depends(get_db_session)],
) -> SalesOrderResponse:
    try:
        return update_sales_order(session, order_id, actor, request)
    except (
        SalesOrderConflictError,
        SalesOrderNotFoundError,
        SalesOrderValidationError,
    ) as exc:
        _map_service_error(exc)


@router.post("/{order_id}/submit", response_model=SalesOrderResponse)
def submit_order(
    order_id: int,
    actor: OrderCreator,
    session: Annotated[Session, Depends(get_db_session)],
) -> SalesOrderResponse:
    try:
        return submit_sales_order(session, order_id, actor)
    except (
        SalesOrderConflictError,
        SalesOrderNotFoundError,
        SalesOrderValidationError,
    ) as exc:
        _map_service_error(exc)


@router.post("/{order_id}/review", response_model=SalesOrderResponse)
def review_order(
    order_id: int,
    actor: OrderApprover,
    session: Annotated[Session, Depends(get_db_session)],
) -> SalesOrderResponse:
    try:
        return review_sales_order(session, order_id, actor)
    except (SalesOrderConflictError, SalesOrderNotFoundError) as exc:
        _map_service_error(exc)


@router.post("/{order_id}/approve", response_model=SalesOrderResponse)
def approve_order(
    order_id: int,
    actor: OrderApprover,
    session: Annotated[Session, Depends(get_db_session)],
) -> SalesOrderResponse:
    try:
        return approve_sales_order(session, order_id, actor)
    except (
        SalesOrderConflictError,
        SalesOrderNotFoundError,
        SalesOrderStockShortageError,
        SalesOrderValidationError,
    ) as exc:
        _map_service_error(exc)


@router.post("/{order_id}/reject", response_model=SalesOrderResponse)
def reject_order(
    order_id: int,
    request: SalesOrderReasonRequest,
    actor: OrderApprover,
    session: Annotated[Session, Depends(get_db_session)],
) -> SalesOrderResponse:
    try:
        return reject_sales_order(session, order_id, actor, request.reason)
    except (SalesOrderConflictError, SalesOrderNotFoundError) as exc:
        _map_service_error(exc)


@router.post("/{order_id}/cancel", response_model=SalesOrderResponse)
def cancel_order(
    order_id: int,
    request: SalesOrderReasonRequest,
    actor: OrderReader,
    session: Annotated[Session, Depends(get_db_session)],
) -> SalesOrderResponse:
    if actor.role not in {
        UserRole.ADMIN.value,
        UserRole.SALESMAN.value,
    }:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )
    try:
        return cancel_sales_order(
            session,
            order_id,
            actor,
            request.reason,
            may_cancel_any=actor.role == UserRole.ADMIN.value,
        )
    except (
        SalesOrderConflictError,
        SalesOrderNotFoundError,
        SalesOrderValidationError,
    ) as exc:
        _map_service_error(exc)


@router.get(
    "/{order_id}/approval-history",
    response_model=list[SalesOrderStatusHistoryResponse],
)
def approval_history(
    order_id: int,
    _actor: OrderApprover,
    session: Annotated[Session, Depends(get_db_session)],
) -> list[SalesOrderStatusHistoryResponse]:
    try:
        return list_sales_order_status_history(session, order_id)
    except SalesOrderNotFoundError as exc:
        _map_service_error(exc)
