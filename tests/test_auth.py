from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.core.permissions import Permission, user_has_permission
from app.core.security import (
    create_access_token,
    hash_password,
    verify_password,
)
from app.db.base import Base
from app.db.session import get_db_session
from app.main import app
from app.models import User, UserRole


@pytest.fixture
def auth_client(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "test-only-signing-key-that-is-long-enough")
    get_settings.cache_clear()

    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    test_session_factory = sessionmaker(bind=engine, autoflush=False)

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


def create_user(
    session_factory: sessionmaker[Session],
    *,
    email: str = "user@example.com",
    role: UserRole = UserRole.SALESMAN,
    password: str = "correct-horse-battery",
    is_active: bool = True,
) -> User:
    with session_factory() as session:
        user = User(
            username=email,
            email=email,
            full_name="Test User",
            password_hash=hash_password(password),
            role=role.value,
            is_active=is_active,
        )
        session.add(user)
        session.commit()
        session.refresh(user)
        return user


def login(client: TestClient, email: str, password: str):
    return client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )


def test_login_me_and_responses_never_expose_password_hash(auth_client):
    client, session_factory = auth_client
    user = create_user(session_factory)

    response = login(client, user.email, "correct-horse-battery")

    assert response.status_code == 200
    data = response.json()
    assert data["token_type"] == "bearer"
    assert "password_hash" not in data["user"]
    me_response = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert me_response.status_code == 200
    assert me_response.json()["id"] == user.id
    assert "password_hash" not in me_response.json()


def test_invalid_credentials_and_inactive_accounts_are_rejected(auth_client):
    client, session_factory = auth_client
    create_user(session_factory)
    create_user(
        session_factory,
        email="inactive@example.com",
        is_active=False,
    )

    wrong_password = login(client, "user@example.com", "not-the-password")
    unknown_email = login(client, "missing@example.com", "not-the-password")
    inactive = login(client, "inactive@example.com", "correct-horse-battery")

    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json()["detail"] == unknown_email.json()["detail"]
    assert inactive.status_code == 401
    assert inactive.json()["detail"] == wrong_password.json()["detail"]


def test_expired_and_invalid_tokens_are_rejected(auth_client):
    client, session_factory = auth_client
    user = create_user(session_factory)
    expired_token, _ = create_access_token(
        user.id,
        user.token_version,
        expires_delta=timedelta(seconds=-1),
    )

    for token in (expired_token, "not-a-jwt"):
        response = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 401


def test_password_change_invalidates_old_tokens(auth_client):
    client, session_factory = auth_client
    user = create_user(session_factory)
    old_token = login(client, user.email, "correct-horse-battery").json()[
        "access_token"
    ]

    changed = client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {old_token}"},
        json={
            "current_password": "correct-horse-battery",
            "new_password": "a-new-secure-password",
        },
    )

    assert changed.status_code == 200
    assert client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {old_token}"},
    ).status_code == 401
    assert login(client, user.email, "correct-horse-battery").status_code == 401
    assert login(client, user.email, "a-new-secure-password").status_code == 200


def test_logout_persistently_revokes_the_access_token(auth_client):
    client, session_factory = auth_client
    user = create_user(session_factory)
    token = login(client, user.email, "correct-horse-battery").json()[
        "access_token"
    ]
    headers = {"Authorization": f"Bearer {token}"}

    response = client.post("/api/v1/auth/logout", headers=headers)

    assert response.status_code == 200
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


def test_only_admins_can_create_users_and_created_hash_is_not_returned(auth_client):
    client, session_factory = auth_client
    admin = create_user(
        session_factory,
        email="admin@example.com",
        role=UserRole.ADMIN,
    )
    admin_token = login(
        client, admin.email, "correct-horse-battery"
    ).json()["access_token"]
    response = client.post(
        "/api/v1/users/",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "email": "new-user@example.com",
            "full_name": "New User",
            "role": "ADMIN",
            "password": "a-long-initial-password",
        },
    )

    assert response.status_code == 201
    data = response.json()
    assert data["role"] == "ADMIN"
    assert data["is_active"] is False
    assert "password_hash" not in data
    with session_factory() as session:
        created = session.get(User, data["id"])
        assert created is not None
        assert verify_password("a-long-initial-password", created.password_hash)
        assert created.password_hash != "a-long-initial-password"


def test_non_admin_cannot_manage_users_and_admin_cannot_deactivate_self(auth_client):
    client, session_factory = auth_client
    salesman = create_user(session_factory)
    salesman_token = login(
        client, salesman.email, "correct-horse-battery"
    ).json()["access_token"]
    response = client.post(
        "/api/v1/users/",
        headers={"Authorization": f"Bearer {salesman_token}"},
        json={
            "email": "another@example.com",
            "full_name": "Another User",
            "role": "SALESMAN",
            "password": "a-long-initial-password",
        },
    )
    assert response.status_code == 403

    admin = create_user(
        session_factory,
        email="admin@example.com",
        role=UserRole.ADMIN,
    )
    admin_token = login(
        client, admin.email, "correct-horse-battery"
    ).json()["access_token"]
    self_deactivation = client.patch(
        f"/api/v1/users/{admin.id}/status",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"is_active": False},
    )
    assert self_deactivation.status_code == 400


def test_admin_status_changes_reject_and_invalidate_user_tokens(auth_client):
    client, session_factory = auth_client
    admin = create_user(
        session_factory,
        email="admin@example.com",
        role=UserRole.ADMIN,
    )
    target = create_user(session_factory, email="target@example.com")
    admin_token = login(
        client, admin.email, "correct-horse-battery"
    ).json()["access_token"]
    target_token = login(
        client, target.email, "correct-horse-battery"
    ).json()["access_token"]
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    deactivated = client.patch(
        f"/api/v1/users/{target.id}/status",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deactivated.status_code == 200
    assert client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {target_token}"},
    ).status_code == 401
    assert login(
        client, target.email, "correct-horse-battery"
    ).status_code == 401

    activated = client.patch(
        f"/api/v1/users/{target.id}/status",
        headers=admin_headers,
        json={"is_active": True},
    )
    assert activated.status_code == 200
    assert login(
        client, target.email, "correct-horse-battery"
    ).status_code == 200


def test_admin_cannot_activate_legacy_user_without_credentials(auth_client):
    client, session_factory = auth_client
    admin = create_user(
        session_factory,
        email="admin@example.com",
        role=UserRole.ADMIN,
    )
    with session_factory() as session:
        legacy_user = User(
            username="legacy-user",
            full_name="Legacy User",
            role=UserRole.SALESMAN.value,
            email=None,
            password_hash=None,
            is_active=False,
        )
        session.add(legacy_user)
        session.commit()
        session.refresh(legacy_user)
        legacy_user_id = legacy_user.id
    admin_token = login(
        client, admin.email, "correct-horse-battery"
    ).json()["access_token"]

    response = client.patch(
        f"/api/v1/users/{legacy_user_id}/status",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"is_active": True},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "Set an email and password before activating this user"
    )


def test_user_creation_rejects_whitespace_only_name(auth_client):
    client, session_factory = auth_client
    admin = create_user(
        session_factory,
        email="admin@example.com",
        role=UserRole.ADMIN,
    )
    token = login(
        client, admin.email, "correct-horse-battery"
    ).json()["access_token"]

    response = client.post(
        "/api/v1/users/",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "email": "new-user@example.com",
            "full_name": "   ",
            "role": "SALESMAN",
            "password": "a-long-initial-password",
        },
    )

    assert response.status_code == 422


def test_role_permissions_match_phase_three_policy():
    assert user_has_permission("ADMIN", Permission.MANAGE_USERS)
    assert user_has_permission("SALESMAN", Permission.CREATE_SALES_ORDERS)
    assert not user_has_permission("SALESMAN", Permission.APPROVE_ORDERS)
    assert user_has_permission(
        "PRODUCTION_SUPERVISOR", Permission.MANAGE_PRODUCTION_RUNS
    )
    assert not user_has_permission(
        "PRODUCTION_SUPERVISOR", Permission.VIEW_PAYMENTS
    )
    assert user_has_permission("ACCOUNTANT", Permission.VIEW_GST_REPORTS)
    assert not user_has_permission("ACCOUNTANT", Permission.APPROVE_ORDERS)
    assert user_has_permission("OWNER", Permission.VIEW_FINANCIAL_SUMMARIES)
    assert not user_has_permission("OWNER", Permission.MANAGE_PRODUCTION_RUNS)
    assert not user_has_permission("unknown-role", Permission.MANAGE_USERS)
