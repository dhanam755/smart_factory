from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe
from uuid import uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException, status

from app.core.config import get_settings

JWT_ISSUER = "smartfactory-api"
JWT_ALGORITHM = "HS256"
password_hasher = PasswordHasher()
_DUMMY_PASSWORD_HASH = password_hasher.hash(token_urlsafe(32))


class AuthenticationConfigurationError(RuntimeError):
    pass


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        password_hash = _DUMMY_PASSWORD_HASH
    try:
        return password_hasher.verify(password_hash, password)
    except (InvalidHashError, VerificationError):
        return False


def get_jwt_signing_key() -> str:
    secret = get_settings().jwt_secret_key
    if secret is None or len(secret.get_secret_value().strip()) < 32:
        raise AuthenticationConfigurationError(
            "JWT_SECRET_KEY must contain at least 32 characters"
        )
    return secret.get_secret_value()


def create_access_token(
    user_id: int,
    token_version: int,
    expires_delta: timedelta | None = None,
) -> tuple[str, datetime]:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expires_at = now + (
        expires_delta
        if expires_delta is not None
        else timedelta(minutes=settings.access_token_expire_minutes)
    )
    token_id = str(uuid4())
    payload = {
        "sub": str(user_id),
        "jti": token_id,
        "iat": now,
        "exp": expires_at,
        "ver": token_version,
        "token_type": "access",
        "iss": JWT_ISSUER,
    }
    token = jwt.encode(payload, get_jwt_signing_key(), algorithm=JWT_ALGORITHM)
    return token, expires_at


def decode_access_token(token: str) -> dict[str, object]:
    return jwt.decode(
        token,
        get_jwt_signing_key(),
        algorithms=[JWT_ALGORITHM],
        issuer=JWT_ISSUER,
        options={
            "require": [
                "sub",
                "jti",
                "iat",
                "exp",
                "ver",
                "token_type",
                "iss",
            ]
        },
    )


def authentication_not_configured() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Authentication is not configured",
    )
