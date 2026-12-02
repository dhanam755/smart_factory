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
    Customer,
    Product,
    ReservationAction,
    SalesOrderReservation,
    StockLedgerEntry,
    StockMovementType,
    User,
    UserRole,
)
from app.seed import seed_benchmark

TEST_PASSWORD = "Phase-Eight-Test-Password-42!"


@pytest.fixture
def sales_order_client(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "phase-eight-test-signing-key-long-enough")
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
        users = {
            role: User(
                username=f"phase-eight-{role.lower()}@example.com",
                email=f"phase-eight-{role.lower()}@example.com",
                full_name=f"Phase Eight {role}",
                password_hash=hash_password(TEST_PASSWORD),
                role=role,
                is_active=True,
            )
            for role in (
                UserRole.ADMIN.value,
                UserRole.SALESMAN.value,
                UserRole.OWNER.value,
                UserRole.ACCOUNTANT.value,
                UserRole.PRODUCTION_SUPERVISOR.value,
            )
        }
        salesman_b = User(
            username="phase-eight-salesman-b@example.com",
            email="phase-eight-salesman-b@example.com",
            full_name="Phase Eight Salesman B",
            password_hash=hash_password(TEST_PASSWORD),
            role=UserRole.SALESMAN.value,
            is_active=True,
        )
        session.add_all([*users.values(), salesman_b])
        session.flush()
        product = session.scalar(
            select(Product).where(Product.product_code == "MURUKKU-200G")
        )
        assert product is not None
        session.add(
            StockLedgerEntry(
                product_id=product.id,
                movement_at=datetime.combine(
                    date(2026, 1, 1), time.min, tzinfo=timezone.utc
                ),
                quantity_delta=Decimal("188"),
                unit_cost=Decimal("31.144"),
                value_delta=Decimal("5855.00"),
                unit="packet",
                movement_type=StockMovementType.PRODUCTION_OUTPUT.value,
                source_type="test_production_run",
                source_reference="phase-eight-production-output",
                reference_number="TEST-RUN-001",
            )
        )
        user_ids = {role: user.id for role, user in users.items()}
        user_ids["SALESMAN_B"] = salesman_b.id

    def override_get_db_session():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_get_db_session
    try:
        with TestClient(app) as client:
            headers: dict[str, dict[str, str]] = {}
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


def _benchmark_ids(session_factory) -> tuple[int, int, int]:
    with session_factory() as session:
        retailer = session.scalar(
            select(Customer).where(Customer.customer_code == "RETAILER-A")
        )
        distributor = session.scalar(
            select(Customer).where(Customer.customer_code == "DISTRIBUTOR-B")
        )
        product = session.scalar(
            select(Product).where(Product.product_code == "MURUKKU-200G")
        )
        assert retailer is not None and distributor is not None and product is not None
        return retailer.id, distributor.id, product.id


def _create_order(
    client: TestClient,
    headers: dict[str, str],
    customer_id: int,
    product_id: int,
    quantity: str,
):
    return client.post(
        "/api/v1/orders/",
        headers=headers,
        json={
            "customer_id": customer_id,
            "order_date": "2026-03-10",
            "items": [{"product_id": product_id, "quantity": quantity}],
        },
    )


def test_order_pricing_customer_scope_and_role_permissions(sales_order_client):
    client, session_factory, headers = sales_order_client
    retailer_id, distributor_id, product_id = _benchmark_ids(session_factory)

    local_order = _create_order(
        client,
        headers[UserRole.SALESMAN.value],
        retailer_id,
        product_id,
        "150",
    )
    assert local_order.status_code == 201
    local = local_order.json()
    assert local["status"] == "DRAFT"
    assert local["items"][0]["unit_price"] == "50.00"
    assert local["taxable_amount"] == "7500.00"
    assert local["cgst_amount"] == "187.50"
    assert local["sgst_amount"] == "187.50"
    assert local["igst_amount"] == "0.00"
    assert local["estimated_total"] == "7875.00"

    own_orders = client.get(
        "/api/v1/orders/my-orders", headers=headers[UserRole.SALESMAN.value]
    )
    assert own_orders.status_code == 200
    assert [item["id"] for item in own_orders.json()["items"]] == [local["id"]]
    assert client.get(
        f"/api/v1/orders/{local['id']}",
        headers=headers[UserRole.ACCOUNTANT.value],
    ).status_code == 200
    assert client.get(
        "/api/v1/orders/",
        headers=headers[UserRole.PRODUCTION_SUPERVISOR.value],
    ).status_code == 403
    assert client.post(
        f"/api/v1/orders/{local['id']}/approve",
        headers=headers[UserRole.SALESMAN.value],
    ).status_code == 403

    interstate_order = _create_order(
        client,
        headers[UserRole.SALESMAN.value],
        distributor_id,
        product_id,
        "120",
    )
    assert interstate_order.status_code == 201
    interstate = interstate_order.json()
    assert interstate["taxable_amount"] == "6000.00"
    assert interstate["cgst_amount"] == "0.00"
    assert interstate["sgst_amount"] == "0.00"
    assert interstate["igst_amount"] == "300.00"
    assert interstate["estimated_total"] == "6300.00"

    hidden = client.get(
        f"/api/v1/orders/{local['id']}",
        headers=headers["SALESMAN_B"],
    )
    assert hidden.status_code == 404


def test_reservations_prevent_overselling_and_release_on_cancel(sales_order_client):
    client, session_factory, headers = sales_order_client
    retailer_id, distributor_id, product_id = _benchmark_ids(session_factory)
    salesman_headers = headers[UserRole.SALESMAN.value]
    admin_headers = headers[UserRole.ADMIN.value]

    first = _create_order(
        client, salesman_headers, retailer_id, product_id, "150"
    ).json()
    second = _create_order(
        client, headers["SALESMAN_B"], distributor_id, product_id, "120"
    ).json()
    first_submit = client.post(
        f"/api/v1/orders/{first['id']}/submit", headers=salesman_headers
    )
    second_submit = client.post(
        f"/api/v1/orders/{second['id']}/submit", headers=headers["SALESMAN_B"]
    )
    assert first_submit.status_code == second_submit.status_code == 200

    approved = client.post(
        f"/api/v1/orders/{first['id']}/approve", headers=admin_headers
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "APPROVED"
    repeated_approval = client.post(
        f"/api/v1/orders/{first['id']}/approve", headers=admin_headers
    )
    assert repeated_approval.status_code == 200

    availability = client.get(
        "/api/v1/orders/stock-availability",
        headers=salesman_headers,
        params={"search": "MURUKKU"},
    ).json()["items"][0]
    assert availability["physical_stock"] == "238.000"
    assert availability["reserved_stock"] == "150.000"
    assert availability["available_stock"] == "88.000"

    rejected_approval = client.post(
        f"/api/v1/orders/{second['id']}/approve", headers=admin_headers
    )
    assert rejected_approval.status_code == 409
    shortage = rejected_approval.json()["detail"]["shortages"][0]
    assert shortage["requested_quantity"] == "120.000"
    assert shortage["shortage"] == "32.000"
    assert rejected_approval.json()["detail"]["message"] == (
        "Insufficient finished-goods stock"
    )

    with session_factory() as session:
        reservations = session.scalar(
            select(func.count()).select_from(SalesOrderReservation)
        )
    assert reservations == 1

    cancelled = client.post(
        f"/api/v1/orders/{first['id']}/cancel",
        headers=admin_headers,
        json={"reason": "Customer cancelled the order"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    repeated_cancel = client.post(
        f"/api/v1/orders/{first['id']}/cancel",
        headers=admin_headers,
        json={"reason": "Customer cancelled the order"},
    )
    assert repeated_cancel.status_code == 200
    availability_after = client.get(
        "/api/v1/orders/stock-availability",
        headers=salesman_headers,
        params={"search": "MURUKKU"},
    ).json()["items"][0]
    assert availability_after["reserved_stock"] == "0.000"
    assert availability_after["available_stock"] == "238.000"

    with session_factory() as session:
        actions = list(
            session.scalars(
                select(SalesOrderReservation.action).order_by(
                    SalesOrderReservation.id
                )
            )
        )
    assert actions == [
        ReservationAction.RESERVE.value,
        ReservationAction.RELEASE.value,
    ]


def test_rejection_history_price_snapshot_and_input_validation(sales_order_client):
    client, session_factory, headers = sales_order_client
    retailer_id, _, product_id = _benchmark_ids(session_factory)
    salesman_headers = headers[UserRole.SALESMAN.value]
    admin_headers = headers[UserRole.ADMIN.value]

    invalid = _create_order(
        client, salesman_headers, retailer_id, product_id, "-1"
    )
    assert invalid.status_code == 422
    forged_price = client.post(
        "/api/v1/orders/",
        headers=salesman_headers,
        json={
            "customer_id": retailer_id,
            "items": [
                {
                    "product_id": product_id,
                    "quantity": "1",
                    "selling_price": "0.01",
                }
            ],
        },
    )
    assert forged_price.status_code == 422

    created = _create_order(
        client, salesman_headers, retailer_id, product_id, "10"
    ).json()
    submitted = client.post(
        f"/api/v1/orders/{created['id']}/submit", headers=salesman_headers
    )
    assert submitted.status_code == 200
    with session_factory.begin() as session:
        product = session.get(Product, product_id)
        assert product is not None
        product.selling_price = Decimal("75.00")

    approved = client.post(
        f"/api/v1/orders/{created['id']}/approve", headers=admin_headers
    )
    assert approved.status_code == 200
    assert approved.json()["items"][0]["unit_price"] == "50.00"

    pending = _create_order(
        client, salesman_headers, retailer_id, product_id, "2"
    ).json()
    assert client.post(
        f"/api/v1/orders/{pending['id']}/submit", headers=salesman_headers
    ).status_code == 200
    rejected = client.post(
        f"/api/v1/orders/{pending['id']}/reject",
        headers=admin_headers,
        json={"reason": "Customer credit review required"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["rejection_reason"] == "Customer credit review required"

    history = client.get(
        f"/api/v1/orders/{pending['id']}/approval-history",
        headers=admin_headers,
    )
    assert history.status_code == 200
    assert [entry["new_status"] for entry in history.json()] == [
        "DRAFT",
        "SUBMITTED",
        "REJECTED",
    ]
    assert history.json()[-1]["actor_name"] == "Phase Eight ADMIN"


def test_customer_and_product_must_be_active(sales_order_client):
    client, session_factory, headers = sales_order_client
    retailer_id, _, product_id = _benchmark_ids(session_factory)
    salesman_headers = headers[UserRole.SALESMAN.value]
    with session_factory.begin() as session:
        customer = session.get(Customer, retailer_id)
        product = session.get(Product, product_id)
        assert customer is not None and product is not None
        customer.is_active = False
    response = _create_order(
        client, salesman_headers, retailer_id, product_id, "1"
    )
    assert response.status_code == 422
    with session_factory.begin() as session:
        customer = session.get(Customer, retailer_id)
        product = session.get(Product, product_id)
        assert customer is not None and product is not None
        customer.is_active = True
        product.is_active = False
    product_response = _create_order(
        client, salesman_headers, retailer_id, product_id, "1"
    )
    assert product_response.status_code == 422
