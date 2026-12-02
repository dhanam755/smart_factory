from datetime import date, datetime, time, timezone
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
    RawMaterial,
    StockLedgerEntry,
    StockMovementType,
    Supplier,
    User,
    UserRole,
)
from app.seed import seed_benchmark

TEST_PASSWORD = "Phase-Six-Test-Password-42!"


@pytest.fixture
def inventory_client(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "phase-six-test-signing-key-is-long-enough")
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

    def override_get_db_session():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_get_db_session
    try:
        with TestClient(app) as client:
            yield client, session_factory
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        engine.dispose()
        get_settings.cache_clear()


def create_user_headers(
    session_factory: sessionmaker[Session], role: UserRole
) -> dict[str, str]:
    email = f"{role.value.lower()}-phase-six@example.com"
    with session_factory.begin() as session:
        user = User(
            username=email,
            email=email,
            full_name=f"Test {role.value}",
            password_hash=hash_password(TEST_PASSWORD),
            role=role.value,
            is_active=True,
        )
        session.add(user)
        session.flush()
        user_id = user.id

    with session_factory() as session:
        user = session.get(User, user_id)
        assert user is not None
        token, _ = create_access_token(user.id, user.token_version)
        return {"Authorization": f"Bearer {token}"}


def create_purchase_payload(
    supplier_id: int,
    material_id: int,
    *,
    quantity: str = "60.000",
    unit_cost: str = "45.000",
) -> dict[str, object]:
    return {
        "supplier_id": supplier_id,
        "purchase_date": "2026-03-10",
        "expected_delivery_date": "2026-03-12",
        "items": [
            {
                "raw_material_id": material_id,
                "quantity": quantity,
                "unit": "kg",
                "unit_cost": unit_cost,
            }
        ],
    }


def create_test_flour(
    session_factory: sessionmaker[Session],
) -> tuple[int, int]:
    with session_factory.begin() as session:
        supplier = session.scalar(
            select(Supplier).where(Supplier.supplier_code == "BENCHMARK-SUPPLIER")
        )
        assert supplier is not None
        material = RawMaterial(
            material_code="TEST-FLOUR",
            name="Test Flour",
            category="Ingredient",
            base_unit="kg",
            reorder_level=Decimal("0"),
        )
        session.add(material)
        session.flush()
        session.add(
            StockLedgerEntry(
                raw_material_id=material.id,
                movement_at=datetime.combine(
                    date(2026, 1, 1), time.min, tzinfo=timezone.utc
                ),
                quantity_delta=Decimal("100"),
                unit_cost=Decimal("42.000"),
                value_delta=Decimal("4200.00"),
                unit="kg",
                movement_type=StockMovementType.OPENING_STOCK.value,
                source_type="test_opening",
                source_reference="test-opening-flour",
            )
        )
        return supplier.id, material.id


def test_purchase_receipt_is_atomic_idempotent_and_updates_weighted_cost(
    inventory_client,
):
    client, session_factory = inventory_client
    admin_headers = create_user_headers(session_factory, UserRole.ADMIN)
    supplier_id, material_id = create_test_flour(session_factory)

    created = client.post(
        "/api/v1/purchases/",
        headers=admin_headers,
        json=create_purchase_payload(supplier_id, material_id),
    )
    assert created.status_code == 201
    purchase = created.json()
    item_id = purchase["items"][0]["id"]

    before_receipt = client.get(
        "/api/v1/stock/raw-materials",
        headers=admin_headers,
        params={"search": "TEST-FLOUR"},
    )
    assert before_receipt.status_code == 200
    assert before_receipt.json()["items"][0]["current_quantity"] == "100.000"

    submitted = client.post(
        f"/api/v1/purchases/{purchase['id']}/submit", headers=admin_headers
    )
    assert submitted.status_code == 200
    approved = client.post(
        f"/api/v1/purchases/{purchase['id']}/approve", headers=admin_headers
    )
    assert approved.status_code == 200
    still_unreceived = client.get(
        "/api/v1/stock/raw-materials",
        headers=admin_headers,
        params={"search": "TEST-FLOUR"},
    )
    assert still_unreceived.json()["items"][0]["current_quantity"] == "100.000"

    receipt_payload = {
        "idempotency_key": "test-initial-receipt",
        "receipt_date": "2026-03-12",
        "items": [{"item_id": item_id, "quantity": "60.000"}],
    }
    received = client.post(
        f"/api/v1/purchases/{purchase['id']}/receive",
        headers=admin_headers,
        json=receipt_payload,
    )
    assert received.status_code == 200
    assert received.json()["status"] == "RECEIVED"

    replay = client.post(
        f"/api/v1/purchases/{purchase['id']}/receive",
        headers=admin_headers,
        json=receipt_payload,
    )
    assert replay.status_code == 200

    stock = client.get(
        "/api/v1/stock/raw-materials",
        headers=admin_headers,
        params={"search": "TEST-FLOUR"},
    )
    stock_item = stock.json()["items"][0]
    assert stock_item["current_quantity"] == "160.000"
    assert stock_item["stock_value"] == "6900.00"
    assert stock_item["average_unit_cost"] == "43.125"
    with session_factory() as session:
        receipt_entries = session.scalar(
            select(func.count()).select_from(StockLedgerEntry).where(
                StockLedgerEntry.source_type == "purchase_receipt",
                StockLedgerEntry.raw_material_id == material_id,
            )
        )
        assert receipt_entries == 1


@pytest.mark.parametrize(
    ("quantity", "unit_cost"),
    [("-1", "45.000"), ("1", "-0.001")],
)
def test_purchase_rejects_negative_quantity_and_price(
    inventory_client, quantity: str, unit_cost: str
):
    client, session_factory = inventory_client
    admin_headers = create_user_headers(session_factory, UserRole.ADMIN)
    supplier_id, material_id = create_test_flour(session_factory)

    response = client.post(
        "/api/v1/purchases/",
        headers=admin_headers,
        json=create_purchase_payload(
            supplier_id,
            material_id,
            quantity=quantity,
            unit_cost=unit_cost,
        ),
    )

    assert response.status_code == 422


def test_purchase_and_stock_role_permissions(inventory_client):
    client, session_factory = inventory_client
    role_headers = {
        role: create_user_headers(session_factory, role)
        for role in UserRole
    }

    for role in (
        UserRole.ADMIN,
        UserRole.OWNER,
        UserRole.ACCOUNTANT,
    ):
        assert client.get(
            "/api/v1/purchases/", headers=role_headers[role]
        ).status_code == 200

    for role in (UserRole.SALESMAN, UserRole.PRODUCTION_SUPERVISOR):
        assert client.get(
            "/api/v1/purchases/", headers=role_headers[role]
        ).status_code == 403

    for role in (
        UserRole.ADMIN,
        UserRole.OWNER,
        UserRole.ACCOUNTANT,
        UserRole.PRODUCTION_SUPERVISOR,
    ):
        assert client.get(
            "/api/v1/stock/summary", headers=role_headers[role]
        ).status_code == 200
    assert (
        client.get(
            "/api/v1/stock/summary",
            headers=role_headers[UserRole.SALESMAN],
        ).status_code
        == 403
    )
