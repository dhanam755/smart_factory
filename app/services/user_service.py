from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.models import User, UserRole
from app.schemas.user import UserCreateRequest


class UserAlreadyExistsError(Exception):
    pass


class UserNotFoundError(Exception):
    pass


class CannotDeactivateSelfError(Exception):
    pass


class CannotActivateWithoutCredentialsError(Exception):
    pass


def create_user(session: Session, request: UserCreateRequest) -> User:
    email = str(request.email).strip().lower()
    if session.scalar(select(User.id).where(User.email == email)) is not None:
        raise UserAlreadyExistsError

    user = User(
        username=email,
        email=email,
        full_name=request.full_name.strip(),
        password_hash=hash_password(request.password),
        role=request.role.value,
        is_active=False,
    )
    session.add(user)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        diagnostic = getattr(exc.orig, "diag", None)
        if getattr(diagnostic, "constraint_name", None) in {
            "uq_users_email",
            "uq_users_username",
        }:
            raise UserAlreadyExistsError from None
        raise
    return user


def list_users(session: Session) -> list[User]:
    return list(session.scalars(select(User).order_by(User.id)))


def get_user(session: Session, user_id: int) -> User:
    user = session.get(User, user_id)
    if user is None:
        raise UserNotFoundError
    return user


def update_user_status(
    session: Session,
    user: User,
    is_active: bool,
    actor_id: int,
) -> User:
    if user.id == actor_id and not is_active:
        raise CannotDeactivateSelfError
    if is_active and (not user.email or not user.password_hash):
        raise CannotActivateWithoutCredentialsError
    if user.is_active != is_active:
        user.is_active = is_active
        user.token_version += 1
        session.commit()
    return user
