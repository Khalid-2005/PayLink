
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.biller import Biller
from app.models.biller_service import BillerService
from app.models.payment_field_value import PaymentFieldValue
from app.models.service_input_field import ServiceInputField


class CatalogNotFoundError(Exception):
    pass


class CatalogConflictError(Exception):
    pass


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise CatalogConflictError(
            "The requested change conflicts with existing catalog data"
        ) from exc


def get_biller(db: Session, biller_id: UUID) -> Biller:
    biller = db.get(Biller, biller_id)
    if biller is None:
        raise CatalogNotFoundError("Biller not found")
    return biller


def list_billers(
    db: Session,
    include_inactive: bool = False,
) -> list[Biller]:
    statement = select(Biller).order_by(Biller.name)

    if not include_inactive:
        statement = statement.where(Biller.is_active.is_(True))

    return list(db.scalars(statement).all())


def create_biller(db: Session, data: dict) -> Biller:
    biller = Biller(**data)
    db.add(biller)
    _commit(db)
    db.refresh(biller)
    return biller


def update_biller(db: Session, biller_id: UUID, data: dict) -> Biller:
    biller = get_biller(db, biller_id)

    for key, value in data.items():
        setattr(biller, key, value)

    _commit(db)
    db.refresh(biller)
    return biller


def deactivate_biller(db: Session, biller_id: UUID) -> Biller:
    biller = get_biller(db, biller_id)
    biller.is_active = False

    _commit(db)
    db.refresh(biller)
    return biller


def get_service(db: Session, service_id: UUID) -> BillerService:
    service = db.get(BillerService, service_id)
    if service is None:
        raise CatalogNotFoundError("Service not found")
    return service


def list_services(
    db: Session,
    biller_id: UUID,
    include_inactive: bool = False,
) -> list[BillerService]:
    biller = get_biller(db, biller_id)

    statement = (
        select(BillerService)
        .where(BillerService.biller_id == biller.id)
        .order_by(BillerService.name)
    )

    if not include_inactive and biller.is_active:
        statement = statement.where(BillerService.is_active.is_(True))
    elif not include_inactive:
        return []

    return list(db.scalars(statement).all())


def create_service(
    db: Session,
    biller_id: UUID,
    data: dict,
) -> BillerService:
    biller = get_biller(db, biller_id)

    if not biller.is_active:
        raise CatalogConflictError(
            "Cannot add a service to an inactive biller"
        )

    service = BillerService(biller_id=biller_id, **data)
    db.add(service)
    _commit(db)
    db.refresh(service)
    return service


def update_service(
    db: Session,
    service_id: UUID,
    data: dict,
) -> BillerService:
    service = get_service(db, service_id)

    min_amount = data.get("min_amount", service.min_amount)
    max_amount = data.get("max_amount", service.max_amount)

    if min_amount > max_amount:
        raise ValueError(
            "Minimum amount cannot exceed maximum amount"
        )

    for key, value in data.items():
        setattr(service, key, value)

    _commit(db)
    db.refresh(service)
    return service


def deactivate_service(
    db: Session,
    service_id: UUID,
) -> BillerService:
    service = get_service(db, service_id)
    service.is_active = False

    _commit(db)
    db.refresh(service)
    return service


def get_input_field(
    db: Session,
    field_id: UUID,
) -> ServiceInputField:
    field = db.get(ServiceInputField, field_id)
    if field is None:
        raise CatalogNotFoundError("Input field not found")
    return field


def list_input_fields(
    db: Session,
    service_id: UUID,
) -> list[ServiceInputField]:
    get_service(db, service_id)

    statement = (
        select(ServiceInputField)
        .where(ServiceInputField.service_id == service_id)
        .order_by(
            ServiceInputField.display_order,
            ServiceInputField.field_key,
        )
    )

    return list(db.scalars(statement).all())


def create_input_field(
    db: Session,
    service_id: UUID,
    data: dict,
) -> ServiceInputField:
    service = get_service(db, service_id)

    if not service.is_active:
        raise CatalogConflictError(
            "Cannot add an input field to an inactive service"
        )

    biller = get_biller(db, service.biller_id)
    if not biller.is_active:
        raise CatalogConflictError(
            "Cannot add an input field to an inactive biller"
        )

    field = ServiceInputField(service_id=service_id, **data)
    db.add(field)
    _commit(db)
    db.refresh(field)
    return field


def update_input_field(
    db: Session,
    field_id: UUID,
    data: dict,
) -> ServiceInputField:
    field = get_input_field(db, field_id)

    for key, value in data.items():
        setattr(field, key, value)

    _commit(db)
    db.refresh(field)
    return field


def delete_input_field(db: Session, field_id: UUID) -> None:
    field = get_input_field(db, field_id)

    existing_value = db.scalar(
        select(PaymentFieldValue.id)
        .where(PaymentFieldValue.field_id == field_id)
        .limit(1)
    )

    if existing_value is not None:
        raise CatalogConflictError(
            "Cannot delete an input field referenced by a payment"
        )

    db.delete(field)
    _commit(db)
