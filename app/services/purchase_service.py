from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.models import (
    AuditLog,
    MaterialUnit,
    Purchase,
    PurchaseItem,
    PurchasePaymentStatus,
    PurchaseReceipt,
    PurchaseStatus,
    RawMaterial,
    StockLedgerEntry,
    StockMovementType,
    Supplier,
    User,
)
from app.schemas.purchases import (
    PurchaseCreateRequest,
    PurchaseItemInput,
    PurchaseReceiveRequest,
    PurchaseResponse,
    PurchaseUpdateRequest,
)

CENT = Decimal("0.01")
THREE_DP = Decimal("0.001")
FACTORY_STATE_CODE = "33"


class PurchaseNotFoundError(Exception):
    pass


class PurchaseConflictError(Exception):
    pass


class PurchaseValidationError(Exception):
    pass


def round_money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _tax_parts(
    taxable_amount: Decimal,
    gst_rate: Decimal,
    supplier_state_code: str,
) -> tuple[Decimal, Decimal, Decimal]:
    tax_amount = round_money(taxable_amount * gst_rate / Decimal("100"))
    if supplier_state_code == FACTORY_STATE_CODE:
        cgst = round_money(tax_amount / 2)
        return cgst, tax_amount - cgst, Decimal("0.00")
    return Decimal("0.00"), Decimal("0.00"), tax_amount


def _purchase_number(purchase_date: date) -> str:
    return f"PUR-{purchase_date:%Y%m%d}-{uuid4().hex[:8].upper()}"


def _audit_snapshot(purchase: Purchase) -> dict[str, object]:
    return {
        "purchase_number": purchase.purchase_number,
        "supplier_id": purchase.supplier_id,
        "status": purchase.status,
        "total_amount": str(purchase.total_amount),
    }


def _add_audit(
    session: Session,
    purchase: Purchase,
    actor: User,
    action: str,
    before: dict[str, object] | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_id=actor.id,
            action=action,
            entity_type="purchase",
            entity_id=str(purchase.id),
            before_data=before,
            after_data=_audit_snapshot(purchase),
        )
    )


def _commit(session: Session) -> None:
    try:
        session.flush()
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise PurchaseConflictError from exc


def _flush(session: Session) -> None:
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise PurchaseConflictError from exc


def _get_active_supplier(session: Session, supplier_id: int) -> Supplier:
    supplier = session.get(Supplier, supplier_id)
    if supplier is None:
        raise PurchaseValidationError("Supplier does not exist")
    if not supplier.is_active:
        raise PurchaseValidationError("Supplier must be active")
    return supplier


def _get_active_materials(
    session: Session,
    item_inputs: list[PurchaseItemInput],
) -> dict[int, RawMaterial]:
    material_ids = sorted({item.raw_material_id for item in item_inputs})
    materials = {
        material.id: material
        for material in session.scalars(
            select(RawMaterial)
            .where(RawMaterial.id.in_(material_ids))
            .order_by(RawMaterial.id)
        )
    }
    if len(materials) != len(material_ids):
        raise PurchaseValidationError("One or more raw materials do not exist")
    for item in item_inputs:
        material = materials[item.raw_material_id]
        if not material.is_active:
            raise PurchaseValidationError(
                f"Raw material {material.material_code} must be active"
            )
        if item.unit.value != material.base_unit:
            raise PurchaseValidationError(
                f"Unit for {material.material_code} must be {material.base_unit}"
            )
    return materials


def _populate_items(
    session: Session,
    purchase: Purchase,
    item_inputs: list[PurchaseItemInput],
    supplier: Supplier,
) -> None:
    materials = _get_active_materials(session, item_inputs)
    settings = get_settings()
    taxable_total = Decimal("0.00")
    cgst_total = Decimal("0.00")
    sgst_total = Decimal("0.00")
    igst_total = Decimal("0.00")

    for item_input in item_inputs:
        material = materials[item_input.raw_material_id]
        gst_rate = (
            item_input.gst_rate
            if item_input.gst_rate is not None
            else settings.purchase_default_gst_rate
        )
        taxable = round_money(item_input.quantity * item_input.unit_cost)
        cgst, sgst, igst = _tax_parts(taxable, gst_rate, supplier.state_code)
        item = PurchaseItem(
            raw_material_id=material.id,
            quantity=item_input.quantity,
            received_quantity=Decimal("0"),
            unit=material.base_unit,
            unit_cost=item_input.unit_cost,
            gst_rate=gst_rate,
            taxable_amount=taxable,
            cgst_amount=cgst,
            sgst_amount=sgst,
            igst_amount=igst,
            total_amount=taxable + cgst + sgst + igst,
        )
        purchase.items.append(item)
        taxable_total += taxable
        cgst_total += cgst
        sgst_total += sgst
        igst_total += igst

    purchase.taxable_amount = taxable_total
    purchase.cgst_amount = cgst_total
    purchase.sgst_amount = sgst_total
    purchase.igst_amount = igst_total
    purchase.total_amount = taxable_total + cgst_total + sgst_total + igst_total


def load_purchase(session: Session, purchase_id: int) -> Purchase:
    purchase = session.scalar(
        select(Purchase)
        .where(Purchase.id == purchase_id)
        .options(
            selectinload(Purchase.supplier),
            selectinload(Purchase.items).selectinload(PurchaseItem.raw_material),
        )
    )
    if purchase is None:
        raise PurchaseNotFoundError
    return purchase


def purchase_response(purchase: Purchase) -> PurchaseResponse:
    return PurchaseResponse(
        id=purchase.id,
        purchase_number=purchase.purchase_number,
        supplier_id=purchase.supplier_id,
        supplier_code=purchase.supplier.supplier_code,
        supplier_name=purchase.supplier.name,
        supplier_state_code=purchase.supplier.state_code,
        purchase_date=purchase.purchase_date,
        expected_delivery_date=purchase.expected_delivery_date,
        received_date=purchase.received_date,
        supplier_invoice_number=purchase.supplier_invoice_number,
        status=purchase.status,
        payment_status=purchase.payment_status,
        taxable_amount=purchase.taxable_amount,
        cgst_amount=purchase.cgst_amount,
        sgst_amount=purchase.sgst_amount,
        igst_amount=purchase.igst_amount,
        total_amount=purchase.total_amount,
        notes=purchase.notes,
        created_by_id=purchase.created_by_id,
        approved_by_id=purchase.approved_by_id,
        received_by_id=purchase.received_by_id,
        submitted_at=purchase.submitted_at,
        approved_at=purchase.approved_at,
        cancelled_at=purchase.cancelled_at,
        cancellation_reason=purchase.cancellation_reason,
        created_at=purchase.created_at,
        updated_at=purchase.updated_at,
        items=[
            {
                "id": item.id,
                "raw_material_id": item.raw_material_id,
                "material_code": item.raw_material.material_code,
                "material_name": item.raw_material.name,
                "quantity": item.quantity,
                "received_quantity": item.received_quantity,
                "unit": item.unit,
                "unit_cost": item.unit_cost,
                "gst_rate": item.gst_rate,
                "taxable_amount": item.taxable_amount,
                "cgst_amount": item.cgst_amount,
                "sgst_amount": item.sgst_amount,
                "igst_amount": item.igst_amount,
                "total_amount": item.total_amount,
            }
            for item in purchase.items
        ],
    )


def create_purchase(
    session: Session,
    request: PurchaseCreateRequest,
    actor: User,
) -> Purchase:
    supplier = _get_active_supplier(session, request.supplier_id)
    purchase = Purchase(
        purchase_number=request.purchase_number or _purchase_number(request.purchase_date),
        supplier_id=supplier.id,
        purchase_date=request.purchase_date,
        expected_delivery_date=request.expected_delivery_date,
        supplier_invoice_number=request.supplier_invoice_number,
        status=PurchaseStatus.DRAFT.value,
        payment_status=PurchasePaymentStatus.UNPAID.value,
        created_by_id=actor.id,
        notes=request.notes,
    )
    try:
        _populate_items(session, purchase, request.items, supplier)
    except PurchaseValidationError:
        raise
    session.add(purchase)
    _flush(session)
    _add_audit(session, purchase, actor, "created")
    _commit(session)
    return load_purchase(session, purchase.id)


def update_purchase(
    session: Session,
    purchase_id: int,
    request: PurchaseUpdateRequest,
    actor: User,
) -> Purchase:
    purchase = session.scalar(
        select(Purchase).where(Purchase.id == purchase_id).with_for_update()
    )
    if purchase is None:
        raise PurchaseNotFoundError
    if purchase.status != PurchaseStatus.DRAFT.value:
        raise PurchaseConflictError("Only draft purchases can be edited")
    before = _audit_snapshot(purchase)
    if "items" in request.model_fields_set and request.items is None:
        raise PurchaseValidationError("Purchase items cannot be null")
    supplier_id = (
        request.supplier_id
        if "supplier_id" in request.model_fields_set
        else purchase.supplier_id
    )
    supplier = _get_active_supplier(session, supplier_id)
    purchase_date = request.purchase_date or purchase.purchase_date
    expected_delivery_date = (
        request.expected_delivery_date
        if "expected_delivery_date" in request.model_fields_set
        else purchase.expected_delivery_date
    )
    if expected_delivery_date is not None and expected_delivery_date < purchase_date:
        raise PurchaseValidationError(
            "Expected delivery date cannot precede purchase date"
        )

    purchase.supplier_id = supplier.id
    purchase.purchase_date = purchase_date
    if "expected_delivery_date" in request.model_fields_set:
        purchase.expected_delivery_date = request.expected_delivery_date
    if "supplier_invoice_number" in request.model_fields_set:
        purchase.supplier_invoice_number = request.supplier_invoice_number
    if "notes" in request.model_fields_set:
        purchase.notes = request.notes

    if request.items is not None:
        for item in list(purchase.items):
            session.delete(item)
        purchase.items.clear()
        _populate_items(session, purchase, request.items, supplier)
    else:
        # A supplier state change alters the tax split but not the item prices.
        existing_items = [
            PurchaseItemInput(
                raw_material_id=item.raw_material_id,
                quantity=item.quantity,
                unit=MaterialUnit(item.unit),
                unit_cost=item.unit_cost,
                gst_rate=item.gst_rate,
            )
            for item in purchase.items
        ]
        for item in list(purchase.items):
            session.delete(item)
        purchase.items.clear()
        _populate_items(session, purchase, existing_items, supplier)

    _add_audit(session, purchase, actor, "updated", before)
    _commit(session)
    return load_purchase(session, purchase.id)


def _locked_purchase(session: Session, purchase_id: int) -> Purchase:
    purchase = session.scalar(
        select(Purchase).where(Purchase.id == purchase_id).with_for_update()
    )
    if purchase is None:
        raise PurchaseNotFoundError
    return purchase


def submit_purchase(session: Session, purchase_id: int, actor: User) -> Purchase:
    purchase = _locked_purchase(session, purchase_id)
    if purchase.status != PurchaseStatus.DRAFT.value or not purchase.items:
        raise PurchaseConflictError("Only a non-empty draft can be submitted")
    before = _audit_snapshot(purchase)
    purchase.status = PurchaseStatus.SUBMITTED.value
    purchase.submitted_at = now_utc()
    _add_audit(session, purchase, actor, "submitted", before)
    _commit(session)
    return load_purchase(session, purchase.id)


def approve_purchase(session: Session, purchase_id: int, actor: User) -> Purchase:
    purchase = _locked_purchase(session, purchase_id)
    if purchase.status != PurchaseStatus.SUBMITTED.value:
        raise PurchaseConflictError("Only submitted purchases can be approved")
    before = _audit_snapshot(purchase)
    purchase.status = PurchaseStatus.APPROVED.value
    purchase.approved_by_id = actor.id
    purchase.approved_at = now_utc()
    _add_audit(session, purchase, actor, "approved", before)
    _commit(session)
    return load_purchase(session, purchase.id)


def _receipt_hash(request: PurchaseReceiveRequest) -> str:
    canonical = {
        "receipt_date": request.receipt_date.isoformat(),
        "items": [
            {"item_id": item.item_id, "quantity": str(item.quantity)}
            for item in sorted(request.items, key=lambda row: row.item_id)
        ],
    }
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _current_balances(
    session: Session,
    material_ids: list[int],
) -> dict[int, tuple[Decimal, Decimal]]:
    rows = session.execute(
        select(
            StockLedgerEntry.raw_material_id,
            func.coalesce(func.sum(StockLedgerEntry.quantity_delta), 0),
            func.coalesce(func.sum(StockLedgerEntry.value_delta), 0),
        )
        .where(StockLedgerEntry.raw_material_id.in_(material_ids))
        .group_by(StockLedgerEntry.raw_material_id)
    )
    return {
        material_id: (Decimal(quantity), Decimal(value))
        for material_id, quantity, value in rows
        if material_id is not None
    }


def receive_purchase(
    session: Session,
    purchase_id: int,
    request: PurchaseReceiveRequest,
    actor: User,
) -> Purchase:
    purchase = _locked_purchase(session, purchase_id)
    request_hash = _receipt_hash(request)
    duplicate = session.scalar(
        select(PurchaseReceipt).where(
            PurchaseReceipt.purchase_id == purchase.id,
            PurchaseReceipt.idempotency_key == request.idempotency_key,
        )
    )
    if duplicate is not None:
        if duplicate.request_hash != request_hash:
            raise PurchaseConflictError(
                "Idempotency key was already used with different receipt details"
            )
        return load_purchase(session, purchase.id)

    if purchase.status not in {
        PurchaseStatus.APPROVED.value,
        PurchaseStatus.PARTIALLY_RECEIVED.value,
    }:
        raise PurchaseConflictError(
            "Only approved or partially received purchases can be received"
        )

    items_by_id = {item.id: item for item in purchase.items}
    for receipt_item in request.items:
        item = items_by_id.get(receipt_item.item_id)
        if item is None:
            raise PurchaseValidationError(
                "Receipt item does not belong to this purchase"
            )
        if item.received_quantity + receipt_item.quantity > item.quantity:
            raise PurchaseValidationError(
                f"Received quantity exceeds ordered quantity for {item.raw_material.name}"
            )

    material_ids = sorted(
        {items_by_id[item.item_id].raw_material_id for item in request.items}
    )
    locked_materials = {
        material.id: material
        for material in session.scalars(
            select(RawMaterial)
            .where(RawMaterial.id.in_(material_ids))
            .order_by(RawMaterial.id)
            .with_for_update()
        )
    }
    for material in locked_materials.values():
        if not material.is_active:
            raise PurchaseValidationError(
                f"Raw material {material.material_code} is inactive"
            )

    balances = _current_balances(session, material_ids)
    for material_id in material_ids:
        quantity, _ = balances.get(material_id, (Decimal("0"), Decimal("0")))
        if quantity < 0:
            raise PurchaseConflictError(
                "Cannot receive into an inventory balance that is already negative"
            )

    receipt = PurchaseReceipt(
        purchase_id=purchase.id,
        idempotency_key=request.idempotency_key,
        request_hash=request_hash,
        receipt_date=request.receipt_date,
        received_by_id=actor.id,
    )
    session.add(receipt)
    _flush(session)

    settings = get_settings()
    before = _audit_snapshot(purchase)
    for receipt_item in request.items:
        item = items_by_id[receipt_item.item_id]
        material = locked_materials[item.raw_material_id]
        accepted_taxable = round_money(receipt_item.quantity * item.unit_cost)
        tax_parts = _tax_parts(accepted_taxable, item.gst_rate, purchase.supplier.state_code)
        tax_amount = sum(tax_parts, Decimal("0.00"))
        valuation_value = accepted_taxable + (
            tax_amount if not settings.purchase_gst_recoverable else Decimal("0")
        )
        valuation_unit_cost = (
            (valuation_value / receipt_item.quantity).quantize(
                THREE_DP, rounding=ROUND_HALF_UP
            )
        )
        session.add(
            StockLedgerEntry(
                raw_material_id=material.id,
                movement_at=datetime.combine(
                    request.receipt_date, time.min, tzinfo=timezone.utc
                ),
                quantity_delta=receipt_item.quantity,
                unit_cost=valuation_unit_cost,
                value_delta=valuation_value,
                unit=material.base_unit,
                movement_type=StockMovementType.PURCHASE_RECEIPT.value,
                source_type="purchase_receipt",
                source_id=receipt.id,
                source_reference=f"purchase-receipt:{receipt.id}:item:{item.id}",
                reference_number=purchase.purchase_number,
                created_by_id=actor.id,
                notes=(
                    "Accepted purchase receipt; recoverable GST excluded from inventory value."
                    if settings.purchase_gst_recoverable
                    else "Accepted purchase receipt; non-recoverable GST included in inventory value."
                ),
            )
        )
        item.received_quantity += receipt_item.quantity

    _flush(session)
    remaining = [
        item for item in purchase.items if item.received_quantity < item.quantity
    ]
    purchase.status = (
        PurchaseStatus.PARTIALLY_RECEIVED.value
        if remaining
        else PurchaseStatus.RECEIVED.value
    )
    purchase.received_date = request.receipt_date
    purchase.received_by_id = actor.id
    _add_audit(session, purchase, actor, "materials_received", before)
    _commit(session)
    return load_purchase(session, purchase.id)


def cancel_purchase(
    session: Session,
    purchase_id: int,
    reason: str,
    actor: User,
) -> Purchase:
    purchase = _locked_purchase(session, purchase_id)
    if purchase.status not in {
        PurchaseStatus.DRAFT.value,
        PurchaseStatus.SUBMITTED.value,
        PurchaseStatus.APPROVED.value,
    }:
        raise PurchaseConflictError(
            "A purchase can only be cancelled before any materials are received"
        )
    before = _audit_snapshot(purchase)
    purchase.status = PurchaseStatus.CANCELLED.value
    purchase.cancelled_at = now_utc()
    purchase.cancellation_reason = reason
    _add_audit(session, purchase, actor, "cancelled", before)
    _commit(session)
    return load_purchase(session, purchase.id)
