
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from sqlalchemy.orm import Session

from app.api.dependencies import require_roles
from app.database.connection import get_db
from app.models.user import UserAccount, UserRole
from app.schemas.biller import (
    BillerCreate,
    BillerRead,
    BillerServiceCreate,
    BillerServiceRead,
    BillerServiceUpdate,
    BillerUpdate,
    ServiceInputFieldCreate,
    ServiceInputFieldRead,
    ServiceInputFieldUpdate,
)
from app.services import biller_catalog_service as catalog

router = APIRouter(
    prefix="/api/v1",
    tags=["Biller Catalog"],
)


def _translate_error(exc: Exception) -> HTTPException:
    if isinstance(exc, catalog.CatalogNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))

    if isinstance(exc, (catalog.CatalogConflictError, ValueError)):
        return HTTPException(status_code=409, detail=str(exc))

    raise exc


def _audit_context(
    http_request: Request,
    actor: UserAccount,
) -> dict:
    return {
        "actor_user_id": actor.id,
        "actor_role": actor.role.value,
        "ip_address": (
            http_request.client.host if http_request.client else None
        ),
    }


# Biller management


@router.post(
    "/billers",
    response_model=BillerRead,
    status_code=status.HTTP_201_CREATED,
)
def create_biller(
    request: BillerCreate,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN)),
):
    try:
        return catalog.create_biller(
            db,
            request.model_dump(),
            **_audit_context(http_request, actor),
        )
    except (catalog.CatalogConflictError, ValueError) as exc:
        raise _translate_error(exc) from exc


@router.get("/billers", response_model=list[BillerRead])
def get_billers(
    include_inactive: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    return catalog.list_billers(db, include_inactive)


@router.get("/billers/{biller_id}", response_model=BillerRead)
def get_biller(
    biller_id: UUID,
    db: Session = Depends(get_db),
):
    try:
        return catalog.get_biller(db, biller_id)
    except catalog.CatalogNotFoundError as exc:
        raise _translate_error(exc) from exc


@router.patch("/billers/{biller_id}", response_model=BillerRead)
def update_biller(
    biller_id: UUID,
    request: BillerUpdate,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN)),
):
    try:
        return catalog.update_biller(
            db,
            biller_id,
            request.model_dump(exclude_unset=True),
            **_audit_context(http_request, actor),
        )
    except (
        catalog.CatalogNotFoundError,
        catalog.CatalogConflictError,
        ValueError,
    ) as exc:
        raise _translate_error(exc) from exc


@router.patch("/billers/{biller_id}/deactivate", response_model=BillerRead)
def deactivate_biller(
    biller_id: UUID,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN)),
):
    try:
        return catalog.deactivate_biller(
            db,
            biller_id,
            **_audit_context(http_request, actor),
        )
    except catalog.CatalogNotFoundError as exc:
        raise _translate_error(exc) from exc


# Biller service management


@router.post(
    "/billers/{biller_id}/services",
    response_model=BillerServiceRead,
    status_code=status.HTTP_201_CREATED,
)
def create_service(
    biller_id: UUID,
    request: BillerServiceCreate,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN)),
):
    try:
        return catalog.create_service(
            db,
            biller_id,
            request.model_dump(),
            **_audit_context(http_request, actor),
        )
    except (
        catalog.CatalogNotFoundError,
        catalog.CatalogConflictError,
        ValueError,
    ) as exc:
        raise _translate_error(exc) from exc


@router.get(
    "/billers/{biller_id}/services",
    response_model=list[BillerServiceRead],
)
def get_services(
    biller_id: UUID,
    include_inactive: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    try:
        return catalog.list_services(
            db,
            biller_id,
            include_inactive,
        )
    except catalog.CatalogNotFoundError as exc:
        raise _translate_error(exc) from exc


@router.get("/services/{service_id}", response_model=BillerServiceRead)
def get_service(
    service_id: UUID,
    db: Session = Depends(get_db),
):
    try:
        return catalog.get_service(db, service_id)
    except catalog.CatalogNotFoundError as exc:
        raise _translate_error(exc) from exc


@router.patch("/services/{service_id}", response_model=BillerServiceRead)
def update_service(
    service_id: UUID,
    request: BillerServiceUpdate,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN)),
):
    try:
        return catalog.update_service(
            db,
            service_id,
            request.model_dump(exclude_unset=True),
            **_audit_context(http_request, actor),
        )
    except (
        catalog.CatalogNotFoundError,
        catalog.CatalogConflictError,
        ValueError,
    ) as exc:
        raise _translate_error(exc) from exc


@router.patch(
    "/services/{service_id}/deactivate",
    response_model=BillerServiceRead,
)
def deactivate_service(
    service_id: UUID,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN)),
):
    try:
        return catalog.deactivate_service(
            db,
            service_id,
            **_audit_context(http_request, actor),
        )
    except catalog.CatalogNotFoundError as exc:
        raise _translate_error(exc) from exc


# Service input field management


@router.post(
    "/services/{service_id}/input-fields",
    response_model=ServiceInputFieldRead,
    status_code=status.HTTP_201_CREATED,
)
def create_input_field(
    service_id: UUID,
    request: ServiceInputFieldCreate,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN)),
):
    try:
        return catalog.create_input_field(
            db,
            service_id,
            request.model_dump(),
            **_audit_context(http_request, actor),
        )
    except (
        catalog.CatalogNotFoundError,
        catalog.CatalogConflictError,
        ValueError,
    ) as exc:
        raise _translate_error(exc) from exc


@router.get(
    "/services/{service_id}/input-fields",
    response_model=list[ServiceInputFieldRead],
)
def get_input_fields(
    service_id: UUID,
    db: Session = Depends(get_db),
):
    try:
        return catalog.list_input_fields(db, service_id)
    except catalog.CatalogNotFoundError as exc:
        raise _translate_error(exc) from exc


@router.get(
    "/input-fields/{field_id}",
    response_model=ServiceInputFieldRead,
)
def get_input_field(
    field_id: UUID,
    db: Session = Depends(get_db),
):
    try:
        return catalog.get_input_field(db, field_id)
    except catalog.CatalogNotFoundError as exc:
        raise _translate_error(exc) from exc


@router.patch(
    "/input-fields/{field_id}",
    response_model=ServiceInputFieldRead,
)
def update_input_field(
    field_id: UUID,
    request: ServiceInputFieldUpdate,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN)),
):
    try:
        return catalog.update_input_field(
            db,
            field_id,
            request.model_dump(exclude_unset=True),
            **_audit_context(http_request, actor),
        )
    except (
        catalog.CatalogNotFoundError,
        catalog.CatalogConflictError,
        ValueError,
    ) as exc:
        raise _translate_error(exc) from exc


@router.delete(
    "/input-fields/{field_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_input_field(
    field_id: UUID,
    http_request: Request,
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN)),
):
    try:
        catalog.delete_input_field(
            db,
            field_id,
            **_audit_context(http_request, actor),
        )
    except (
        catalog.CatalogNotFoundError,
        catalog.CatalogConflictError,
    ) as exc:
        raise _translate_error(exc) from exc

    return Response(status_code=status.HTTP_204_NO_CONTENT)
