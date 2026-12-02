from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.base import Base
from app.db.session import get_db_session
from app.main import app
from app.models import (
    AuditLog,
    Customer,
    Invoice,
    InvoiceItem,
    Product,
    RawMaterial,
    SalesOrder,
    Supplier,
    User,
    UserRole,
)
from app.seed import seed_benchmark

TEST_PASSWORD = "Phase-Five-Test-Password-42!"


@pytest.fixture
def master_data_client(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "phase-five-test-signing-key-is-long-enough")
    get_settings.cache_clear()
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    test_session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )
    with test_session_factory.begin() as session:
        seed_benchmark(session)

    def override_get_db_session():
        with test_session_factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_get_db_session
    try:
        with TestClient(app) as client:
            yield client, test_session_factory
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        engine.dispose()
        get_settings.cache_clear()


def create_authenticated_user(
    session_factory: sessionmaker[Session],
    role: UserRole,
) -> tuple[User, dict[str, str]]:
    email = f"{role.value.lower()}-master-data@example.com"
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
        return user, {"Authorization": f"Bearer {token}"}


def customer_payload(code: str = "NEW-RETAILER") -> dict[str, object]:
    return {
        "name": "New Retailer",
        "customer_code": code,
        "contact_person": "Retail Contact",
        "phone": "9876543210",
        "email": "retailer@example.com",
        "billing_address": "10 Factory Road",
        "shipping_address": "11 Market Road",
        "city": "Chennai",
        "state": "Tamil Nadu",
        "pincode": "600001",
        "gstin": None,
        "customer_type": "Retailer",
        "state_code": "33",
    }


def product_payload(
    code: str = "NEW-SNACK",
    name: str = "New Snack",
) -> dict[str, object]:
    return {
        "name": name,
        "product_code": code,
        "description": "Test product description",
        "category": "Snacks",
        "pack_size_g": 200,
        "unit_of_measure": "packet",
        "selling_price": "50.00",
        "gst_rate": "5.00",
        "barcode": None,
        "minimum_stock_alert_quantity": "10.000",
    }


def raw_material_payload(code: str = "NEW-FLOUR") -> dict[str, object]:
    return {
        "name": "New Flour",
        "material_code": code,
        "category": "Ingredient",
        "base_unit": "kg",
        "description": "Test raw material",
        "minimum_stock_alert_quantity": "5.000",
        "preferred_supplier_id": None,
    }


def supplier_payload(code: str = "NEW-SUPPLIER") -> dict[str, object]:
    return {
        "name": "New Supplier",
        "supplier_code": code,
        "contact_person": "Supplier Contact",
        "phone": "+91 9876543210",
        "email": "supplier@example.com",
        "address": "20 Supply Road",
        "city": "Chennai",
        "state": "Tamil Nadu",
        "pincode": "600002",
        "gstin": None,
        "state_code": "33",
    }


def test_customer_crud_duplicate_validation_and_interstate_status(master_data_client):
    client, session_factory = master_data_client
    _, admin_headers = create_authenticated_user(session_factory, UserRole.ADMIN)

    created = client.post(
        "/api/v1/customers/",
        headers=admin_headers,
        json=customer_payload(),
    )
    assert created.status_code == 201
    customer = created.json()
    assert customer["billing_address"] == "10 Factory Road"
    assert customer["is_interstate"] is False
    assert customer["phone"] == "+919876543210"

    duplicate = client.post(
        "/api/v1/customers/",
        headers=admin_headers,
        json=customer_payload(),
    )
    assert duplicate.status_code == 409

    updated = client.patch(
        f"/api/v1/customers/{customer['id']}",
        headers=admin_headers,
        json={"state": "Karnataka", "state_code": "29", "city": "Bengaluru"},
    )
    assert updated.status_code == 200
    assert updated.json()["is_interstate"] is True
    assert updated.json()["city"] == "Bengaluru"

    deactivated = client.patch(
        f"/api/v1/customers/{customer['id']}/status",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deactivated.status_code == 200
    assert deactivated.json()["is_active"] is False
    assert client.get(
        f"/api/v1/customers/{customer['id']}",
        headers=admin_headers,
    ).status_code == 200
    with session_factory() as session:
        audit_entries = list(
            session.scalars(
                select(AuditLog)
                .where(
                    AuditLog.entity_type == "customer",
                    AuditLog.entity_id == str(customer["id"]),
                )
                .order_by(AuditLog.id)
            )
        )
    assert [entry.action for entry in audit_entries] == [
        "created",
        "updated",
        "status_changed",
    ]
    assert audit_entries[0].actor_id is not None
    assert audit_entries[1].before_data == {
        "code": "NEW-RETAILER",
        "name": "New Retailer",
        "is_active": True,
    }


def test_customer_rejects_malformed_or_state_mismatched_gstin(master_data_client):
    client, session_factory = master_data_client
    _, admin_headers = create_authenticated_user(session_factory, UserRole.ADMIN)

    invalid_format = customer_payload("BAD-GSTIN")
    invalid_format["gstin"] = "not-a-gstin"
    assert client.post(
        "/api/v1/customers/",
        headers=admin_headers,
        json=invalid_format,
    ).status_code == 422

    mismatched_state = customer_payload("MISMATCHED-GSTIN")
    mismatched_state["gstin"] = "29AAAAA0000A1Z5"
    assert client.post(
        "/api/v1/customers/",
        headers=admin_headers,
        json=mismatched_state,
    ).status_code == 422


def test_product_crud_validation_search_pagination_and_safe_price_history(
    master_data_client,
):
    client, session_factory = master_data_client
    admin, admin_headers = create_authenticated_user(session_factory, UserRole.ADMIN)

    first = client.post(
        "/api/v1/products/",
        headers=admin_headers,
        json=product_payload("TEST-SNACK-A", "Test Snack A"),
    )
    second = client.post(
        "/api/v1/products/",
        headers=admin_headers,
        json=product_payload("TEST-SNACK-B", "Test Snack B"),
    )
    assert first.status_code == second.status_code == 201
    assert Decimal(first.json()["selling_price"]) == Decimal("50.00")

    page_one = client.get(
        "/api/v1/products/?search=Test%20Snack&page=1&page_size=1&sort_by=name",
        headers=admin_headers,
    )
    page_two = client.get(
        "/api/v1/products/?search=Test%20Snack&page=2&page_size=1&sort_by=name",
        headers=admin_headers,
    )
    assert page_one.status_code == page_two.status_code == 200
    assert page_one.json()["total"] == 2
    assert page_one.json()["pages"] == 2
    assert page_one.json()["items"][0]["id"] != page_two.json()["items"][0]["id"]

    invalid_price = product_payload("BAD-PRICE")
    invalid_price["selling_price"] = "-1.00"
    assert client.post(
        "/api/v1/products/",
        headers=admin_headers,
        json=invalid_price,
    ).status_code == 422

    product_id = first.json()["id"]
    with session_factory.begin() as session:
        customer = session.scalar(
            select(Customer).where(Customer.customer_code == "RETAILER-A")
        )
        assert customer is not None
        order = SalesOrder(
            order_number="PHASE5-ORDER-1",
            customer_id=customer.id,
            salesman_id=admin.id,
            order_date=date(2026, 11, 25),
        )
        session.add(order)
        session.flush()
        invoice = Invoice(
            invoice_number="PHASE5-INVOICE-1",
            order_id=order.id,
            customer_id=customer.id,
            issue_date=date(2026, 11, 25),
            place_of_supply="33",
            taxable_amount=Decimal("50.00"),
            cgst_amount=Decimal("1.25"),
            sgst_amount=Decimal("1.25"),
            total_amount=Decimal("52.50"),
        )
        session.add(invoice)
        session.flush()
        session.add(
            InvoiceItem(
                invoice_id=invoice.id,
                product_id=product_id,
                description="Original invoice description",
                quantity=Decimal("1"),
                unit_price=Decimal("50.00"),
                gst_rate=Decimal("5.00"),
                taxable_amount=Decimal("50.00"),
                cgst_amount=Decimal("1.25"),
                sgst_amount=Decimal("1.25"),
                igst_amount=Decimal("0"),
            )
        )

    updated_price = client.patch(
        f"/api/v1/products/{product_id}",
        headers=admin_headers,
        json={"selling_price": "55.00"},
    )
    assert updated_price.status_code == 200
    with session_factory() as session:
        invoice_item = session.scalar(
            select(InvoiceItem).where(
                InvoiceItem.description == "Original invoice description"
            )
        )
        assert invoice_item is not None
        assert invoice_item.unit_price == Decimal("50.00")


def test_raw_material_stock_is_ledger_derived_and_not_editable(master_data_client):
    client, session_factory = master_data_client
    _, admin_headers = create_authenticated_user(session_factory, UserRole.ADMIN)

    with session_factory() as session:
        flour = session.scalar(
            select(RawMaterial).where(RawMaterial.material_code == "FLOUR")
        )
        assert flour is not None
        flour_id = flour.id

    flour_response = client.get(
        f"/api/v1/raw-materials/{flour_id}",
        headers=admin_headers,
    )
    assert flour_response.status_code == 200
    assert Decimal(flour_response.json()["current_stock"]) == Decimal("160.000")

    invalid_stock_input = raw_material_payload("MANUAL-STOCK")
    invalid_stock_input["current_stock"] = "500"
    assert client.post(
        "/api/v1/raw-materials/",
        headers=admin_headers,
        json=invalid_stock_input,
    ).status_code == 422

    created = client.post(
        "/api/v1/raw-materials/",
        headers=admin_headers,
        json=raw_material_payload(),
    )
    assert created.status_code == 201
    assert Decimal(created.json()["current_stock"]) == Decimal("0")


def test_supplier_crud_and_gstin_validation(master_data_client):
    client, session_factory = master_data_client
    _, admin_headers = create_authenticated_user(session_factory, UserRole.ADMIN)

    created = client.post(
        "/api/v1/suppliers/",
        headers=admin_headers,
        json=supplier_payload(),
    )
    assert created.status_code == 201
    supplier = created.json()
    assert supplier["supplier_code"] == "NEW-SUPPLIER"

    duplicate = client.post(
        "/api/v1/suppliers/",
        headers=admin_headers,
        json=supplier_payload(),
    )
    assert duplicate.status_code == 409

    invalid_gstin = supplier_payload("INVALID-GSTIN")
    invalid_gstin["gstin"] = "BAD"
    assert client.post(
        "/api/v1/suppliers/",
        headers=admin_headers,
        json=invalid_gstin,
    ).status_code == 422

    updated = client.patch(
        f"/api/v1/suppliers/{supplier['id']}",
        headers=admin_headers,
        json={"contact_person": "Updated Contact"},
    )
    assert updated.status_code == 200
    assert updated.json()["contact_person"] == "Updated Contact"


def test_role_permissions_and_active_record_visibility(master_data_client):
    client, session_factory = master_data_client
    with session_factory.begin() as session:
        session.add(
            Customer(
                customer_code="INACTIVE-CUSTOMER",
                name="Inactive Customer",
                state_code="33",
                customer_type="Retailer",
                is_active=False,
            )
        )
        session.add(
            Product(
                product_code="INACTIVE-PRODUCT",
                name="Inactive Product",
                category="Snacks",
                pack_size_g=100,
                unit_of_measure="packet",
                selling_price=Decimal("10.00"),
                gst_rate=Decimal("5.00"),
                is_active=False,
            )
        )
        session.add(
            RawMaterial(
                material_code="INACTIVE-MATERIAL",
                name="Inactive Material",
                category="Ingredient",
                base_unit="kg",
                is_active=False,
            )
        )
        session.add(
            Supplier(
                supplier_code="INACTIVE-SUPPLIER",
                name="Inactive Supplier",
                state_code="33",
                is_active=False,
            )
        )

    expected_statuses = {
        UserRole.ADMIN: (200, 200, 200, 200),
        UserRole.OWNER: (200, 200, 200, 200),
        UserRole.SALESMAN: (200, 200, 403, 403),
        UserRole.PRODUCTION_SUPERVISOR: (403, 200, 200, 403),
        UserRole.ACCOUNTANT: (200, 200, 200, 200),
    }
    endpoints = (
        "/api/v1/customers/",
        "/api/v1/products/",
        "/api/v1/raw-materials/",
        "/api/v1/suppliers/",
    )
    headers_by_role: dict[UserRole, dict[str, str]] = {}
    for role, expected in expected_statuses.items():
        _, headers = create_authenticated_user(session_factory, role)
        headers_by_role[role] = headers
        actual = tuple(
            client.get(endpoint, headers=headers).status_code
            for endpoint in endpoints
        )
        assert actual == expected

        forbidden_write = client.post(
            "/api/v1/customers/",
            headers=headers,
            json=customer_payload(f"ROLE-{role.value}"),
        )
        assert forbidden_write.status_code == (
            201 if role is UserRole.ADMIN else 403
        )

    salesman_headers = headers_by_role[UserRole.SALESMAN]
    assert client.get(
        "/api/v1/customers/?is_active=false",
        headers=salesman_headers,
    ).status_code == 403
    assert client.get(
        "/api/v1/products/?is_active=false",
        headers=salesman_headers,
    ).status_code == 403

    supervisor_headers = headers_by_role[UserRole.PRODUCTION_SUPERVISOR]
    assert client.get(
        "/api/v1/raw-materials/?is_active=false",
        headers=supervisor_headers,
    ).status_code == 403
