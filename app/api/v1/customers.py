from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.permissions import Permission, require_permissions
from app.db.session import get_db_session
from app.models import Customer, CustomerType, User, UserRole
from app.schemas.master_data import (
    CustomerCreateRequest,
    CustomerResponse,
    CustomerUpdateRequest,
    PageResponse,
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
CustomerReader = Annotated[
    User, Depends(require_permissions(Permission.VIEW_CUSTOMERS))
]
CustomerManager = Annotated[
    User, Depends(require_permissions(Permission.MANAGE_CUSTOMERS))
]
ACTIVE_ONLY_ROLES = frozenset({UserRole.SALESMAN})


def _values_from_request(request: CustomerCreateRequest) -> dict[str, object]:
    values = request.model_dump()
    values["customer_type"] = request.customer_type.value
    values["email"] = str(request.email).lower() if request.email is not None else None
    values["address"] = values.pop("billing_address")
    return values


def _values_from_record(record: Customer) -> dict[str, object]:
    return {
        "name": record.name,
        "customer_code": record.customer_code,
        "contact_person": record.contact_person,
        "phone": record.phone,
        "email": record.email,
        "billing_address": record.address,
        "shipping_address": record.shipping_address,
        "city": record.city,
        "state": record.state,
        "pincode": record.pincode,
        "gstin": record.gstin,
        "customer_type": record.customer_type,
        "state_code": record.state_code,
    }


def _response(record: Customer) -> CustomerResponse:
    return CustomerResponse.model_validate(record)


def _visible_record(record: Customer, current_user: User) -> Customer:
    if current_user.role == UserRole.SALESMAN.value and not record.is_active:
        raise MasterDataNotFoundError
    return record


def _raise_conflict() -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="A customer with the same code or GSTIN already exists",
    ) from None


@router.post("/", response_model=CustomerResponse, status_code=status.HTTP_201_CREATED)
def create_customer(
    request: CustomerCreateRequest,
    _admin: CustomerManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> CustomerResponse:
    try:
        ensure_unique_value(session, Customer, "customer_code", request.customer_code)
        ensure_unique_value(session, Customer, "gstin", request.gstin)
        record = Customer(**_values_from_request(request))
        session.add(record)
        return _response(
            commit_record(
                session,
                record,
                actor_id=_admin.id,
                audit_action="created",
                audit_entity_type="customer",
            )
        )
    except MasterDataConflictError:
        _raise_conflict()


@router.get("/", response_model=PageResponse[CustomerResponse])
def list_customers(
    current_user: CustomerReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    is_active: bool | None = None,
    customer_type: CustomerType | None = None,
    state_code: Annotated[str | None, Query(pattern=r"^[0-9]{2}$")] = None,
    sort_by: Literal["name", "customer_code", "created_at"] = "name",
    sort_order: Literal["asc", "desc"] = "asc",
) -> PageResponse[CustomerResponse]:
    active_filter = visible_active_filter(
        current_user, is_active, ACTIVE_ONLY_ROLES
    )
    statement = select(Customer)
    if active_filter is not None:
        statement = statement.where(Customer.is_active.is_(active_filter))
    if customer_type is not None:
        statement = statement.where(Customer.customer_type == customer_type.value)
    if state_code is not None:
        statement = statement.where(Customer.state_code == state_code)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                Customer.name.ilike(pattern),
                Customer.customer_code.ilike(pattern),
                Customer.phone.ilike(pattern),
                Customer.email.ilike(pattern),
                Customer.gstin.ilike(pattern),
            )
        )

    sort_columns = {
        "name": Customer.name,
        "customer_code": Customer.customer_code,
        "created_at": Customer.created_at,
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
    return PageResponse[CustomerResponse](
        items=[_response(record) for record in records],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.get("/{customer_id}", response_model=CustomerResponse)
def get_customer(
    customer_id: int,
    current_user: CustomerReader,
    session: Annotated[Session, Depends(get_db_session)],
) -> CustomerResponse:
    try:
        record = get_record_or_raise(session, Customer, customer_id)
        return _response(_visible_record(record, current_user))
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found",
        ) from None


@router.patch("/{customer_id}", response_model=CustomerResponse)
def update_customer(
    customer_id: int,
    request: CustomerUpdateRequest,
    _admin: CustomerManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> CustomerResponse:
    try:
        record = get_record_or_raise(session, Customer, customer_id)
        before_data = master_data_audit_snapshot(record)
        merged_values = _values_from_record(record)
        merged_values.update(request.model_dump(exclude_unset=True))
        validated = validate_merged_payload(CustomerCreateRequest, merged_values)
        ensure_unique_value(
            session,
            Customer,
            "customer_code",
            validated.customer_code,
            record.id,
        )
        ensure_unique_value(
            session,
            Customer,
            "gstin",
            validated.gstin,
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
                audit_entity_type="customer",
                before_data=before_data,
            )
        )
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found",
        ) from None
    except MasterDataConflictError:
        _raise_conflict()


@router.patch("/{customer_id}/status", response_model=CustomerResponse)
def update_customer_status(
    customer_id: int,
    request: StatusUpdateRequest,
    _admin: CustomerManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> CustomerResponse:
    try:
        record = get_record_or_raise(session, Customer, customer_id)
        before_data = master_data_audit_snapshot(record)
        record.is_active = request.is_active
        return _response(
            commit_record(
                session,
                record,
                actor_id=_admin.id,
                audit_action="status_changed",
                audit_entity_type="customer",
                before_data=before_data,
            )
        )
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found",
        ) from None
