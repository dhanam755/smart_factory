import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

import app.bootstrap_admin as bootstrap_admin
from app.core.security import hash_password, verify_password
from app.db.base import Base
from app.models import User, UserRole

PASSWORD = "Interview-Safe-Password-42!"


@pytest.fixture
def isolated_session_factory():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    yield factory
    engine.dispose()


def add_user(
    factory: sessionmaker[Session],
    *,
    username: str,
    email: str,
    role: UserRole = UserRole.ADMIN,
    is_active: bool = False,
    password_hash: str | None = None,
) -> int:
    with factory.begin() as session:
        user = User(
            username=username,
            email=email,
            full_name="Existing User",
            role=role.value,
            is_active=is_active,
            password_hash=password_hash,
        )
        session.add(user)
        session.flush()
        return user.id


def configure_bootstrap(monkeypatch, factory, passwords):
    monkeypatch.setattr(bootstrap_admin, "SessionLocal", factory)
    monkeypatch.setattr(
        bootstrap_admin, "get_jwt_signing_key", lambda: "test-key-not-used"
    )
    remaining = iter(passwords)
    monkeypatch.setattr(
        bootstrap_admin, "getpass", lambda _prompt: next(remaining)
    )


@pytest.mark.parametrize("target", ["factory_admin", "factory-admin@example.com"])
def test_activates_the_explicit_existing_admin_without_creating_a_duplicate(
    target, isolated_session_factory, monkeypatch, capsys
):
    factory = isolated_session_factory
    admin_id = add_user(
        factory,
        username="factory_admin",
        email="factory-admin@example.com",
    )
    configure_bootstrap(monkeypatch, factory, [PASSWORD, PASSWORD])

    bootstrap_admin.main(["--target", target])

    with factory() as session:
        admins = list(
            session.scalars(
                select(User).where(User.role == UserRole.ADMIN.value)
            )
        )
        assert len(admins) == 1
        assert admins[0].id == admin_id
        assert admins[0].username == "factory_admin"
        assert admins[0].email == "factory-admin@example.com"
        assert admins[0].is_active is True
        assert admins[0].token_version == 1
        assert verify_password(PASSWORD, admins[0].password_hash)

    output = capsys.readouterr().out
    assert PASSWORD not in output
    assert "Existing administrator activated" in output


def test_targeted_admin_activation_can_replace_seed_email(
    isolated_session_factory, monkeypatch
):
    factory = isolated_session_factory
    admin_id = add_user(
        factory,
        username="factory_admin",
        email="factory_admin@example.invalid",
    )
    configure_bootstrap(monkeypatch, factory, [PASSWORD, PASSWORD])

    bootstrap_admin.main(
        [
            "--target",
            "factory_admin",
            "--email",
            "owner@gmail.com",
        ]
    )

    with factory() as session:
        admin = session.get(User, admin_id)
        assert admin is not None
        assert admin.email == "owner@gmail.com"
        assert admin.username == "factory_admin"
        assert admin.role == UserRole.ADMIN.value
        assert admin.is_active is True
        assert verify_password(PASSWORD, admin.password_hash)
        assert admin.password_hash != PASSWORD


def test_target_email_collision_leaves_existing_admin_unchanged(
    isolated_session_factory, monkeypatch
):
    factory = isolated_session_factory
    admin_id = add_user(
        factory,
        username="factory_admin",
        email="factory_admin@example.invalid",
    )
    add_user(
        factory,
        username="existing_user",
        email="already-used@gmail.com",
        role=UserRole.SALESMAN,
        is_active=True,
        password_hash=hash_password(PASSWORD),
    )
    configure_bootstrap(monkeypatch, factory, [PASSWORD, PASSWORD])

    with pytest.raises(SystemExit, match="already belongs to another user"):
        bootstrap_admin.main(
            [
                "--target",
                "factory_admin",
                "--email",
                "already-used@gmail.com",
            ]
        )

    with factory() as session:
        admin = session.get(User, admin_id)
        assert admin is not None
        assert admin.email == "factory_admin@example.invalid"
        assert admin.is_active is False
        assert admin.password_hash is None


def test_inactive_admin_requires_an_explicit_unique_target(
    isolated_session_factory, monkeypatch
):
    factory = isolated_session_factory
    admin_id = add_user(
        factory,
        username="factory_admin",
        email="factory-admin@example.com",
    )
    configure_bootstrap(monkeypatch, factory, [])

    with pytest.raises(SystemExit, match="--target"):
        bootstrap_admin.main([])

    with factory() as session:
        admin = session.get(User, admin_id)
        assert admin is not None
        assert admin.is_active is False
        assert admin.password_hash is None


def test_password_confirmation_mismatch_changes_nothing(
    isolated_session_factory, monkeypatch
):
    factory = isolated_session_factory
    admin_id = add_user(
        factory,
        username="factory_admin",
        email="factory-admin@example.com",
    )
    configure_bootstrap(monkeypatch, factory, [PASSWORD, "Different-Password-42!"])

    with pytest.raises(SystemExit, match="Passwords did not match"):
        bootstrap_admin.main(["--target", "factory_admin"])

    with factory() as session:
        admin = session.get(User, admin_id)
        assert admin is not None
        assert admin.is_active is False
        assert admin.password_hash is None
        assert admin.token_version == 0


def test_multiple_admin_records_are_never_updated(
    isolated_session_factory, monkeypatch
):
    factory = isolated_session_factory
    first_admin_id = add_user(
        factory,
        username="first_admin",
        email="first-admin@example.com",
    )
    second_admin_id = add_user(
        factory,
        username="second_admin",
        email="second-admin@example.com",
    )
    configure_bootstrap(monkeypatch, factory, [])

    with pytest.raises(SystemExit, match="Multiple ADMIN records"):
        bootstrap_admin.main(["--target", "first_admin"])

    with factory() as session:
        assert session.scalar(
            select(func.count()).select_from(User).where(
                User.role == UserRole.ADMIN.value
            )
        ) == 2
        assert session.get(User, first_admin_id).password_hash is None
        assert session.get(User, second_admin_id).password_hash is None


def test_ambiguous_username_or_email_target_is_rejected(
    isolated_session_factory, monkeypatch
):
    factory = isolated_session_factory
    admin_id = add_user(
        factory,
        username="shared@example.com",
        email="admin@example.com",
    )
    add_user(
        factory,
        username="sales_user",
        email="shared@example.com",
        role=UserRole.SALESMAN,
    )
    configure_bootstrap(monkeypatch, factory, [])

    with pytest.raises(SystemExit, match="missing or ambiguous"):
        bootstrap_admin.main(["--target", "shared@example.com"])

    with factory() as session:
        admin = session.get(User, admin_id)
        assert admin is not None
        assert admin.is_active is False
        assert admin.password_hash is None


def test_active_admin_blocks_bootstrap(isolated_session_factory, monkeypatch):
    factory = isolated_session_factory
    admin_id = add_user(
        factory,
        username="active_admin",
        email="active-admin@example.com",
        is_active=True,
        password_hash="existing-hash",
    )
    configure_bootstrap(monkeypatch, factory, [])

    with pytest.raises(SystemExit, match="active ADMIN already exists"):
        bootstrap_admin.main(["--target", "active_admin"])

    with factory() as session:
        assert session.scalar(
            select(func.count()).select_from(User).where(
                User.role == UserRole.ADMIN.value
            )
        ) == 1
        assert session.get(User, admin_id).password_hash == "existing-hash"


def test_transaction_failure_rolls_back_activation(
    isolated_session_factory, monkeypatch
):
    factory = isolated_session_factory
    admin_id = add_user(
        factory,
        username="factory_admin",
        email="factory-admin@example.com",
    )
    configure_bootstrap(monkeypatch, factory, [PASSWORD, PASSWORD])
    original_flush = Session.flush

    def fail_flush(self, objects=None):
        raise IntegrityError("injected failure", {}, RuntimeError("test only"))

    monkeypatch.setattr(Session, "flush", fail_flush)
    with pytest.raises(SystemExit, match="no changes were committed"):
        bootstrap_admin.main(["--target", "factory_admin"])

    monkeypatch.setattr(Session, "flush", original_flush)
    with factory() as session:
        admin = session.get(User, admin_id)
        assert admin is not None
        assert admin.is_active is False
        assert admin.password_hash is None
        assert admin.token_version == 0


def test_initial_admin_creation_still_works(
    isolated_session_factory, monkeypatch, capsys
):
    factory = isolated_session_factory
    configure_bootstrap(monkeypatch, factory, [PASSWORD, PASSWORD])
    answers = iter(["initial-admin@example.com", "Initial Admin"])
    monkeypatch.setattr(
        "builtins.input", lambda _prompt: next(answers)
    )

    bootstrap_admin.main([])

    with factory() as session:
        admin = session.scalar(
            select(User).where(User.role == UserRole.ADMIN.value)
        )
        assert admin is not None
        assert admin.username == "initial-admin@example.com"
        assert admin.email == "initial-admin@example.com"
        assert admin.is_active is True
        assert verify_password(PASSWORD, admin.password_hash)
    assert PASSWORD not in capsys.readouterr().out
