from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.dependencies import AuthenticatedContext, get_current_auth, get_current_user
from app.core.security import (
    AuthenticationConfigurationError,
    authentication_not_configured,
    create_access_token,
)
from app.db.session import get_db_session
from app.models import AuthTokenRevocation, User
from app.schemas.auth import (
    AccessTokenResponse,
    LoginRequest,
    MessageResponse,
    PasswordChangeRequest,
)
from app.schemas.user import UserResponse
from app.services.auth_service import authenticate_user, change_user_password

router = APIRouter()


@router.post("/login", response_model=AccessTokenResponse)
def login(
    request: LoginRequest,
    session: Annotated[Session, Depends(get_db_session)],
) -> AccessTokenResponse:
    user = authenticate_user(session, str(request.email), request.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        token, expires_at = create_access_token(user.id, user.token_version)
    except AuthenticationConfigurationError:
        raise authentication_not_configured() from None

    return AccessTokenResponse(
        access_token=token,
        expires_in=max(
            1, int((expires_at - datetime.now(timezone.utc)).total_seconds())
        ),
        user=UserResponse.model_validate(user),
    )


@router.post("/logout", response_model=MessageResponse)
def logout(
    auth: Annotated[AuthenticatedContext, Depends(get_current_auth)],
    session: Annotated[Session, Depends(get_db_session)],
) -> MessageResponse:
    session.add(
        AuthTokenRevocation(
            token_jti=auth.token_jti,
            user_id=auth.user.id,
            expires_at=auth.token_expires_at,
        )
    )
    session.commit()
    return MessageResponse(detail="Access token revoked")


@router.get("/me", response_model=UserResponse)
def get_me(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    return current_user


@router.post("/change-password", response_model=MessageResponse)
def change_password(
    request: PasswordChangeRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db_session)],
) -> MessageResponse:
    changed = change_user_password(
        session,
        current_user,
        request.current_password,
        request.new_password,
    )
    if not changed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect or the new password is unchanged",
        )
    return MessageResponse(
        detail="Password changed; sign in again to obtain a new access token"
    )
