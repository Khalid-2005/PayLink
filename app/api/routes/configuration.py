from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.api.dependencies import require_roles
from app.api.routes.billers import _audit_context
from app.database.connection import get_db
from app.models.limit_rule import LimitScope
from app.models.user import UserAccount, UserRole, VerificationLevel
from app.schemas.configuration import (
    ConfigDeactivateRequest,
    FeeRuleCreate,
    FeeRuleRead,
    FeeRuleUpdate,
    LimitRuleCreate,
    LimitRuleRead,
    LimitRuleUpdate,
)
from app.services import fee_service, risk_service
from app.services.fee_service import (
    FeeRuleConflictError,
    FeeRuleNotFoundError,
    FeeRuleValidationError,
)
from app.services.risk_service import (
    LimitRuleConflictError,
    LimitRuleNotFoundError,
    LimitRuleValidationError,
)

router = APIRouter(
    prefix="/api/v1",
    tags=["Configuration"],
)

admin_access = require_roles(UserRole.ADMIN)


def _translate_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (FeeRuleNotFoundError, LimitRuleNotFoundError)):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        )

    if isinstance(exc, (FeeRuleConflictError, LimitRuleConflictError)):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )

    if isinstance(
        exc, (FeeRuleValidationError, LimitRuleValidationError, ValueError)
    ):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )

    raise exc


# ------------------------------------------------------------------
# Fee Rules
# ------------------------------------------------------------------


@router.get("/fees", response_model=list[FeeRuleRead])
def list_fees(
    service_id: UUID | None = Query(default=None),
    include_inactive: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: UserAccount = Depends(admin_access),
):
    return fee_service.list_fee_rules(
        db,
        service_id=service_id,
        include_inactive=include_inactive,
    )


@router.get("/fees/{rule_id}", response_model=FeeRuleRead)
def get_fee(
    rule_id: UUID,
    db: Session = Depends(get_db),
    _: UserAccount = Depends(admin_access),
):
    try:
        return fee_service.get_fee_rule(db, rule_id)
    except FeeRuleNotFoundError as exc:
        raise _translate_error(exc) from exc


@router.post(
    "/fees",
    response_model=FeeRuleRead,
    status_code=status.HTTP_201_CREATED,
)
def create_fee(
    request: FeeRuleCreate,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(admin_access),
):
    try:
        return fee_service.create_fee_rule(
            db,
            request.model_dump(exclude={"reason"}),
            reason=request.reason,
            **_audit_context(http_request, actor),
        )
    except (
        FeeRuleNotFoundError,
        FeeRuleConflictError,
        FeeRuleValidationError,
        ValueError,
    ) as exc:
        raise _translate_error(exc) from exc


@router.patch("/fees/{rule_id}", response_model=FeeRuleRead)
def update_fee(
    rule_id: UUID,
    request: FeeRuleUpdate,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(admin_access),
):
    try:
        return fee_service.update_fee_rule(
            db,
            rule_id,
            request.model_dump(exclude_unset=True, exclude={"reason"}),
            reason=request.reason,
            **_audit_context(http_request, actor),
        )
    except (
        FeeRuleNotFoundError,
        FeeRuleConflictError,
        FeeRuleValidationError,
        ValueError,
    ) as exc:
        raise _translate_error(exc) from exc


@router.patch("/fees/{rule_id}/deactivate", response_model=FeeRuleRead)
def deactivate_fee(
    rule_id: UUID,
    request: ConfigDeactivateRequest,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(admin_access),
):
    try:
        return fee_service.deactivate_fee_rule(
            db,
            rule_id,
            reason=request.reason,
            **_audit_context(http_request, actor),
        )
    except (
        FeeRuleNotFoundError,
        FeeRuleConflictError,
        FeeRuleValidationError,
        ValueError,
    ) as exc:
        raise _translate_error(exc) from exc


# ------------------------------------------------------------------
# Limit Rules
# ------------------------------------------------------------------


@router.get("/limits", response_model=list[LimitRuleRead])
def list_limits(
    scope: LimitScope | None = Query(default=None),
    service_id: UUID | None = Query(default=None),
    verification_level: VerificationLevel | None = Query(default=None),
    include_inactive: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: UserAccount = Depends(admin_access),
):
    return risk_service.list_limit_rules(
        db,
        scope=scope,
        service_id=service_id,
        verification_level=verification_level,
        include_inactive=include_inactive,
    )


@router.get("/limits/{rule_id}", response_model=LimitRuleRead)
def get_limit(
    rule_id: UUID,
    db: Session = Depends(get_db),
    _: UserAccount = Depends(admin_access),
):
    try:
        return risk_service.get_limit_rule(db, rule_id)
    except LimitRuleNotFoundError as exc:
        raise _translate_error(exc) from exc


@router.post(
    "/limits",
    response_model=LimitRuleRead,
    status_code=status.HTTP_201_CREATED,
)
def create_limit(
    request: LimitRuleCreate,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(admin_access),
):
    try:
        return risk_service.create_limit_rule(
            db,
            request.model_dump(exclude={"reason"}),
            reason=request.reason,
            **_audit_context(http_request, actor),
        )
    except (
        LimitRuleNotFoundError,
        LimitRuleConflictError,
        LimitRuleValidationError,
        ValueError,
    ) as exc:
        raise _translate_error(exc) from exc


@router.patch("/limits/{rule_id}", response_model=LimitRuleRead)
def update_limit(
    rule_id: UUID,
    request: LimitRuleUpdate,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(admin_access),
):
    try:
        return risk_service.update_limit_rule(
            db,
            rule_id,
            request.model_dump(exclude_unset=True, exclude={"reason"}),
            reason=request.reason,
            **_audit_context(http_request, actor),
        )
    except (
        LimitRuleNotFoundError,
        LimitRuleConflictError,
        LimitRuleValidationError,
        ValueError,
    ) as exc:
        raise _translate_error(exc) from exc


@router.patch("/limits/{rule_id}/deactivate", response_model=LimitRuleRead)
def deactivate_limit(
    rule_id: UUID,
    request: ConfigDeactivateRequest,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(admin_access),
):
    try:
        return risk_service.deactivate_limit_rule(
            db,
            rule_id,
            reason=request.reason,
            **_audit_context(http_request, actor),
        )
    except (
        LimitRuleNotFoundError,
        LimitRuleConflictError,
        LimitRuleValidationError,
        ValueError,
    ) as exc:
        raise _translate_error(exc) from exc
