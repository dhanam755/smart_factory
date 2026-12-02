from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import (
    AuthenticationConfigurationError,
    decode_access_token,
)
from app.db.session import get_db_session
from app.models import AuthTokenRevocation, User

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedContext:
    user: User
    token_jti: str
    token_expires_at: datetime


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired access token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_auth(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
    ],
    session: Annotated[Session, Depends(get_db_session)],
) -> AuthenticatedContext:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()

    try:
        claims = decode_access_token(credentials.credentials)
        user_id = int(str(claims["sub"]))
        token_jti = str(claims["jti"])
        token_version = claims["ver"]
        if (
            user_id <= 0
            or not token_jti
            or not isinstance(token_version, int)
            or token_version < 0
            or claims["token_type"] != "access"
        ):
            raise _unauthorized()
        token_expires_at = datetime.fromtimestamp(
            float(claims["exp"]), tz=timezone.utc
        )
    except AuthenticationConfigurationError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured",
        ) from None
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError, OverflowError):
        raise _unauthorized() from None

    revoked = session.scalar(
        select(AuthTokenRevocation.id).where(
            AuthTokenRevocation.token_jti == token_jti,
            AuthTokenRevocation.expires_at > datetime.now(timezone.utc),
        )
    )
    if revoked is not None:
        raise _unauthorized()

    user = session.get(User, user_id)
    if (
        user is None
        or not user.is_active
        or user.token_version != token_version
    ):
        raise _unauthorized()

    return AuthenticatedContext(
        user=user,
        token_jti=token_jti,
        token_expires_at=token_expires_at,
    )


def get_current_user(
    auth: Annotated[AuthenticatedContext, Depends(get_current_auth)],
) -> User:
    return auth.user
