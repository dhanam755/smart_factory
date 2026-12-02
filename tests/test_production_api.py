from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.base import Base
from app.db.session import get_db_session
from app.main import app
from app.models import (
    ProductionRun,
    RawMaterial,
    StockLedgerEntry,
    User,
    UserRole,
)
from app.seed import seed_benchmark


@pytest.fixture
def production_client(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "phase-seven-test-signing-key-long-enough")
    get_settings.cache_clear()
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )
    with session_factory.begin() as session:
        seed_benchmark(session)
        admin = User(
            username="phase-seven-admin@example.com",
            email="phase-seven-admin@example.com",
            full_name="Phase Seven Admin",
            password_hash=hash_password("Phase-Seven-Test-Password-42!"),
            role=UserRole.ADMIN.value,
            is_active=True,
        )
        supervisor = User(
            username="phase-seven-supervisor@example.com",
            email="phase-seven-supervisor@example.com",
            full_name="Phase Seven Supervisor",
            password_hash=hash_password("Phase-Seven-Test-Password-42!"),
            role=UserRole.PRODUCTION_SUPERVISOR.value,
            is_active=True,
        )
        owner = User(
            username="phase-seven-owner@example.com",
            email="phase-seven-owner@example.com",
            full_name="Phase Seven Owner",
            password_hash=hash_password("Phase-Seven-Test-Password-42!"),
            role=UserRole.OWNER.value,
            is_active=True,
        )
        salesman = User(
            username="phase-seven-sales@example.com",
            email="phase-seven-sales@example.com",
            full_name="Phase Seven Sales",
            password_hash=hash_password("Phase-Seven-Test-Password-42!"),
            role=UserRole.SALESMAN.value,
            is_active=True,
        )
        session.add_all([admin, supervisor, owner, salesman])
        session.flush()
        user_ids = {
            user.role: user.id for user in [admin, supervisor, owner, salesman]
        }

    def override_get_db_session():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_get_db_session
    try:
        with TestClient(app) as client:
            headers = {}
            for role, user_id in user_ids.items():
                with session_factory() as session:
                    user = session.get(User, user_id)
                    assert user is not None
                    token, _ = create_access_token(user.id, user.token_version)
                headers[role] = {"Authorization": f"Bearer {token}"}
            yield client, session_factory, headers
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        engine.dispose()
        get_settings.cache_clear()


def _completion_payload(
    material_ids: dict[str, int],
    *,
    flour: str = "40",
    oil: str = "10.5",
    spice: str = "1.2",
    pouches: str = "194",
    cartons: str = "9",
) -> dict[str, object]:
    return {
        "good_output_quantity": "188",
        "rejected_output_quantity": "0",
        "labour_cost": "1200.00",
        "utilities_cost": "600.00",
        "materials": [
            {
                "raw_material_id": material_ids[code],
                "actual_quantity": quantity,
                "damaged_quantity": damaged,
            }
            for code, quantity, damaged in (
                ("FLOUR", flour, "0"),
                ("OIL", oil, "0"),
                ("SPICE", spice, "0"),
                ("POUCH-200G", pouches, "6"),
                ("CARTON", cartons, "0"),
            )
        ],
    }


def _stock_quantity(session_factory, material_code: str) -> Decimal:
    with session_factory() as session:
        material_id = session.scalar(
            select(RawMaterial.id).where(RawMaterial.material_code == material_code)
        )
        assert material_id is not None
        return Decimal(
            session.scalar(
                select(func.sum(StockLedgerEntry.quantity_delta)).where(
                    StockLedgerEntry.raw_material_id == material_id
                )
            )
        )


def test_production_run_posts_benchmark_stock_and_cost_only_on_completion(
    production_client,
):
    client, session_factory, headers = production_client
    listed = client.get("/api/v1/boms/", headers=headers[UserRole.ADMIN.value])
    assert listed.status_code == 200
    bom = listed.json()["items"][0]
    material_ids = {
        item["material_code"]: item["raw_material_id"] for item in bom["items"]
    }

    with session_factory() as session:
        ledger_count_before = session.scalar(
            select(func.count()).select_from(StockLedgerEntry)
        )

    created = client.post(
        "/api/v1/production-runs/",
        headers=headers[UserRole.ADMIN.value],
        json={
            "bom_id": bom["id"],
            "production_date": date.today().isoformat(),
            "planned_output_quantity": "200",
        },
    )
    assert created.status_code == 201
    run = created.json()
    assert run["yield_percentage"] is None
    planned = {item["material_code"]: item["planned_quantity"] for item in run["materials"]}
    assert planned["FLOUR"] == "40.000"
    started = client.post(
        f"/api/v1/production-runs/{run['id']}/start",
        headers=headers[UserRole.ADMIN.value],
    )
    assert started.status_code == 200
    with session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(StockLedgerEntry)
        ) == ledger_count_before

    completed = client.post(
        f"/api/v1/production-runs/{run['id']}/complete",
        headers=headers[UserRole.ADMIN.value],
        json=_completion_payload(material_ids),
    )
    assert completed.status_code == 200
    result = completed.json()
    assert result["status"] == "completed"
    assert result["yield_percentage"] == "94.00"
    assert result["yield_variance_percentage"] == "-6.00"
    assert result["material_cost"] == "4055.00"
    assert result["total_production_cost"] == "5855.00"
    assert result["cost_per_good_unit"] == "31.144"
    damaged = {item["material_code"]: item["damaged_quantity"] for item in result["materials"]}
    assert Decimal(damaged["POUCH-200G"]) == Decimal("6")
    assert _stock_quantity(session_factory, "FLOUR") == Decimal("120.000")
    assert _stock_quantity(session_factory, "OIL") == Decimal("19.500")
    assert _stock_quantity(session_factory, "SPICE") == Decimal("3.800")
    assert _stock_quantity(session_factory, "POUCH-200G") == Decimal("306.000")
    assert _stock_quantity(session_factory, "CARTON") == Decimal("21.000")

    with session_factory() as session:
        ledger_count_after = session.scalar(
            select(func.count()).select_from(StockLedgerEntry)
        )
        run_record = session.get(ProductionRun, run["id"])
        assert run_record is not None
        product_output = session.scalar(
            select(func.sum(StockLedgerEntry.quantity_delta)).where(
                StockLedgerEntry.product_id == run_record.product_id
            )
        )
        assert product_output == Decimal("238.000")
    duplicate_completion = client.post(
        f"/api/v1/production-runs/{run['id']}/complete",
        headers=headers[UserRole.ADMIN.value],
        json=_completion_payload(material_ids),
    )
    assert duplicate_completion.status_code == 409
    with session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(StockLedgerEntry)
        ) == ledger_count_after


def test_insufficient_raw_material_stock_rolls_back_completion(production_client):
    client, session_factory, headers = production_client
    bom = client.get(
        "/api/v1/boms/", headers=headers[UserRole.ADMIN.value]
    ).json()["items"][0]
    material_ids = {
        item["material_code"]: item["raw_material_id"] for item in bom["items"]
    }
    run = client.post(
        "/api/v1/production-runs/",
        headers=headers[UserRole.ADMIN.value],
        json={
            "bom_id": bom["id"],
            "production_date": date.today().isoformat(),
            "planned_output_quantity": "200",
        },
    ).json()
    client.post(
        f"/api/v1/production-runs/{run['id']}/start",
        headers=headers[UserRole.ADMIN.value],
    )
    with session_factory() as session:
        ledger_count_before = session.scalar(
            select(func.count()).select_from(StockLedgerEntry)
        )
    rejected = client.post(
        f"/api/v1/production-runs/{run['id']}/complete",
        headers=headers[UserRole.ADMIN.value],
        json=_completion_payload(material_ids, flour="999"),
    )
    assert rejected.status_code == 409
    with session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(StockLedgerEntry)
        ) == ledger_count_before
        saved_run = session.get(ProductionRun, run["id"])
        assert saved_run is not None
        assert saved_run.status == "in_progress"


def test_production_read_and_write_permissions_are_enforced(production_client):
    client, _session_factory, headers = production_client
    assert client.get(
        "/api/v1/boms/", headers=headers[UserRole.OWNER.value]
    ).status_code == 200
    assert client.get(
        "/api/v1/boms/", headers=headers[UserRole.SALESMAN.value]
    ).status_code == 403
    assert client.post(
        "/api/v1/production-runs/",
        headers=headers[UserRole.OWNER.value],
        json={
            "bom_id": 1,
            "production_date": date.today().isoformat(),
            "planned_output_quantity": "20",
        },
    ).status_code == 403
    assert client.get(
        "/api/v1/production-runs/",
        headers=headers[UserRole.PRODUCTION_SUPERVISOR.value],
    ).status_code == 200


def test_new_bom_version_activation_preserves_old_recipe(production_client):
    client, _session_factory, headers = production_client
    admin_headers = headers[UserRole.ADMIN.value]
    original = client.get("/api/v1/boms/", headers=admin_headers).json()["items"][0]
    payload = {
        "bom_code": "BOM-MURUKKU-200G-V2",
        "name": "Murukku 200g updated recipe",
        "product_id": original["product_id"],
        "batch_size": "200",
        "output_quantity": "200",
        "unit": "packet",
        "effective_from": date.today().isoformat(),
        "items": [
            {
                "raw_material_id": item["raw_material_id"],
                "quantity": item["quantity"],
                "unit": item["unit"],
            }
            for item in original["items"]
        ],
    }
    created = client.post("/api/v1/boms/", headers=admin_headers, json=payload)
    assert created.status_code == 201
    draft = created.json()
    assert draft["status"] == "DRAFT"
    assert draft["version"] == original["version"] + 1

    updated = client.patch(
        f"/api/v1/boms/{draft['id']}",
        headers=admin_headers,
        json={"name": "Updated draft recipe"},
    )
    assert updated.status_code == 200
    activated = client.post(
        f"/api/v1/boms/{draft['id']}/activate",
        headers=admin_headers,
    )
    assert activated.status_code == 200
    assert activated.json()["status"] == "ACTIVE"
    retired = client.get(f"/api/v1/boms/{original['id']}", headers=admin_headers)
    assert retired.status_code == 200
    assert retired.json()["status"] == "INACTIVE"
    cannot_edit_active = client.patch(
        f"/api/v1/boms/{draft['id']}",
        headers=admin_headers,
        json={"name": "Attempt to rewrite active version"},
    )
    assert cannot_edit_active.status_code == 409
