from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.permissions import Permission, require_permissions
from app.db.session import get_db_session
from app.models import Supplier, User
from app.schemas.master_data import (
    PageResponse,
    StatusUpdateRequest,
    SupplierCreateRequest,
    SupplierResponse,
    SupplierUpdateRequest,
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
)

router = APIRouter()
SupplierReader = Annotated[
    User, Depends(require_permissions(Permission.VIEW_SUPPLIERS))
]
SupplierManager = Annotated[
    User, Depends(require_permissions(Permission.MANAGE_SUPPLIERS))
]


def _values_from_request(request: SupplierCreateRequest) -> dict[str, object]:
    values = request.model_dump()
    values["supplier_code"] = request.supplier_code
    values["email"] = str(request.email).lower() if request.email is not None else None
    return values


def _values_from_record(record: Supplier) -> dict[str, object]:
    return {
        "name": record.name,
        "supplier_code": record.supplier_code,
        "contact_person": record.contact_person,
        "phone": record.phone,
        "email": record.email,
        "address": record.address,
        "city": record.city,
        "state": record.state,
        "pincode": record.pincode,
        "gstin": record.gstin,
        "state_code": record.state_code,
    }


def _response(record: Supplier) -> SupplierResponse:
    return SupplierResponse.model_validate(record)


def _raise_conflict() -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="A supplier with the same code or GSTIN already exists",
    ) from None


@router.post("/", response_model=SupplierResponse, status_code=status.HTTP_201_CREATED)
def create_supplier(
    request: SupplierCreateRequest,
    _admin: SupplierManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> SupplierResponse:
    try:
        ensure_unique_value(session, Supplier, "supplier_code", request.supplier_code)
        ensure_unique_value(session, Supplier, "gstin", request.gstin)
        record = Supplier(**_values_from_request(request))
        session.add(record)
        return _response(
            commit_record(
                session,
                record,
                actor_id=_admin.id,
                audit_action="created",
                audit_entity_type="supplier",
            )
        )
    except MasterDataConflictError:
        _raise_conflict()


@router.get("/", response_model=PageResponse[SupplierResponse])
def list_suppliers(
    _reader: SupplierReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    is_active: bool | None = None,
    state_code: Annotated[str | None, Query(pattern=r"^[0-9]{2}$")] = None,
    sort_by: Literal["name", "supplier_code", "created_at"] = "name",
    sort_order: Literal["asc", "desc"] = "asc",
) -> PageResponse[SupplierResponse]:
    statement = select(Supplier)
    if is_active is not None:
        statement = statement.where(Supplier.is_active.is_(is_active))
    if state_code is not None:
        statement = statement.where(Supplier.state_code == state_code)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                Supplier.name.ilike(pattern),
                Supplier.supplier_code.ilike(pattern),
                Supplier.phone.ilike(pattern),
                Supplier.email.ilike(pattern),
                Supplier.gstin.ilike(pattern),
            )
        )

    sort_columns = {
        "name": Supplier.name,
        "supplier_code": Supplier.supplier_code,
        "created_at": Supplier.created_at,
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
    return PageResponse[SupplierResponse](
        items=[_response(record) for record in records],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.get("/{supplier_id}", response_model=SupplierResponse)
def get_supplier(
    supplier_id: int,
    _reader: SupplierReader,
    session: Annotated[Session, Depends(get_db_session)],
) -> SupplierResponse:
    try:
        return _response(get_record_or_raise(session, Supplier, supplier_id))
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Supplier not found",
        ) from None


@router.patch("/{supplier_id}", response_model=SupplierResponse)
def update_supplier(
    supplier_id: int,
    request: SupplierUpdateRequest,
    _admin: SupplierManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> SupplierResponse:
    try:
        record = get_record_or_raise(session, Supplier, supplier_id)
        before_data = master_data_audit_snapshot(record)
        merged_values = _values_from_record(record)
        merged_values.update(request.model_dump(exclude_unset=True))
        validated = validate_merged_payload(SupplierCreateRequest, merged_values)
        ensure_unique_value(
            session,
            Supplier,
            "supplier_code",
            validated.supplier_code,
            record.id,
        )
        ensure_unique_value(
            session,
            Supplier,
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
                audit_entity_type="supplier",
                before_data=before_data,
            )
        )
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Supplier not found",
        ) from None
    except MasterDataConflictError:
        _raise_conflict()


@router.patch("/{supplier_id}/status", response_model=SupplierResponse)
def update_supplier_status(
    supplier_id: int,
    request: StatusUpdateRequest,
    _admin: SupplierManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> SupplierResponse:
    try:
        record = get_record_or_raise(session, Supplier, supplier_id)
        before_data = master_data_audit_snapshot(record)
        record.is_active = request.is_active
        return _response(
            commit_record(
                session,
                record,
                actor_id=_admin.id,
                audit_action="status_changed",
                audit_entity_type="supplier",
                before_data=before_data,
            )
        )
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Supplier not found",
        ) from None
