from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.permissions import Permission, require_permissions
from app.db.session import get_db_session
from app.models import Product, User, UserRole
from app.schemas.master_data import (
    PageResponse,
    ProductCreateRequest,
    ProductResponse,
    ProductUpdateRequest,
    StatusUpdateRequest,
)
from app.services.master_data_service import (
    MasterDataConflictError,
    MasterDataNotFoundError,
    commit_record,
    ensure_unique_value,
    get_record_or_raise,
    master_data_audit_snapshot,
    paginate_records,
    validate_merged_payload,
    visible_active_filter,
)

router = APIRouter()
ProductReader = Annotated[
    User, Depends(require_permissions(Permission.VIEW_PRODUCTS))
]
ProductManager = Annotated[
    User, Depends(require_permissions(Permission.MANAGE_PRODUCTS))
]
ACTIVE_ONLY_ROLES = frozenset(
    {UserRole.SALESMAN, UserRole.PRODUCTION_SUPERVISOR}
)


def _values_from_request(request: ProductCreateRequest) -> dict[str, object]:
    values = request.model_dump()
    values["unit_of_measure"] = request.unit_of_measure.value
    values["min_stock_alert_quantity"] = values.pop(
        "minimum_stock_alert_quantity"
    )
    return values


def _values_from_record(record: Product) -> dict[str, object]:
    return {
        "name": record.name,
        "product_code": record.product_code,
        "description": record.description,
        "category": record.category,
        "pack_size_g": record.pack_size_g,
        "unit_of_measure": record.unit_of_measure,
        "selling_price": record.selling_price,
        "gst_rate": record.gst_rate,
        "barcode": record.barcode,
        "minimum_stock_alert_quantity": record.min_stock_alert_quantity,
    }


def _response(record: Product) -> ProductResponse:
    return ProductResponse.model_validate(record)


def _visible_record(record: Product, current_user: User) -> Product:
    if (
        current_user.role in {role.value for role in ACTIVE_ONLY_ROLES}
        and not record.is_active
    ):
        raise MasterDataNotFoundError
    return record


def _raise_conflict() -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="A product with the same code or barcode already exists",
    ) from None


@router.post("/", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
def create_product(
    request: ProductCreateRequest,
    _admin: ProductManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> ProductResponse:
    try:
        ensure_unique_value(session, Product, "product_code", request.product_code)
        ensure_unique_value(session, Product, "barcode", request.barcode)
        record = Product(**_values_from_request(request))
        session.add(record)
        return _response(
            commit_record(
                session,
                record,
                actor_id=_admin.id,
                audit_action="created",
                audit_entity_type="product",
            )
        )
    except MasterDataConflictError:
        _raise_conflict()


@router.get("/", response_model=PageResponse[ProductResponse])
def list_products(
    current_user: ProductReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    is_active: bool | None = None,
    category: Annotated[str | None, Query(max_length=100)] = None,
    sort_by: Literal[
        "name", "product_code", "category", "selling_price", "created_at"
    ] = "name",
    sort_order: Literal["asc", "desc"] = "asc",
) -> PageResponse[ProductResponse]:
    active_filter = visible_active_filter(
        current_user, is_active, ACTIVE_ONLY_ROLES
    )
    statement = select(Product)
    if active_filter is not None:
        statement = statement.where(Product.is_active.is_(active_filter))
    if category:
        statement = statement.where(Product.category.ilike(category.strip()))
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                Product.name.ilike(pattern),
                Product.product_code.ilike(pattern),
                Product.category.ilike(pattern),
                Product.barcode.ilike(pattern),
            )
        )

    sort_columns = {
        "name": Product.name,
        "product_code": Product.product_code,
        "category": Product.category,
        "selling_price": Product.selling_price,
        "created_at": Product.created_at,
    }
    records, total = paginate_records(
        session,
        statement,
        sort_columns[sort_by],
        sort_order,
        page,
        page_size,
    )
    pages = (total + page_size - 1) // page_size
    return PageResponse[ProductResponse](
        items=[_response(record) for record in records],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.get("/{product_id}", response_model=ProductResponse)
def get_product(
    product_id: int,
    current_user: ProductReader,
    session: Annotated[Session, Depends(get_db_session)],
) -> ProductResponse:
    try:
        record = get_record_or_raise(session, Product, product_id)
        return _response(_visible_record(record, current_user))
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        ) from None


@router.patch("/{product_id}", response_model=ProductResponse)
def update_product(
    product_id: int,
    request: ProductUpdateRequest,
    _admin: ProductManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> ProductResponse:
    try:
        record = get_record_or_raise(session, Product, product_id)
        before_data = master_data_audit_snapshot(record)
        merged_values = _values_from_record(record)
        merged_values.update(request.model_dump(exclude_unset=True))
        validated = validate_merged_payload(ProductCreateRequest, merged_values)
        ensure_unique_value(
            session,
            Product,
            "product_code",
            validated.product_code,
            record.id,
        )
        ensure_unique_value(
            session,
            Product,
            "barcode",
            validated.barcode,
            record.id,
        )
        for field_name, value in _values_from_request(validated).items():
            setattr(record, field_name, value)
        return _response(
            commit_record(
                session,
                record,
                actor_id=_admin.id,
                audit_action="updated",
                audit_entity_type="product",
                before_data=before_data,
            )
        )
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        ) from None
    except MasterDataConflictError:
        _raise_conflict()


@router.patch("/{product_id}/status", response_model=ProductResponse)
def update_product_status(
    product_id: int,
    request: StatusUpdateRequest,
    _admin: ProductManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> ProductResponse:
    try:
        record = get_record_or_raise(session, Product, product_id)
        before_data = master_data_audit_snapshot(record)
        record.is_active = request.is_active
        return _response(
            commit_record(
                session,
                record,
                actor_id=_admin.id,
                audit_action="status_changed",
                audit_entity_type="product",
                before_data=before_data,
            )
        )
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        ) from None
