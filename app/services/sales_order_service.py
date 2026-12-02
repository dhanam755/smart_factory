from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models import (
    AuditLog,
    Customer,
    Product,
    ReservationAction,
    SalesOrder,
    SalesOrderItem,
    SalesOrderReservation,
    SalesOrderStatus,
    SalesOrderStatusHistory,
    StockLedgerEntry,
    User,
)
from app.schemas.master_data import FACTORY_STATE_CODE
from app.schemas.sales import (
    SalesOrderCreateRequest,
    SalesOrderItemInput,
    SalesOrderItemResponse,
    SalesOrderResponse,
    SalesOrderStatusHistoryResponse,
    SalesOrderUpdateRequest,
    StockAvailabilityResponse,
)

CENT = Decimal("0.01")


class SalesOrderNotFoundError(Exception):
    pass


class SalesOrderConflictError(Exception):
    pass


class SalesOrderValidationError(Exception):
    pass


class SalesOrderStockShortageError(Exception):
    def __init__(self, shortages: list[StockAvailabilityResponse]) -> None:
        self.shortages = shortages
        super().__init__("Insufficient finished-goods stock")


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _decimal(value: Decimal | int) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _audit(
    session: Session,
    actor: User,
    order_id: int,
    action: str,
    before: dict[str, object] | None,
    after: dict[str, object],
) -> None:
    session.add(
        AuditLog(
            actor_id=actor.id,
            action=action,
            entity_type="sales_order",
            entity_id=str(order_id),
            before_data=before,
            after_data=after,
        )
    )


def _commit(session: Session) -> None:
    try:
        session.flush()
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise SalesOrderConflictError(
            "The order conflicts with an existing record; refresh and try again"
        ) from exc


def _order_statement():
    return (
        select(SalesOrder)
        .options(
            joinedload(SalesOrder.customer),
            joinedload(SalesOrder.salesman),
            selectinload(SalesOrder.items).joinedload(SalesOrderItem.product),
        )
    )


def load_sales_order(session: Session, order_id: int) -> SalesOrder:
    order = session.scalar(
        _order_statement().where(SalesOrder.id == order_id)
    )
    if order is None:
        raise SalesOrderNotFoundError("Sales order not found")
    return order


def sales_order_response(order: SalesOrder) -> SalesOrderResponse:
    return SalesOrderResponse(
        id=order.id,
        order_number=order.order_number,
        customer_id=order.customer_id,
        customer_name=order.customer.name,
        customer_state_code=order.customer_state_code,
        customer_gstin=order.customer_gstin,
        salesman_id=order.salesman_id,
        salesman_name=order.salesman.full_name,
        order_date=order.order_date,
        requested_delivery_date=order.requested_delivery_date,
        status=SalesOrderStatus(order.status),
        notes=order.notes,
        rejection_reason=order.rejection_reason,
        taxable_amount=order.taxable_amount,
        cgst_amount=order.cgst_amount,
        sgst_amount=order.sgst_amount,
        igst_amount=order.igst_amount,
        estimated_total=order.estimated_total,
        created_at=order.created_at,
        updated_at=order.updated_at,
        items=[
            SalesOrderItemResponse(
                id=item.id,
                product_id=item.product_id,
                product_code=item.product.product_code,
                product_name=item.product.name,
                quantity=item.quantity,
                unit=item.unit,
                unit_price=item.unit_price,
                discount_amount=item.discount_amount,
                gst_rate=item.gst_rate,
                taxable_amount=item.taxable_amount,
                cgst_amount=item.cgst_amount,
                sgst_amount=item.sgst_amount,
                igst_amount=item.igst_amount,
                estimated_total=item.estimated_total,
            )
            for item in order.items
        ],
    )


def _active_customer(session: Session, customer_id: int) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None or not customer.is_active:
        raise SalesOrderValidationError("Customer must exist and be active")
    return customer


def _active_products(
    session: Session, items: list[SalesOrderItemInput]
) -> dict[int, Product]:
    product_ids = sorted({item.product_id for item in items})
    products = {
        product.id: product
        for product in session.scalars(
            select(Product).where(Product.id.in_(product_ids))
        )
    }
    if len(products) != len(product_ids):
        raise SalesOrderValidationError("One or more products do not exist")
    if any(not product.is_active for product in products.values()):
        raise SalesOrderValidationError("All ordered products must be active")
    return products


def _build_item(
    order_id: int,
    item_input: SalesOrderItemInput,
    product: Product,
    customer_state_code: str,
) -> SalesOrderItem:
    gross_amount = _money(item_input.quantity * product.selling_price)
    if item_input.discount_amount > gross_amount:
        raise SalesOrderValidationError(
            f"Discount cannot exceed the line amount for {product.name}"
        )
    taxable_amount = _money(gross_amount - item_input.discount_amount)
    tax_amount = _money(taxable_amount * product.gst_rate / Decimal("100"))
    if customer_state_code == FACTORY_STATE_CODE:
        cgst_amount = _money(tax_amount / Decimal("2"))
        sgst_amount = tax_amount - cgst_amount
        igst_amount = Decimal("0.00")
    else:
        cgst_amount = Decimal("0.00")
        sgst_amount = Decimal("0.00")
        igst_amount = tax_amount
    estimated_total = taxable_amount + cgst_amount + sgst_amount + igst_amount
    return SalesOrderItem(
        order_id=order_id,
        product_id=product.id,
        quantity=item_input.quantity,
        unit=product.unit_of_measure,
        unit_price=product.selling_price,
        discount_amount=item_input.discount_amount,
        gst_rate=product.gst_rate,
        taxable_amount=taxable_amount,
        cgst_amount=cgst_amount,
        sgst_amount=sgst_amount,
        igst_amount=igst_amount,
        estimated_total=estimated_total,
    )


def _replace_items(
    session: Session,
    order: SalesOrder,
    item_inputs: list[SalesOrderItemInput],
) -> None:
    products = _active_products(session, item_inputs)
    for existing in list(order.items):
        session.delete(existing)
    session.flush()
    session.expire(order, ["items"])
    for item_input in item_inputs:
        order.items.append(
            _build_item(
                order.id,
                item_input,
                products[item_input.product_id],
                order.customer_state_code,
            )
        )
    _update_totals(order)


def _update_totals(order: SalesOrder) -> None:
    order.taxable_amount = sum(
        (item.taxable_amount for item in order.items), Decimal("0.00")
    )
    order.cgst_amount = sum(
        (item.cgst_amount for item in order.items), Decimal("0.00")
    )
    order.sgst_amount = sum(
        (item.sgst_amount for item in order.items), Decimal("0.00")
    )
    order.igst_amount = sum(
        (item.igst_amount for item in order.items), Decimal("0.00")
    )
    order.estimated_total = sum(
        (item.estimated_total for item in order.items), Decimal("0.00")
    )


def _order_snapshot(order: SalesOrder) -> dict[str, object]:
    return {
        "order_number": order.order_number,
        "customer_id": order.customer_id,
        "status": order.status,
        "item_count": len(order.items),
        "estimated_total": str(order.estimated_total),
    }


def create_sales_order(
    session: Session, actor: User, request: SalesOrderCreateRequest
) -> SalesOrderResponse:
    customer = _active_customer(session, request.customer_id)
    order = SalesOrder(
        order_number=f"SO-{request.order_date:%Y%m%d}-{uuid4().hex[:8].upper()}",
        customer_id=customer.id,
        salesman_id=actor.id,
        order_date=request.order_date,
        requested_delivery_date=request.requested_delivery_date,
        customer_state_code=customer.state_code,
        customer_gstin=customer.gstin,
        status=SalesOrderStatus.DRAFT.value,
        notes=request.notes,
    )
    session.add(order)
    session.flush()
    _replace_items(session, order, request.items)
    session.add(
        SalesOrderStatusHistory(
            order_id=order.id,
            previous_status=None,
            new_status=SalesOrderStatus.DRAFT.value,
            actor_id=actor.id,
        )
    )
    _audit(
        session,
        actor,
        order.id,
        "created",
        None,
        _order_snapshot(order),
    )
    _commit(session)
    return sales_order_response(load_sales_order(session, order.id))


def update_sales_order(
    session: Session,
    order_id: int,
    actor: User,
    request: SalesOrderUpdateRequest,
) -> SalesOrderResponse:
    order = load_sales_order(session, order_id)
    if order.salesman_id != actor.id:
        raise SalesOrderNotFoundError("Sales order not found")
    if order.status != SalesOrderStatus.DRAFT.value:
        raise SalesOrderConflictError("Only draft orders can be edited")
    values = request.model_dump(exclude_unset=True)
    if "customer_id" in values and request.items is None:
        raise SalesOrderValidationError(
            "Customer changes must include the order items to refresh tax"
        )
    merged_order_date = request.order_date or order.order_date
    merged_delivery_date = (
        request.requested_delivery_date
        if "requested_delivery_date" in values
        else order.requested_delivery_date
    )
    if (
        merged_delivery_date is not None
        and merged_delivery_date < merged_order_date
    ):
        raise SalesOrderValidationError(
            "Requested delivery date cannot precede order date"
        )
    before = _order_snapshot(order)
    if "customer_id" in values:
        customer = _active_customer(session, request.customer_id or 0)
        order.customer_id = customer.id
        order.customer_state_code = customer.state_code
        order.customer_gstin = customer.gstin
    if "order_date" in values:
        order.order_date = request.order_date
    if "requested_delivery_date" in values:
        order.requested_delivery_date = request.requested_delivery_date
    if "notes" in values:
        order.notes = request.notes
    if request.items is not None:
        _replace_items(session, order, request.items)
    _audit(
        session,
        actor,
        order.id,
        "updated",
        before,
        _order_snapshot(order),
    )
    _commit(session)
    return sales_order_response(load_sales_order(session, order.id))


def _lock_order(session: Session, order_id: int) -> SalesOrder:
    order = session.scalar(
        select(SalesOrder)
        .where(SalesOrder.id == order_id)
        .with_for_update()
    )
    if order is None:
        raise SalesOrderNotFoundError("Sales order not found")
    return order


def _record_status_transition(
    session: Session,
    order_id: int,
    actor: User,
    current: SalesOrderStatus,
    new: SalesOrderStatus,
    reason: str | None = None,
) -> None:
    session.add(
        SalesOrderStatusHistory(
            order_id=order_id,
            previous_status=current.value,
            new_status=new.value,
            actor_id=actor.id,
            reason=reason,
        )
    )
    _audit(
        session,
        actor,
        order_id,
        "status_changed",
        {"status": current.value},
        {"status": new.value, "reason": reason},
    )


def submit_sales_order(
    session: Session, order_id: int, actor: User
) -> SalesOrderResponse:
    order = _lock_order(session, order_id)
    if order.salesman_id != actor.id:
        raise SalesOrderNotFoundError("Sales order not found")
    if order.status != SalesOrderStatus.DRAFT.value:
        raise SalesOrderConflictError("Only draft orders can be submitted")
    if not session.scalar(
        select(SalesOrderItem.id).where(SalesOrderItem.order_id == order.id).limit(1)
    ):
        raise SalesOrderValidationError("An order must contain at least one product")
    _record_status_transition(
        session,
        order.id,
        actor,
        SalesOrderStatus.DRAFT,
        SalesOrderStatus.SUBMITTED,
    )
    order.status = SalesOrderStatus.SUBMITTED.value
    _commit(session)
    return sales_order_response(load_sales_order(session, order.id))


def review_sales_order(
    session: Session, order_id: int, actor: User
) -> SalesOrderResponse:
    order = _lock_order(session, order_id)
    if order.status == SalesOrderStatus.UNDER_REVIEW.value:
        return sales_order_response(load_sales_order(session, order.id))
    if order.status != SalesOrderStatus.SUBMITTED.value:
        raise SalesOrderConflictError("Only submitted orders can enter review")
    _record_status_transition(
        session,
        order.id,
        actor,
        SalesOrderStatus.SUBMITTED,
        SalesOrderStatus.UNDER_REVIEW,
    )
    order.status = SalesOrderStatus.UNDER_REVIEW.value
    _commit(session)
    return sales_order_response(load_sales_order(session, order.id))


def _stock_queries():
    physical_stock = (
        select(
            StockLedgerEntry.product_id.label("product_id"),
            func.coalesce(func.sum(StockLedgerEntry.quantity_delta), 0).label(
                "physical_stock"
            ),
        )
        .where(StockLedgerEntry.product_id.is_not(None))
        .group_by(StockLedgerEntry.product_id)
        .subquery()
    )
    reservation_balance = (
        select(
            SalesOrderReservation.product_id.label("product_id"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            SalesOrderReservation.action
                            == ReservationAction.RESERVE.value,
                            SalesOrderReservation.quantity,
                        ),
                        else_=-SalesOrderReservation.quantity,
                    )
                ),
                0,
            ).label("reserved_stock"),
        )
        .group_by(SalesOrderReservation.product_id)
        .subquery()
    )
    return physical_stock, reservation_balance


def _availability_rows(
    session: Session,
    product_ids: list[int] | None = None,
    search: str | None = None,
):
    physical_stock, reservation_balance = _stock_queries()
    statement = (
        select(
            Product,
            func.coalesce(physical_stock.c.physical_stock, 0),
            func.coalesce(reservation_balance.c.reserved_stock, 0),
        )
        .outerjoin(physical_stock, physical_stock.c.product_id == Product.id)
        .outerjoin(
            reservation_balance,
            reservation_balance.c.product_id == Product.id,
        )
        .where(Product.is_active.is_(True))
    )
    if product_ids is not None:
        statement = statement.where(Product.id.in_(product_ids))
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        statement = statement.where(
            or_(Product.name.ilike(pattern), Product.product_code.ilike(pattern))
        )
    return statement


def list_stock_availability(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    search: str | None = None,
) -> tuple[list[StockAvailabilityResponse], int]:
    statement = _availability_rows(session, search=search)
    total = session.scalar(
        select(func.count()).select_from(statement.order_by(None).subquery())
    ) or 0
    rows = session.execute(
        statement.order_by(Product.name, Product.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return (
        [
            StockAvailabilityResponse(
                product_id=product.id,
                product_code=product.product_code,
                product_name=product.name,
                unit=product.unit_of_measure,
                physical_stock=_decimal(physical),
                reserved_stock=_decimal(reserved),
                available_stock=_decimal(physical) - _decimal(reserved),
            )
            for product, physical, reserved in rows
        ],
        total,
    )


def _lock_products(session: Session, product_ids: list[int]) -> dict[int, Product]:
    products = {
        product.id: product
        for product in session.scalars(
            select(Product)
            .where(Product.id.in_(product_ids))
            .order_by(Product.id)
            .with_for_update()
        )
    }
    if len(products) != len(set(product_ids)):
        raise SalesOrderValidationError("An order product no longer exists")
    if any(not product.is_active for product in products.values()):
        raise SalesOrderValidationError(
            "An ordered product is inactive and cannot be approved"
        )
    return products


def approve_sales_order(
    session: Session, order_id: int, actor: User
) -> SalesOrderResponse:
    order = _lock_order(session, order_id)
    if order.status == SalesOrderStatus.APPROVED.value:
        return sales_order_response(load_sales_order(session, order.id))
    if order.status not in {
        SalesOrderStatus.SUBMITTED.value,
        SalesOrderStatus.UNDER_REVIEW.value,
    }:
        raise SalesOrderConflictError("Only pending orders can be approved")
    product_ids = sorted({item.product_id for item in order.items})
    products = _lock_products(session, product_ids)
    rows = session.execute(_availability_rows(session, product_ids))
    availability = {
        product.id: (product, _decimal(physical), _decimal(reserved))
        for product, physical, reserved in rows
    }
    shortages: list[StockAvailabilityResponse] = []
    for item in order.items:
        product = products[item.product_id]
        physical, reserved = availability[item.product_id][1:]
        available = physical - reserved
        if item.quantity > available:
            shortages.append(
                StockAvailabilityResponse(
                    product_id=product.id,
                    product_code=product.product_code,
                    product_name=product.name,
                    unit=product.unit_of_measure,
                    physical_stock=physical,
                    reserved_stock=reserved,
                    available_stock=available,
                    requested_quantity=item.quantity,
                    shortage=item.quantity - available,
                )
            )
    if shortages:
        raise SalesOrderStockShortageError(shortages)

    for item in order.items:
        session.add(
            SalesOrderReservation(
                order_id=order.id,
                order_item_id=item.id,
                product_id=item.product_id,
                action=ReservationAction.RESERVE.value,
                quantity=item.quantity,
                source_reference=f"order:{order.id}:item:{item.id}:reserve",
                created_by_id=actor.id,
            )
        )
    previous_status = SalesOrderStatus(order.status)
    order.rejection_reason = None
    order.status = SalesOrderStatus.APPROVED.value
    _record_status_transition(
        session,
        order.id,
        actor,
        previous_status,
        SalesOrderStatus.APPROVED,
    )
    _commit(session)
    return sales_order_response(load_sales_order(session, order.id))


def reject_sales_order(
    session: Session, order_id: int, actor: User, reason: str
) -> SalesOrderResponse:
    order = _lock_order(session, order_id)
    if order.status == SalesOrderStatus.REJECTED.value:
        return sales_order_response(load_sales_order(session, order.id))
    if order.status not in {
        SalesOrderStatus.SUBMITTED.value,
        SalesOrderStatus.UNDER_REVIEW.value,
    }:
        raise SalesOrderConflictError("Only pending orders can be rejected")
    previous_status = SalesOrderStatus(order.status)
    order.rejection_reason = reason
    order.status = SalesOrderStatus.REJECTED.value
    _record_status_transition(
        session,
        order.id,
        actor,
        previous_status,
        SalesOrderStatus.REJECTED,
        reason,
    )
    _commit(session)
    return sales_order_response(load_sales_order(session, order.id))


def cancel_sales_order(
    session: Session,
    order_id: int,
    actor: User,
    reason: str,
    *,
    may_cancel_any: bool,
) -> SalesOrderResponse:
    order = _lock_order(session, order_id)
    if not may_cancel_any and order.salesman_id != actor.id:
        raise SalesOrderNotFoundError("Sales order not found")
    if order.status == SalesOrderStatus.CANCELLED.value:
        return sales_order_response(load_sales_order(session, order.id))
    allowed = {
        SalesOrderStatus.DRAFT.value,
        SalesOrderStatus.SUBMITTED.value,
        SalesOrderStatus.UNDER_REVIEW.value,
        SalesOrderStatus.APPROVED.value,
    }
    if order.status not in allowed:
        raise SalesOrderConflictError("This order can no longer be cancelled")
    previous_status = SalesOrderStatus(order.status)
    if previous_status == SalesOrderStatus.APPROVED:
        product_ids = sorted({item.product_id for item in order.items})
        _lock_products(session, product_ids)
        for item in order.items:
            reserve = session.scalar(
                select(SalesOrderReservation).where(
                    SalesOrderReservation.order_item_id == item.id,
                    SalesOrderReservation.action == ReservationAction.RESERVE.value,
                )
            )
            release_exists = session.scalar(
                select(SalesOrderReservation.id).where(
                    SalesOrderReservation.order_item_id == item.id,
                    SalesOrderReservation.action == ReservationAction.RELEASE.value,
                )
            )
            if reserve is not None and release_exists is None:
                session.add(
                    SalesOrderReservation(
                        order_id=order.id,
                        order_item_id=item.id,
                        product_id=item.product_id,
                        action=ReservationAction.RELEASE.value,
                        quantity=reserve.quantity,
                        source_reference=f"order:{order.id}:item:{item.id}:release",
                        created_by_id=actor.id,
                        reason=reason,
                    )
                )
    order.status = SalesOrderStatus.CANCELLED.value
    _record_status_transition(
        session,
        order.id,
        actor,
        previous_status,
        SalesOrderStatus.CANCELLED,
        reason,
    )
    _commit(session)
    return sales_order_response(load_sales_order(session, order.id))


def list_sales_order_status_history(
    session: Session, order_id: int
) -> list[SalesOrderStatusHistoryResponse]:
    if session.get(SalesOrder, order_id) is None:
        raise SalesOrderNotFoundError("Sales order not found")
    rows = session.scalars(
        select(SalesOrderStatusHistory)
        .where(SalesOrderStatusHistory.order_id == order_id)
        .options(joinedload(SalesOrderStatusHistory.actor))
        .order_by(SalesOrderStatusHistory.changed_at, SalesOrderStatusHistory.id)
    )
    return [
        SalesOrderStatusHistoryResponse(
            id=row.id,
            previous_status=(
                SalesOrderStatus(row.previous_status)
                if row.previous_status is not None
                else None
            ),
            new_status=SalesOrderStatus(row.new_status),
            actor_id=row.actor_id,
            actor_name=row.actor.full_name if row.actor is not None else None,
            reason=row.reason,
            changed_at=row.changed_at,
        )
        for row in rows
    ]
