from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import hash_password, verify_password
from app.models import User


def authenticate_user(
    session: Session,
    email: str,
    password: str,
) -> User | None:
    normalized_email = email.strip().lower()
    user = session.scalar(select(User).where(User.email == normalized_email))
    password_hash = user.password_hash if user is not None else None
    password_matches = verify_password(password, password_hash)

    if user is None or not user.is_active or not password_matches:
        return None
    return user


def change_user_password(
    session: Session,
    user: User,
    current_password: str,
    new_password: str,
) -> bool:
    if not verify_password(current_password, user.password_hash):
        return False
    if verify_password(new_password, user.password_hash):
        return False

    user.password_hash = hash_password(new_password)
    user.token_version += 1
    session.commit()
    return True
