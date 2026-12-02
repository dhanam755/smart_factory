from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models import (
    AuditLog,
    BillOfMaterial,
    BOMItem,
    BOMStatus,
    Overhead,
    Product,
    ProductionRun,
    ProductionRunMaterial,
    ProductionRunStatus,
    RawMaterial,
    StockLedgerEntry,
    StockMovementType,
    User,
)
from app.schemas.production import (
    ActualMaterialInput,
    BOMCreateRequest,
    BOMItemInput,
    BOMResponse,
    BOMUpdateRequest,
    ProductionRunCompleteRequest,
    ProductionRunCreateRequest,
    ProductionRunMaterialResponse,
    ProductionRunResponse,
)

CENT = Decimal("0.01")
THREE_DP = Decimal("0.001")
TWO_DP = Decimal("0.01")


class ProductionNotFoundError(Exception):
    pass


class ProductionConflictError(Exception):
    pass


class ProductionValidationError(Exception):
    pass


def _round_money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _commit(session: Session) -> None:
    try:
        session.flush()
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise ProductionConflictError(
            "The operation conflicts with an existing BOM or production record"
        ) from exc


def _flush(session: Session) -> None:
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise ProductionConflictError(
            "The operation conflicts with an existing BOM or production record"
        ) from exc


def _audit(
    session: Session,
    actor: User,
    entity_type: str,
    entity_id: int,
    action: str,
    before: dict[str, object] | None,
    after: dict[str, object],
) -> None:
    session.add(
        AuditLog(
            actor_id=actor.id,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id),
            before_data=before,
            after_data=after,
        )
    )


def _bom_snapshot(bom: BillOfMaterial) -> dict[str, object]:
    return {
        "bom_code": bom.bom_code,
        "product_id": bom.product_id,
        "version": bom.version,
        "status": bom.status,
        "item_count": len(bom.items),
    }


def _run_snapshot(run: ProductionRun) -> dict[str, object]:
    return {
        "run_number": run.run_number,
        "bom_id": run.bom_id,
        "status": run.status,
        "planned_output_quantity": str(run.planned_output_quantity),
        "good_output_quantity": str(run.good_output_quantity),
    }


def _load_bom(session: Session, bom_id: int) -> BillOfMaterial:
    bom = session.scalar(
        select(BillOfMaterial)
        .where(BillOfMaterial.id == bom_id)
        .options(
            selectinload(BillOfMaterial.product),
            selectinload(BillOfMaterial.items).selectinload(BOMItem.raw_material),
        )
    )
    if bom is None:
        raise ProductionNotFoundError("BOM not found")
    return bom


def load_bom(session: Session, bom_id: int) -> BillOfMaterial:
    return _load_bom(session, bom_id)


def _load_run(session: Session, run_id: int) -> ProductionRun:
    run = session.scalar(
        select(ProductionRun)
        .where(ProductionRun.id == run_id)
        .options(
            selectinload(ProductionRun.product),
            selectinload(ProductionRun.bom),
            selectinload(ProductionRun.material_consumptions).selectinload(
                ProductionRunMaterial.raw_material
            ),
        )
    )
    if run is None:
        raise ProductionNotFoundError("Production run not found")
    return run


def load_production_run(session: Session, run_id: int) -> ProductionRun:
    return _load_run(session, run_id)


def _active_product(session: Session, product_id: int) -> Product:
    product = session.get(Product, product_id)
    if product is None or not product.is_active:
        raise ProductionValidationError("Finished product must exist and be active")
    return product


def _bom_materials(
    session: Session,
    items: list[BOMItemInput],
) -> dict[int, RawMaterial]:
    material_ids = sorted({item.raw_material_id for item in items})
    materials = {
        material.id: material
        for material in session.scalars(
            select(RawMaterial)
            .where(RawMaterial.id.in_(material_ids))
            .order_by(RawMaterial.id)
        )
    }
    if len(materials) != len(material_ids):
        raise ProductionValidationError("One or more raw materials do not exist")
    for item in items:
        material = materials[item.raw_material_id]
        if not material.is_active:
            raise ProductionValidationError(
                f"Raw material {material.material_code} must be active"
            )
        if item.unit.value != material.base_unit:
            raise ProductionValidationError(
                f"Unit for {material.material_code} must be {material.base_unit}"
            )
    return materials


def _set_bom_items(
    session: Session,
    bom: BillOfMaterial,
    items: list[BOMItemInput],
) -> None:
    materials = _bom_materials(session, items)
    for existing in list(bom.items):
        session.delete(existing)
    bom.items.clear()
    for item in items:
        material = materials[item.raw_material_id]
        bom.items.append(
            BOMItem(
                raw_material_id=material.id,
                quantity=item.quantity,
                unit=material.base_unit,
            )
        )


def bom_response(bom: BillOfMaterial) -> BOMResponse:
    return BOMResponse(
        id=bom.id,
        bom_code=bom.bom_code,
        name=bom.name,
        product_id=bom.product_id,
        product_code=bom.product.product_code,
        product_name=bom.product.name,
        version=bom.version,
        batch_size=bom.batch_size,
        output_quantity=bom.output_quantity,
        unit=bom.unit,
        effective_from=bom.effective_from,
        status=bom.status,
        is_active=bom.is_active,
        created_by_id=bom.created_by_id,
        created_at=bom.created_at,
        updated_at=bom.updated_at,
        notes=bom.notes,
        items=[
            {
                "id": item.id,
                "raw_material_id": item.raw_material_id,
                "material_code": item.raw_material.material_code,
                "material_name": item.raw_material.name,
                "quantity": item.quantity,
                "unit": item.unit,
            }
            for item in bom.items
        ],
    )


def create_bom(
    session: Session,
    request: BOMCreateRequest,
    actor: User,
) -> BillOfMaterial:
    product = _active_product(session, request.product_id)
    if request.unit.value != product.unit_of_measure:
        raise ProductionValidationError(
            f"BOM output unit must be {product.unit_of_measure}"
        )
    version = request.version
    if version is None:
        version = (
            session.scalar(
                select(func.max(BillOfMaterial.version)).where(
                    BillOfMaterial.product_id == product.id
                )
            )
            or 0
        ) + 1
    bom = BillOfMaterial(
        bom_code=request.bom_code,
        name=request.name,
        product_id=product.id,
        version=version,
        batch_size=request.batch_size,
        output_quantity=request.output_quantity,
        unit=product.unit_of_measure,
        effective_from=request.effective_from,
        status=BOMStatus.DRAFT.value,
        is_active=False,
        created_by_id=actor.id,
        notes=request.notes,
    )
    _set_bom_items(session, bom, request.items)
    session.add(bom)
    _flush(session)
    _audit(
        session,
        actor,
        "bom",
        bom.id,
        "created",
        None,
        _bom_snapshot(bom),
    )
    _commit(session)
    return _load_bom(session, bom.id)


def update_bom(
    session: Session,
    bom_id: int,
    request: BOMUpdateRequest,
    actor: User,
) -> BillOfMaterial:
    bom = session.scalar(
        select(BillOfMaterial)
        .where(BillOfMaterial.id == bom_id)
        .with_for_update()
    )
    if bom is None:
        raise ProductionNotFoundError("BOM not found")
    if bom.status != BOMStatus.DRAFT.value:
        raise ProductionConflictError(
            "Only draft BOMs may be edited; create a new version for changes"
        )
    before = _bom_snapshot(bom)
    if "bom_code" in request.model_fields_set:
        bom.bom_code = request.bom_code or bom.bom_code
    if "name" in request.model_fields_set:
        bom.name = request.name or bom.name
    if "batch_size" in request.model_fields_set:
        bom.batch_size = request.batch_size or bom.batch_size
    if "output_quantity" in request.model_fields_set:
        bom.output_quantity = request.output_quantity or bom.output_quantity
    if "effective_from" in request.model_fields_set:
        bom.effective_from = request.effective_from or bom.effective_from
    if "notes" in request.model_fields_set:
        bom.notes = request.notes
    if request.unit is not None and request.unit.value != bom.product.unit_of_measure:
        raise ProductionValidationError(
            f"BOM output unit must be {bom.product.unit_of_measure}"
        )
    if request.items is not None:
        _set_bom_items(session, bom, request.items)
    _audit(
        session,
        actor,
        "bom",
        bom.id,
        "updated",
        before,
        _bom_snapshot(bom),
    )
    _commit(session)
    return _load_bom(session, bom.id)


def activate_bom(
    session: Session, bom_id: int, actor: User
) -> BillOfMaterial:
    bom = session.scalar(
        select(BillOfMaterial)
        .where(BillOfMaterial.id == bom_id)
        .with_for_update()
        .options(selectinload(BillOfMaterial.items))
    )
    if bom is None:
        raise ProductionNotFoundError("BOM not found")
    if bom.status == BOMStatus.ACTIVE.value:
        raise ProductionConflictError("BOM is already active")
    if not bom.items:
        raise ProductionValidationError("A BOM requires at least one material")
    product = _active_product(session, bom.product_id)
    if bom.effective_from > datetime.now(timezone.utc).date():
        raise ProductionValidationError("BOM effective date cannot be in the future")
    for item in bom.items:
        material = item.raw_material or session.get(RawMaterial, item.raw_material_id)
        if material is None or not material.is_active:
            raise ProductionValidationError(
                "Every BOM material must exist and be active before activation"
            )
        if item.unit != material.base_unit:
            raise ProductionValidationError(
                f"Unit for {material.material_code} must be {material.base_unit}"
            )
    existing_active = list(
        session.scalars(
            select(BillOfMaterial)
            .where(
                BillOfMaterial.product_id == product.id,
                BillOfMaterial.status == BOMStatus.ACTIVE.value,
                BillOfMaterial.id != bom.id,
            )
            .order_by(BillOfMaterial.id)
            .with_for_update()
        )
    )
    before = _bom_snapshot(bom)
    for active_bom in existing_active:
        active_before = _bom_snapshot(active_bom)
        active_bom.status = BOMStatus.INACTIVE.value
        active_bom.is_active = False
        _audit(
            session,
            actor,
            "bom",
            active_bom.id,
            "deactivated_by_new_version",
            active_before,
            _bom_snapshot(active_bom),
        )
    bom.status = BOMStatus.ACTIVE.value
    bom.is_active = True
    _audit(
        session,
        actor,
        "bom",
        bom.id,
        "activated",
        before,
        _bom_snapshot(bom),
    )
    _commit(session)
    return _load_bom(session, bom.id)


def deactivate_bom(
    session: Session, bom_id: int, actor: User
) -> BillOfMaterial:
    bom = session.scalar(
        select(BillOfMaterial)
        .where(BillOfMaterial.id == bom_id)
        .with_for_update()
    )
    if bom is None:
        raise ProductionNotFoundError("BOM not found")
    if bom.status != BOMStatus.ACTIVE.value:
        raise ProductionConflictError("Only active BOMs may be deactivated")
    before = _bom_snapshot(bom)
    bom.status = BOMStatus.INACTIVE.value
    bom.is_active = False
    _audit(
        session,
        actor,
        "bom",
        bom.id,
        "deactivated",
        before,
        _bom_snapshot(bom),
    )
    _commit(session)
    return _load_bom(session, bom.id)


def _round_quantity(value: Decimal) -> Decimal:
    return value.quantize(THREE_DP, rounding=ROUND_HALF_UP)


def _run_number(production_date) -> str:
    return f"PRD-{production_date:%Y%m%d}-{uuid4().hex[:8].upper()}"


def production_run_response(run: ProductionRun) -> ProductionRunResponse:
    completed = run.status == ProductionRunStatus.COMPLETED.value
    yield_percentage = (
        (run.good_output_quantity / run.planned_output_quantity * Decimal("100"))
        .quantize(TWO_DP, rounding=ROUND_HALF_UP)
        if completed and run.planned_output_quantity > 0
        else None
    )
    yield_variance = (
        yield_percentage - Decimal("100.00")
        if yield_percentage is not None
        else None
    )
    materials = []
    for item in run.material_consumptions:
        total_cost = (
            _round_money(item.actual_quantity * item.unit_cost)
            if item.unit_cost is not None
            else Decimal("0.00")
        )
        materials.append(
            ProductionRunMaterialResponse(
                id=item.id,
                raw_material_id=item.raw_material_id,
                material_code=item.raw_material.material_code,
                material_name=item.raw_material.name,
                planned_quantity=item.planned_quantity,
                actual_quantity=item.actual_quantity,
                damaged_quantity=item.damaged_quantity,
                unit=item.unit,
                unit_cost=item.unit_cost,
                total_cost=total_cost,
                variance_quantity=item.actual_quantity - item.planned_quantity,
            )
        )
    return ProductionRunResponse(
        id=run.id,
        run_number=run.run_number,
        bom_id=run.bom_id,
        bom_code=run.bom.bom_code,
        bom_version=run.bom.version,
        product_id=run.product_id,
        product_code=run.product.product_code,
        product_name=run.product.name,
        unit=run.product.unit_of_measure,
        production_date=run.production_date,
        planned_output_quantity=run.planned_output_quantity,
        good_output_quantity=run.good_output_quantity,
        rejected_output_quantity=run.rejected_output_quantity,
        yield_percentage=yield_percentage,
        yield_variance_percentage=yield_variance,
        status=run.status,
        started_at=run.started_at,
        completed_at=run.completed_at,
        created_by_id=run.created_by_id,
        completed_by_id=run.completed_by_id,
        material_cost=run.material_cost,
        labour_cost=run.labour_cost,
        utilities_cost=run.utilities_cost,
        total_production_cost=run.total_production_cost,
        cost_per_good_unit=run.cost_per_good_unit,
        notes=run.notes,
        created_at=run.created_at,
        updated_at=run.updated_at,
        materials=materials,
    )


def create_production_run(
    session: Session,
    request: ProductionRunCreateRequest,
    actor: User,
) -> ProductionRun:
    bom = _load_bom(session, request.bom_id)
    if bom.status != BOMStatus.ACTIVE.value or not bom.is_active:
        raise ProductionValidationError("Production runs require an active BOM")
    if request.production_date < bom.effective_from:
        raise ProductionValidationError(
            "Production date cannot precede the BOM effective date"
        )
    product = _active_product(session, bom.product_id)
    if not bom.items:
        raise ProductionValidationError("An active BOM must contain materials")
    run = ProductionRun(
        run_number=request.run_number or _run_number(request.production_date),
        product_id=product.id,
        bom_id=bom.id,
        production_date=request.production_date,
        planned_output_quantity=request.planned_output_quantity,
        good_output_quantity=Decimal("0"),
        rejected_output_quantity=Decimal("0"),
        status=ProductionRunStatus.PLANNED.value,
        created_by_id=actor.id,
        notes=request.notes,
    )
    for bom_item in bom.items:
        planned_quantity = _round_quantity(
            bom_item.quantity
            * request.planned_output_quantity
            / bom.batch_size
        )
        run.material_consumptions.append(
            ProductionRunMaterial(
                raw_material_id=bom_item.raw_material_id,
                planned_quantity=planned_quantity,
                actual_quantity=Decimal("0"),
                damaged_quantity=Decimal("0"),
                unit=bom_item.unit,
            )
        )
    session.add(run)
    _flush(session)
    _audit(
        session,
        actor,
        "production_run",
        run.id,
        "created",
        None,
        _run_snapshot(run),
    )
    _commit(session)
    return _load_run(session, run.id)


def _locked_run(session: Session, run_id: int) -> ProductionRun:
    run = session.scalar(
        select(ProductionRun)
        .where(ProductionRun.id == run_id)
        .with_for_update()
    )
    if run is None:
        raise ProductionNotFoundError("Production run not found")
    return run


def start_production_run(
    session: Session, run_id: int, actor: User
) -> ProductionRun:
    run = _locked_run(session, run_id)
    if run.status != ProductionRunStatus.PLANNED.value:
        raise ProductionConflictError("Only planned production runs can be started")
    before = _run_snapshot(run)
    run.status = ProductionRunStatus.IN_PROGRESS.value
    run.started_at = _now_utc()
    _audit(
        session,
        actor,
        "production_run",
        run.id,
        "started",
        before,
        _run_snapshot(run),
    )
    _commit(session)
    return _load_run(session, run.id)


def _stock_balances(
    session: Session, material_ids: list[int]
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


def _validate_consumptions(
    run: ProductionRun, materials: list[ActualMaterialInput]
) -> dict[int, ActualMaterialInput]:
    run_material_ids = {item.raw_material_id for item in run.material_consumptions}
    request_material_ids = {item.raw_material_id for item in materials}
    if run_material_ids != request_material_ids:
        raise ProductionValidationError(
            "Provide actual consumption for every planned raw material exactly once"
        )
    return {item.raw_material_id: item for item in materials}


def complete_production_run(
    session: Session,
    run_id: int,
    request: ProductionRunCompleteRequest,
    actor: User,
) -> ProductionRun:
    run = _locked_run(session, run_id)
    if run.status != ProductionRunStatus.IN_PROGRESS.value:
        raise ProductionConflictError(
            "Only in-progress production runs can be completed"
        )
    loaded_run = _load_run(session, run.id)
    actual_by_material = _validate_consumptions(
        loaded_run, request.materials
    )
    before = _run_snapshot(loaded_run)
    material_ids = sorted(actual_by_material)
    locked_materials = {
        material.id: material
        for material in session.scalars(
            select(RawMaterial)
            .where(RawMaterial.id.in_(material_ids))
            .order_by(RawMaterial.id)
            .with_for_update()
        )
    }
    if len(locked_materials) != len(material_ids):
        raise ProductionValidationError("A planned raw material no longer exists")
    if any(not material.is_active for material in locked_materials.values()):
        raise ProductionValidationError(
            "All consumed raw materials must remain active"
        )
    latest_movement = session.scalar(
        select(func.max(StockLedgerEntry.movement_at)).where(
            StockLedgerEntry.raw_material_id.in_(material_ids)
        )
    )
    if (
        latest_movement is not None
        and latest_movement.date() > run.production_date
    ):
        raise ProductionConflictError(
            "Production date cannot precede the latest material stock movement"
        )
    if run.production_date > _now_utc().date():
        raise ProductionValidationError(
            "A production run cannot be completed before its production date"
        )

    balances = _stock_balances(session, material_ids)
    posted_at = _now_utc()
    issue_entries: list[StockLedgerEntry] = []
    material_cost = Decimal("0.00")
    for run_item in loaded_run.material_consumptions:
        actual = actual_by_material[run_item.raw_material_id]
        quantity, value = balances.get(
            run_item.raw_material_id, (Decimal("0"), Decimal("0"))
        )
        if actual.actual_quantity > quantity:
            material = locked_materials[run_item.raw_material_id]
            raise ProductionConflictError(
                f"Insufficient stock for {material.material_code}: "
                f"available {quantity} {material.base_unit}, "
                f"requested {actual.actual_quantity}"
            )
        if actual.actual_quantity == 0:
            run_item.actual_quantity = Decimal("0")
            run_item.damaged_quantity = Decimal("0")
            run_item.unit_cost = None
            continue
        if quantity <= 0 or value < 0:
            material = locked_materials[run_item.raw_material_id]
            raise ProductionConflictError(
                f"Cannot value consumption for {material.material_code} "
                "because its ledger balance has no positive quantity and value"
            )
        average_cost = value / quantity
        line_cost = _round_money(actual.actual_quantity * average_cost)
        unit_cost = average_cost.quantize(THREE_DP, rounding=ROUND_HALF_UP)
        material_cost += line_cost
        material = locked_materials[run_item.raw_material_id]
        run_item.actual_quantity = actual.actual_quantity
        run_item.damaged_quantity = actual.damaged_quantity
        run_item.unit_cost = unit_cost
        issue_entries.append(
            StockLedgerEntry(
                raw_material_id=material.id,
                movement_at=posted_at,
                quantity_delta=-actual.actual_quantity,
                unit_cost=unit_cost,
                value_delta=-line_cost,
                unit=material.base_unit,
                movement_type=StockMovementType.PRODUCTION_ISSUE.value,
                source_type="production_run",
                source_id=run.id,
                source_reference=(
                    f"production-run:{run.id}:issue:{material.id}"
                ),
                reference_number=run.run_number,
                created_by_id=actor.id,
                notes="Actual raw-material consumption posted at moving weighted-average cost.",
            )
        )

    material_cost = _round_money(material_cost)
    labour_cost = _round_money(request.labour_cost)
    utilities_cost = _round_money(request.utilities_cost)
    total_cost = material_cost + labour_cost + utilities_cost
    if total_cost <= 0:
        raise ProductionValidationError(
            "Production total cost must be greater than zero to value finished goods"
        )
    product = session.scalar(
        select(Product)
        .where(Product.id == loaded_run.product_id)
        .with_for_update()
    )
    if product is None or not product.is_active:
        raise ProductionValidationError(
            "Finished product must remain active through production completion"
        )

    run_items_by_material = {
        item.raw_material_id: item for item in loaded_run.material_consumptions
    }
    run.good_output_quantity = request.good_output_quantity
    run.rejected_output_quantity = request.rejected_output_quantity
    run.material_cost = material_cost
    run.labour_cost = labour_cost
    run.utilities_cost = utilities_cost
    run.total_production_cost = total_cost
    run.cost_per_good_unit = (
        total_cost / request.good_output_quantity
    ).quantize(THREE_DP, rounding=ROUND_HALF_UP)
    run.completed_at = _now_utc()
    run.completed_by_id = actor.id
    run.status = ProductionRunStatus.COMPLETED.value
    if request.notes:
        run.notes = request.notes

    product_output = StockLedgerEntry(
        product_id=product.id,
        movement_at=posted_at,
        quantity_delta=request.good_output_quantity,
        unit_cost=run.cost_per_good_unit,
        value_delta=total_cost,
        unit=product.unit_of_measure,
        movement_type=StockMovementType.PRODUCTION_OUTPUT.value,
        source_type="production_run",
        source_id=run.id,
        source_reference=f"production-run:{run.id}:output",
        reference_number=run.run_number,
        created_by_id=actor.id,
        notes="Good finished-goods output valued at actual material and conversion cost.",
    )
    session.add_all([*issue_entries, product_output])
    _flush(session)
    after = {
        **_run_snapshot(loaded_run),
        "material_cost": str(material_cost),
        "labour_cost": str(labour_cost),
        "utilities_cost": str(utilities_cost),
        "total_production_cost": str(total_cost),
        "cost_per_good_unit": str(run.cost_per_good_unit),
        "material_consumption": {
            str(material_id): {
                "actual_quantity": str(actual_by_material[material_id].actual_quantity),
                "damaged_quantity": str(actual_by_material[material_id].damaged_quantity),
            }
            for material_id in sorted(run_items_by_material)
        },
    }
    _audit(
        session,
        actor,
        "production_run",
        run.id,
        "completed",
        before,
        after,
    )
    if labour_cost > 0:
        session.add(
            Overhead(
                category="LABOUR",
                description=f"Production labour for {run.run_number}",
                expense_date=run.production_date,
                amount=labour_cost,
                recorded_by_id=actor.id,
                reference=f"production-run:{run.id}:labour",
            )
        )
    if utilities_cost > 0:
        session.add(
            Overhead(
                category="GAS_POWER",
                description=f"Production utilities for {run.run_number}",
                expense_date=run.production_date,
                amount=utilities_cost,
                recorded_by_id=actor.id,
                reference=f"production-run:{run.id}:utilities",
            )
        )
    _commit(session)
    return _load_run(session, run.id)


def cancel_production_run(
    session: Session, run_id: int, actor: User
) -> ProductionRun:
    run = _locked_run(session, run_id)
    if run.status not in {
        ProductionRunStatus.PLANNED.value,
        ProductionRunStatus.IN_PROGRESS.value,
    }:
        raise ProductionConflictError(
            "Only planned or in-progress production runs can be cancelled"
        )
    before = _run_snapshot(run)
    run.status = ProductionRunStatus.CANCELLED.value
    _audit(
        session,
        actor,
        "production_run",
        run.id,
        "cancelled",
        before,
        _run_snapshot(run),
    )
    _commit(session)
    return _load_run(session, run.id)
