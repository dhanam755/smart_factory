from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.db.session import get_db_session
from app.main import app


@pytest.fixture
def client_and_session():
    session = Mock()

    def override_get_db_session():
        yield session

    app.dependency_overrides[get_db_session] = override_get_db_session
    try:
        with TestClient(app) as client:
            yield client, session
    finally:
        app.dependency_overrides.pop(get_db_session, None)


def test_health_returns_ok_when_database_is_available(client_and_session):
    client, session = client_and_session

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "connected"}
    session.execute.assert_called_once()


def test_health_returns_service_unavailable_when_database_fails(
    client_and_session,
):
    client, session = client_and_session
    session.execute.side_effect = OperationalError(
        "SELECT 1", {}, Exception("connection refused")
    )

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "unhealthy",
        "database": "unavailable",
    }
