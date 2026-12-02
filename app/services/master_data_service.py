from decimal import Decimal
from typing import Any, TypeVar

from fastapi import HTTPException, status
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement, Select

from app.db.base import Base
from app.models import AuditLog, StockLedgerEntry, Supplier, User, UserRole

RecordT = TypeVar("RecordT", bound=Base)
SchemaT = TypeVar("SchemaT", bound=BaseModel)


class MasterDataNotFoundError(Exception):
    pass


class MasterDataConflictError(Exception):
    pass


def validate_merged_payload(
    schema: type[SchemaT],
    values: dict[str, object],
) -> SchemaT:
    try:
        return schema.model_validate(values)
    except ValidationError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="One or more fields are invalid or inconsistent",
        ) from None


def get_record_or_raise(
    session: Session,
    model: type[RecordT],
    record_id: int,
) -> RecordT:
    record = session.get(model, record_id)
    if record is None:
        raise MasterDataNotFoundError
    return record


def paginate_records(
    session: Session,
    statement: Select[tuple[RecordT]],
    sort_expression: ColumnElement[Any],
    sort_order: str,
    page: int,
    page_size: int,
) -> tuple[list[RecordT], int]:
    total = session.scalar(
        select(func.count()).select_from(statement.order_by(None).subquery())
    )
    order_expression = (
        sort_expression.asc() if sort_order == "asc" else sort_expression.desc()
    )
    records = list(
        session.scalars(
            statement.order_by(order_expression)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return records, total or 0


def master_data_audit_snapshot(record: Base) -> dict[str, object]:
    code = next(
        getattr(record, field_name)
        for field_name in (
            "customer_code",
            "product_code",
            "material_code",
            "supplier_code",
        )
        if hasattr(record, field_name)
    )
    return {
        "code": code,
        "name": getattr(record, "name"),
        "is_active": getattr(record, "is_active"),
    }


def commit_record(
    session: Session,
    record: RecordT,
    *,
    actor_id: int | None = None,
    audit_action: str | None = None,
    audit_entity_type: str | None = None,
    before_data: dict[str, object] | None = None,
) -> RecordT:
    try:
        session.flush()
        if audit_action is not None and audit_entity_type is not None:
            if actor_id is None:
                raise ValueError("An audit actor is required for master-data changes")
            session.add(
                AuditLog(
                    actor_id=actor_id,
                    action=audit_action,
                    entity_type=audit_entity_type,
                    entity_id=str(record.id),
                    before_data=before_data,
                    after_data=master_data_audit_snapshot(record),
                )
            )
        session.commit()
        session.refresh(record)
    except IntegrityError:
        session.rollback()
        raise MasterDataConflictError from None
    return record


def ensure_unique_value(
    session: Session,
    model: type[RecordT],
    field_name: str,
    value: str | None,
    record_id: int | None = None,
) -> None:
    if value is None:
        return
    column = getattr(model, field_name)
    statement = select(model.id).where(column == value)
    if record_id is not None:
        statement = statement.where(model.id != record_id)
    if session.scalar(statement) is not None:
        raise MasterDataConflictError


def ensure_active_supplier(
    session: Session,
    preferred_supplier_id: int | None,
) -> None:
    if preferred_supplier_id is None:
        return
    supplier = session.get(Supplier, preferred_supplier_id)
    if supplier is None or not supplier.is_active:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Preferred supplier must identify an active supplier",
        )


def visible_active_filter(
    current_user: User,
    requested_is_active: bool | None,
    roles_with_active_only: frozenset[UserRole],
) -> bool | None:
    if current_user.role not in {role.value for role in roles_with_active_only}:
        return requested_is_active
    if requested_is_active is False:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your role can view active master data only",
        )
    return True


def current_stock(
    session: Session,
    raw_material_id: int,
) -> Decimal:
    balance = session.scalar(
        select(func.coalesce(func.sum(StockLedgerEntry.quantity_delta), 0)).where(
            StockLedgerEntry.raw_material_id == raw_material_id
        )
    )
    return Decimal(balance or 0)


def current_stock_for_materials(
    session: Session,
    raw_material_ids: list[int],
) -> dict[int, Decimal]:
    if not raw_material_ids:
        return {}
    rows = session.execute(
        select(
            StockLedgerEntry.raw_material_id,
            func.sum(StockLedgerEntry.quantity_delta),
        )
        .where(StockLedgerEntry.raw_material_id.in_(raw_material_ids))
        .group_by(StockLedgerEntry.raw_material_id)
    )
    return {
        material_id: Decimal(quantity)
        for material_id, quantity in rows
        if material_id is not None
    }
