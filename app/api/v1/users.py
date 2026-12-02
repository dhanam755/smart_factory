from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.permissions import Permission, require_permissions
from app.db.session import get_db_session
from app.models import User
from app.schemas.user import UserCreateRequest, UserResponse, UserStatusRequest
from app.services.user_service import (
    CannotActivateWithoutCredentialsError,
    CannotDeactivateSelfError,
    UserAlreadyExistsError,
    UserNotFoundError,
    create_user,
    get_user,
    list_users,
    update_user_status,
)

router = APIRouter()
AdminUser = Annotated[User, Depends(require_permissions(Permission.MANAGE_USERS))]


@router.post("/", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def create_user_endpoint(
    request: UserCreateRequest,
    _admin: AdminUser,
    session: Annotated[Session, Depends(get_db_session)],
) -> UserResponse:
    try:
        user = create_user(session, request)
        session.commit()
    except UserAlreadyExistsError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A user with this email already exists",
        ) from None
    return UserResponse.model_validate(user)


@router.get("/", response_model=list[UserResponse])
def list_users_endpoint(
    _admin: AdminUser,
    session: Annotated[Session, Depends(get_db_session)],
) -> list[User]:
    return list_users(session)


@router.get("/{user_id}", response_model=UserResponse)
def get_user_endpoint(
    user_id: int,
    _admin: AdminUser,
    session: Annotated[Session, Depends(get_db_session)],
) -> User:
    try:
        return get_user(session, user_id)
    except UserNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        ) from None


@router.patch("/{user_id}/status", response_model=UserResponse)
def update_user_status_endpoint(
    user_id: int,
    request: UserStatusRequest,
    admin: AdminUser,
    session: Annotated[Session, Depends(get_db_session)],
) -> User:
    try:
        user = get_user(session, user_id)
        return update_user_status(
            session,
            user,
            request.is_active,
            actor_id=admin.id,
        )
    except UserNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        ) from None
    except CannotDeactivateSelfError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An administrator cannot deactivate their own account",
        ) from None
    except CannotActivateWithoutCredentialsError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Set an email and password before activating this user",
        ) from None
