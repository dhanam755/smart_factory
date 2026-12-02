import argparse
from collections.abc import Sequence
from getpass import getpass
from typing import Literal

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.security import get_jwt_signing_key, hash_password
from app.db.session import SessionLocal
from app.models import User, UserRole

BootstrapMode = Literal["create", "update"]
_BOOTSTRAP_LOCK_NAMESPACE = 0x53464143
_BOOTSTRAP_LOCK_KEY = 1


class BootstrapError(Exception):
    pass


def _find_target_user(session: Session, target: str) -> User:
    identifier = target.strip()
    if not identifier:
        raise BootstrapError("The target username or email cannot be blank.")

    users = list(
        session.scalars(
            select(User).where(
                or_(
                    User.username == identifier,
                    func.lower(User.email) == identifier.lower(),
                )
            )
        )
    )
    if len(users) != 1:
        raise BootstrapError(
            "The target is missing or ambiguous; use one unique ADMIN username or email."
        )
    return users[0]


def _get_bootstrap_mode(session: Session, target: str | None) -> BootstrapMode:
    admins = list(
        session.scalars(
            select(User)
            .where(User.role == UserRole.ADMIN.value)
            .order_by(User.id)
        )
    )

    if any(admin.is_active for admin in admins):
        raise BootstrapError(
            "An active ADMIN already exists; refusing administrator bootstrap."
        )
    if len(admins) > 1:
        raise BootstrapError(
            "Multiple ADMIN records exist; refusing administrator bootstrap."
        )
    if len(admins) == 1:
        if target is None:
            raise BootstrapError(
                "An inactive ADMIN already exists. Rerun with "
                "--target <unique-username-or-email> to explicitly select it."
            )
        admin = admins[0]
        selected_user = _find_target_user(session, target)
        if selected_user.id != admin.id or selected_user.role != UserRole.ADMIN.value:
            raise BootstrapError(
                "The target must uniquely identify the existing inactive ADMIN."
            )
        if not selected_user.email:
            raise BootstrapError(
                "The existing ADMIN has no email and cannot be activated."
            )
        return "update"

    if target is not None:
        raise BootstrapError(
            "--target can only be used when one inactive ADMIN already exists."
        )
    return "create"


def _acquire_bootstrap_lock(session: Session) -> None:
    if session.get_bind().dialect.name == "postgresql":
        # Serialize concurrent bootstrap attempts until the transaction ends.
        session.execute(
            select(
                func.pg_advisory_xact_lock(
                    _BOOTSTRAP_LOCK_NAMESPACE,
                    _BOOTSTRAP_LOCK_KEY,
                )
            )
        )


def _read_password() -> str:
    password = getpass("Admin password (12-128 characters): ")
    confirmation = getpass("Confirm admin password: ")
    if len(password) < 12 or len(password) > 128:
        raise BootstrapError("Password must be between 12 and 128 characters.")
    if password != confirmation:
        raise BootstrapError("Passwords did not match.")
    return password


def _validated_email(value: str) -> str:
    try:
        return str(TypeAdapter(EmailStr).validate_python(value)).strip().lower()
    except ValidationError:
        raise BootstrapError("Enter a valid email address.") from None


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create an initial ADMIN or activate one existing inactive ADMIN."
    )
    parser.add_argument(
        "--target",
        help="Unique username or email of the existing inactive ADMIN to activate.",
    )
    parser.add_argument(
        "--email",
        help="Email to create or assign to the explicitly targeted inactive ADMIN.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = _parse_args(argv)
    target: str | None = args.target

    try:
        get_jwt_signing_key()
    except RuntimeError:
        raise SystemExit("Set JWT_SECRET_KEY in backend/.env before bootstrapping.") from None

    try:
        with SessionLocal() as session:
            mode = _get_bootstrap_mode(session, target)

        if mode == "create":
            email_input = args.email
            if email_input is None:
                email_input = input("Admin email: ")
            email = _validated_email(email_input)
            full_name = input("Admin full name: ").strip()
            if not full_name or len(full_name) > 160:
                raise BootstrapError("Enter a name between 1 and 160 characters.")
        else:
            email = _validated_email(args.email) if args.email is not None else None
            full_name = ""

        password = _read_password()
        password_hash = hash_password(password)
        del password

        with SessionLocal.begin() as session:
            _acquire_bootstrap_lock(session)
            current_mode = _get_bootstrap_mode(session, target)
            if current_mode != mode:
                raise BootstrapError(
                    "Administrator state changed during setup; no changes were committed."
                )

            if mode == "update":
                admin = _find_target_user(session, target or "")
                if email is not None:
                    email_exists = session.scalar(
                        select(User.id).where(
                            func.lower(User.email) == email,
                            User.id != admin.id,
                        )
                    )
                    if email_exists is not None:
                        raise BootstrapError(
                            "That email already belongs to another user."
                        )
                    admin.email = email
                admin.password_hash = password_hash
                admin.is_active = True
                admin.token_version += 1
            else:
                email_exists = session.scalar(
                    select(User.id).where(
                        or_(
                            User.username == email,
                            func.lower(User.email) == email,
                        )
                    )
                )
                if email_exists is not None:
                    raise BootstrapError(
                        "That email or username already belongs to a user."
                    )
                session.add(
                    User(
                        username=email,
                        email=email,
                        full_name=full_name,
                        password_hash=password_hash,
                        role=UserRole.ADMIN.value,
                        is_active=True,
                    )
                )
            session.flush()
    except BootstrapError as exc:
        raise SystemExit(str(exc)) from None
    except IntegrityError:
        raise SystemExit(
            "Administrator setup conflicted with existing data; no changes were committed."
        ) from None
    except SQLAlchemyError as exc:
        raise SystemExit(
            "Administrator setup failed with a database error "
            f"({type(exc).__name__}); no success was reported."
        ) from None

    if mode == "update":
        print("Existing administrator activated with a new password.")
    else:
        print("Initial administrator created. The password was not displayed.")


if __name__ == "__main__":
    main()
