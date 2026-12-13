
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.api.dependencies import require_roles
from app.database.connection import get_db
from app.models.user import UserAccount, UserRole
from app.schemas.user_management import (
    UserManagementRequest,
    UserManagementResponse,
)
from app.services.user_management import (
    block_user,
    unblock_user,
    UserNotFoundError,
    UserPermissionError,
    UserManagementConflictError,
)


router = APIRouter(
    prefix="/api/v1/users",
    tags=["User Management"],
)

staff_access = require_roles(UserRole.ADMIN, UserRole.SUPPORT)


@router.post(
    "/{user_id}/block",
    response_model=UserManagementResponse,
)
def block_customer(
    user_id: UUID,
    request: UserManagementRequest,
    http_request: Request,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(staff_access),
):
    try:
        return block_user(
            db=db,
            actor_user_id=current_user.id,
            target_user_id=user_id,
            reason=request.reason,
            ip_address=(
                http_request.client.host
                if http_request.client else None
            ),
        )

    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except UserPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except UserManagementConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/{user_id}/unblock",
    response_model=UserManagementResponse,
)
def unblock_customer(
    user_id: UUID,
    request: UserManagementRequest,
    http_request: Request,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(staff_access),
):
    try:
        return unblock_user(
            db=db,
            actor_user_id=current_user.id,
            target_user_id=user_id,
            reason=request.reason,
            ip_address=(
                http_request.client.host
                if http_request.client else None
            ),
        )

    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except UserPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except UserManagementConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
