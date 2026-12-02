from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.permissions import Permission, require_permissions
from app.db.session import get_db_session
from app.models import MaterialUnit, RawMaterial, User, UserRole
from app.schemas.master_data import (
    PageResponse,
    RawMaterialCreateRequest,
    RawMaterialResponse,
    RawMaterialUpdateRequest,
    StatusUpdateRequest,
)
from app.services.master_data_service import (
    MasterDataConflictError,
    MasterDataNotFoundError,
    commit_record,
    current_stock,
    current_stock_for_materials,
    ensure_active_supplier,
    ensure_unique_value,
    get_record_or_raise,
    master_data_audit_snapshot,
    paginate_records,
    validate_merged_payload,
    visible_active_filter,
)

router = APIRouter()
RawMaterialReader = Annotated[
    User, Depends(require_permissions(Permission.VIEW_RAW_MATERIALS))
]
RawMaterialManager = Annotated[
    User, Depends(require_permissions(Permission.MANAGE_RAW_MATERIALS))
]
ACTIVE_ONLY_ROLES = frozenset({UserRole.PRODUCTION_SUPERVISOR})


def _values_from_request(
    request: RawMaterialCreateRequest,
) -> dict[str, object]:
    values = request.model_dump()
    values["base_unit"] = request.base_unit.value
    values["reorder_level"] = values.pop("minimum_stock_alert_quantity")
    return values


def _values_from_record(record: RawMaterial) -> dict[str, object]:
    return {
        "name": record.name,
        "material_code": record.material_code,
        "category": record.category,
        "base_unit": record.base_unit,
        "description": record.description,
        "minimum_stock_alert_quantity": record.reorder_level,
        "preferred_supplier_id": record.preferred_supplier_id,
    }


def _response(record: RawMaterial, session: Session) -> RawMaterialResponse:
    response = RawMaterialResponse.model_validate(record)
    return response.model_copy(
        update={"current_stock": current_stock(session, record.id)}
    )


def _visible_record(record: RawMaterial, current_user: User) -> RawMaterial:
    if (
        current_user.role in {role.value for role in ACTIVE_ONLY_ROLES}
        and not record.is_active
    ):
        raise MasterDataNotFoundError
    return record


def _raise_conflict() -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="A raw material with the same code already exists",
    ) from None


@router.post(
    "/",
    response_model=RawMaterialResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_raw_material(
    request: RawMaterialCreateRequest,
    _admin: RawMaterialManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> RawMaterialResponse:
    try:
        ensure_unique_value(
            session, RawMaterial, "material_code", request.material_code
        )
        ensure_active_supplier(session, request.preferred_supplier_id)
        record = RawMaterial(**_values_from_request(request))
        session.add(record)
        saved = commit_record(
            session,
            record,
            actor_id=_admin.id,
            audit_action="created",
            audit_entity_type="raw_material",
        )
        return _response(saved, session)
    except MasterDataConflictError:
        _raise_conflict()


@router.get("/", response_model=PageResponse[RawMaterialResponse])
def list_raw_materials(
    current_user: RawMaterialReader,
    session: Annotated[Session, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    is_active: bool | None = None,
    category: Annotated[str | None, Query(max_length=100)] = None,
    base_unit: MaterialUnit | None = None,
    sort_by: Literal[
        "name", "material_code", "category", "base_unit", "created_at"
    ] = "name",
    sort_order: Literal["asc", "desc"] = "asc",
) -> PageResponse[RawMaterialResponse]:
    active_filter = visible_active_filter(
        current_user, is_active, ACTIVE_ONLY_ROLES
    )
    statement = select(RawMaterial)
    if active_filter is not None:
        statement = statement.where(RawMaterial.is_active.is_(active_filter))
    if category:
        statement = statement.where(RawMaterial.category.ilike(category.strip()))
    if base_unit is not None:
        statement = statement.where(RawMaterial.base_unit == base_unit.value)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                RawMaterial.name.ilike(pattern),
                RawMaterial.material_code.ilike(pattern),
                RawMaterial.category.ilike(pattern),
            )
        )

    sort_columns = {
        "name": RawMaterial.name,
        "material_code": RawMaterial.material_code,
        "category": RawMaterial.category,
        "base_unit": RawMaterial.base_unit,
        "created_at": RawMaterial.created_at,
    }
    records, total = paginate_records(
        session,
        statement,
        sort_columns[sort_by],
        sort_order,
        page,
        page_size,
    )
    stock_by_material = current_stock_for_materials(
        session, [record.id for record in records]
    )
    pages = (total + page_size - 1) // page_size
    items = [
        RawMaterialResponse.model_validate(record).model_copy(
            update={
                "current_stock": stock_by_material.get(
                    record.id, Decimal("0")
                )
            }
        )
        for record in records
    ]
    return PageResponse[RawMaterialResponse](
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.get("/{material_id}", response_model=RawMaterialResponse)
def get_raw_material(
    material_id: int,
    current_user: RawMaterialReader,
    session: Annotated[Session, Depends(get_db_session)],
) -> RawMaterialResponse:
    try:
        record = get_record_or_raise(session, RawMaterial, material_id)
        return _response(_visible_record(record, current_user), session)
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Raw material not found",
        ) from None


@router.patch("/{material_id}", response_model=RawMaterialResponse)
def update_raw_material(
    material_id: int,
    request: RawMaterialUpdateRequest,
    _admin: RawMaterialManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> RawMaterialResponse:
    try:
        record = get_record_or_raise(session, RawMaterial, material_id)
        before_data = master_data_audit_snapshot(record)
        merged_values = _values_from_record(record)
        merged_values.update(request.model_dump(exclude_unset=True))
        validated = validate_merged_payload(
            RawMaterialCreateRequest, merged_values
        )
        ensure_unique_value(
            session,
            RawMaterial,
            "material_code",
            validated.material_code,
            record.id,
        )
        if "preferred_supplier_id" in request.model_fields_set:
            ensure_active_supplier(session, validated.preferred_supplier_id)
        for field_name, value in _values_from_request(validated).items():
            setattr(record, field_name, value)
        saved = commit_record(
            session,
            record,
            actor_id=_admin.id,
            audit_action="updated",
            audit_entity_type="raw_material",
            before_data=before_data,
        )
        return _response(saved, session)
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Raw material not found",
        ) from None
    except MasterDataConflictError:
        _raise_conflict()


@router.patch("/{material_id}/status", response_model=RawMaterialResponse)
def update_raw_material_status(
    material_id: int,
    request: StatusUpdateRequest,
    _admin: RawMaterialManager,
    session: Annotated[Session, Depends(get_db_session)],
) -> RawMaterialResponse:
    try:
        record = get_record_or_raise(session, RawMaterial, material_id)
        before_data = master_data_audit_snapshot(record)
        record.is_active = request.is_active
        saved = commit_record(
            session,
            record,
            actor_id=_admin.id,
            audit_action="status_changed",
            audit_entity_type="raw_material",
            before_data=before_data,
        )
        return _response(saved, session)
    except MasterDataNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Raw material not found",
        ) from None
