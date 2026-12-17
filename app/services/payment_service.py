
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.integrations.billers.base import (
    BillerInquiryRequest,
    BillerPaymentRequest,
    BillerProtocolError,
    BillerRejected,
    BillerTimeout,
    BillerUnavailable,
    BillerValidationError,
)
from app.integrations.billers.config import get_inquiry_ttl_minutes
from app.integrations.billers.registry import BillerGateway
from app.models.bill_inquiry import BillInquiry, BillInquiryStatus
from app.models.biller import Biller
from app.models.biller_service import BillerService
from app.models.payment import Payment, PaymentStatus
from app.models.payment_field_value import PaymentFieldValue
from app.models.payment_status_history import PaymentStatusHistory
from app.models.service_input_field import InputDataType, ServiceInputField
from app.models.user import UserAccount, UserRole
from app.models.wallet import Wallet
from app.models.wallet_hold import WalletHold
from app.services import fee_service, risk_service, wallet_service
from app.services.payment_state import (
    claim_payment_for_biller,
    mark_payment_unknown,
    transition_payment,
)

ZERO = Decimal("0.00")


class PaymentServiceError(Exception):
    pass


class ServiceUnavailableError(PaymentServiceError):
    pass


class InvalidInputError(PaymentServiceError):
    pass


class InquiryNotFoundError(PaymentServiceError):
    pass


class InquiryExpiredError(PaymentServiceError):
    pass


class InquiryConsumedError(PaymentServiceError):
    pass


class IdempotencyConflictError(PaymentServiceError):
    pass


class WalletNotFoundError(PaymentServiceError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _generate_reference(prefix: str) -> str:
    return (
        f"{prefix}-{datetime.now(timezone.utc):%Y%m%d}-"
        f"{uuid.uuid4().hex[:12].upper()}"
    )


def _get_active_service(
    db: Session,
    service_id: uuid.UUID,
) -> tuple[BillerService, Biller]:
    service = db.get(BillerService, service_id)

    if service is None or not service.is_active:
        raise ServiceUnavailableError(
            "The selected service is not available."
        )

    biller = db.get(Biller, service.biller_id)

    if biller is None or not biller.is_active:
        raise ServiceUnavailableError(
            "The selected biller is not available."
        )

    return service, biller


def _validate_field_value(
    field: ServiceInputField,
    value: str,
) -> None:
    if field.data_type == InputDataType.NUMBER:
        if not re.fullmatch(r"\d+", value):
            raise InvalidInputError(
                f"{field.label} must contain digits only."
            )
    elif field.data_type == InputDataType.PHONE:
        if not re.fullmatch(r"\+?\d{7,15}", value):
            raise InvalidInputError(
                f"{field.label} is not a valid phone number."
            )
    elif field.data_type == InputDataType.METER:
        if not re.fullmatch(r"[A-Za-z0-9\-]{3,50}", value):
            raise InvalidInputError(
                f"{field.label} is not a valid meter number."
            )

    if field.validation_regex:
        if not re.fullmatch(field.validation_regex, value):
            raise InvalidInputError(
                f"{field.label} does not match the required format."
            )


def _validate_input_values(
    db: Session,
    service_id: uuid.UUID,
    input_values: dict[str, str],
) -> dict[str, str]:
    fields = db.scalars(
        select(ServiceInputField).where(
            ServiceInputField.service_id == service_id
        )
    ).all()

    field_map = {field.field_key: field for field in fields}

    unknown = set(input_values) - set(field_map)

    if unknown:
        raise InvalidInputError(
            "Unknown service input fields: "
            + ", ".join(sorted(unknown))
        )

    normalized: dict[str, str] = {}

    for field in fields:
        raw_value = input_values.get(field.field_key)

        if raw_value is None or str(raw_value).strip() == "":
            if field.is_required:
                raise InvalidInputError(
                    f"{field.label} is required."
                )
            continue

        value = str(raw_value).strip()
        _validate_field_value(field, value)
        normalized[field.field_key] = value

    return normalized


def create_bill_inquiry(
    db: Session,
    *,
    customer: UserAccount,
    service_id: uuid.UUID,
    input_values: dict[str, str],
    gateway: BillerGateway,
) -> dict:
    service, biller = _get_active_service(db, service_id)
    normalized_values = _validate_input_values(
        db,
        service.id,
        input_values,
    )

    adapter = gateway.get_adapter(biller)

    result = adapter.inquire(
        BillerInquiryRequest(
            service_code=service.code,
            input_values=normalized_values,
        )
    )

    bill_amount = result.bill_amount

    if bill_amount < service.min_amount:
        raise BillerValidationError(
            "The bill amount is below the minimum for this service."
        )

    if bill_amount > service.max_amount:
        raise BillerValidationError(
            "The bill amount is above the maximum for this service."
        )

    fee = fee_service.calculate_fee(
        db,
        service_id=service.id,
        biller_id=biller.id,
        amount=bill_amount,
    )

    inquiry = BillInquiry(
        reference=_generate_reference("INQ"),
        customer_id=customer.id,
        biller_id=biller.id,
        service_id=service.id,
        input_values=normalized_values,
        bill_amount=bill_amount,
        fee_amount=fee.fee_amount,
        total_amount=fee.total_amount,
        promotion_id=fee.promotion_id,
        biller_reference=result.biller_reference,
        status=BillInquiryStatus.ACTIVE,
        raw_response=result.raw,
        expires_at=_now()
        + timedelta(minutes=get_inquiry_ttl_minutes()),
    )

    db.add(inquiry)
    db.commit()
    db.refresh(inquiry)

    return {
        "reference": inquiry.reference,
        "biller_code": biller.code,
        "service_code": service.code,
        "bill_amount": inquiry.bill_amount,
        "fee_amount": inquiry.fee_amount,
        "total_amount": inquiry.total_amount,
        "biller_reference": inquiry.biller_reference,
        "expires_at": inquiry.expires_at,
    }


def _create_payment_record(
    db: Session,
    *,
    customer: UserAccount,
    wallet: Wallet,
    service: BillerService,
    inquiry: BillInquiry,
    idempotency_key: str,
) -> Payment:
    payment = Payment(
        reference=_generate_reference("PL"),
        idempotency_key=idempotency_key,
        wallet_id=wallet.id,
        customer_id=customer.id,
        service_id=service.id,
        inquiry_id=inquiry.id,
        promotion_id=inquiry.promotion_id,
        amount=inquiry.bill_amount,
        fee_amount=inquiry.fee_amount,
        commission_amount=ZERO,
        total_amount=inquiry.total_amount,
        status=PaymentStatus.INITIATED,
    )

    db.add(payment)
    return payment


def _copy_field_values(
    db: Session,
    *,
    payment: Payment,
    inquiry: BillInquiry,
) -> None:
    fields = db.scalars(
        select(ServiceInputField).where(
            ServiceInputField.service_id == inquiry.service_id
        )
    ).all()

    field_map = {field.field_key: field for field in fields}

    for key, value in inquiry.input_values.items():
        field = field_map.get(key)

        if field is None:
            raise InvalidInputError(
                f"The service input field {key!r} is no longer available."
            )

        db.add(
            PaymentFieldValue(
                payment_id=payment.id,
                field_id=field.id,
                value=str(value),
            )
        )


def _payment_response(
    payment: Payment,
    *,
    duplicate: bool = False,
) -> dict:
    return {
        "id": payment.id,
        "reference": payment.reference,
        "status": payment.status.value,
        "amount": payment.amount,
        "fee_amount": payment.fee_amount,
        "total_amount": payment.total_amount,
        "biller_reference": payment.biller_reference,
        "failure_code": payment.failure_code,
        "failure_reason": payment.failure_reason,
        "created_at": payment.created_at,
        "completed_at": payment.completed_at,
        "duplicate": duplicate,
    }


def _reject_payment(
    db: Session,
    *,
    payment: Payment,
    customer: UserAccount,
    inquiry: BillInquiry,
    code: str,
    reason: str,
) -> Payment:
    payment.failure_code = code
    payment.failure_reason = reason

    transition_payment(
        db,
        payment,
        PaymentStatus.REJECTED,
        reason=reason,
        actor_user_id=customer.id,
        actor_role=customer.role.value,
        details={"failure_code": code},
    )

    inquiry.status = BillInquiryStatus.CONSUMED
    inquiry.consumed_at = _now()

    db.commit()
    db.refresh(payment)

    return payment


def _continue_payment(
    db: Session,
    *,
    payment: Payment,
    customer: UserAccount,
    wallet: Wallet,
    service: BillerService,
    inquiry: BillInquiry,
    gateway: BillerGateway,
) -> Payment:
    hold = db.scalar(
        select(WalletHold).where(
            WalletHold.payment_id == payment.id
        )
    )

    if payment.status == PaymentStatus.INITIATED:
        try:
            hold_result = wallet_service.create_wallet_hold(
                db=db,
                wallet_id=wallet.id,
                payment_id=payment.id,
                actor_user_id=customer.id,
                actor_role=customer.role.value,
            )
        except wallet_service.WalletUnavailableError as exc:
            payment = db.get(Payment, payment.id)
            return _reject_payment(
                db,
                payment=payment,
                customer=customer,
                inquiry=inquiry,
                code="WALLET_UNAVAILABLE",
                reason=str(exc),
            )
        except wallet_service.HoldConflictError as exc:
            payment = db.get(Payment, payment.id)
            if payment.status == PaymentStatus.INITIATED:
                return _reject_payment(
                    db,
                    payment=payment,
                    customer=customer,
                    inquiry=inquiry,
                    code="HOLD_CONFLICT",
                    reason=str(exc),
                )
            return payment

        hold_id = hold_result["hold_id"]
        payment = db.get(Payment, payment.id)
    else:
        hold_id = hold.id if hold is not None else None

    claimed = False

    if payment.status == PaymentStatus.FUNDS_HELD:
        payment, claimed = claim_payment_for_biller(db, payment.id)
        hold = db.scalar(
            select(WalletHold).where(
                WalletHold.payment_id == payment.id
            )
        )
        hold_id = hold.id if hold is not None else hold_id

        if not claimed:
            return payment

    if (
        payment.status == PaymentStatus.SENT_TO_BILLER
        and payment.biller_reference
    ):
        if hold_id is None and hold is not None:
            hold_id = hold.id

        if hold_id is not None:
            wallet_service.capture_wallet_hold(
                db=db,
                wallet_id=wallet.id,
                hold_id=hold_id,
                actor_user_id=customer.id,
                actor_role=customer.role.value,
                biller_reference=payment.biller_reference,
            )

        return db.get(Payment, payment.id)

    if payment.status == PaymentStatus.FAILED:
        if hold_id is not None:
            wallet_service.release_wallet_hold(
                db=db,
                wallet_id=wallet.id,
                hold_id=hold_id,
                actor_user_id=customer.id,
                actor_role=customer.role.value,
            )

        return db.get(Payment, payment.id)

    if payment.status != PaymentStatus.SENT_TO_BILLER:
        return payment

    if not claimed:
        # Another request already claimed this payment and is talking to
        # the biller. Do not call the biller a second time.
        return payment

    if hold_id is None:
        mark_payment_unknown(
            db,
            payment.id,
            "The wallet hold for this payment could not be found.",
        )
        return db.get(Payment, payment.id)

    biller = db.get(Biller, service.biller_id)
    adapter = gateway.get_adapter(biller)

    try:
        result = adapter.pay(
            BillerPaymentRequest(
                payment_reference=payment.reference,
                biller_reference=inquiry.biller_reference,
                service_code=service.code,
                input_values=inquiry.input_values,
                amount=payment.amount,
            )
        )
    except (BillerRejected, BillerValidationError) as exc:
        wallet_service.release_wallet_hold(
            db=db,
            wallet_id=wallet.id,
            hold_id=hold_id,
            actor_user_id=customer.id,
            actor_role=customer.role.value,
            failure_code=getattr(exc, "code", "BILLER_REJECTED"),
            failure_reason=str(exc),
        )
        return db.get(Payment, payment.id)
    except (BillerTimeout, BillerUnavailable, BillerProtocolError) as exc:
        mark_payment_unknown(db, payment.id, str(exc))
        return db.get(Payment, payment.id)

    if result.outcome == "COMPLETED":
        wallet_service.capture_wallet_hold(
            db=db,
            wallet_id=wallet.id,
            hold_id=hold_id,
            actor_user_id=customer.id,
            actor_role=customer.role.value,
            biller_reference=result.biller_reference,
        )
        return db.get(Payment, payment.id)

    if result.outcome == "UNKNOWN":
        mark_payment_unknown(
            db,
            payment.id,
            result.failure_message
            or "The biller reported an unknown payment outcome.",
            failure_code=result.failure_code or "BILLER_UNKNOWN",
        )
        return db.get(Payment, payment.id)

    wallet_service.release_wallet_hold(
        db=db,
        wallet_id=wallet.id,
        hold_id=hold_id,
        actor_user_id=customer.id,
        actor_role=customer.role.value,
        failure_code=result.failure_code,
        failure_reason=result.failure_message,
    )
    return db.get(Payment, payment.id)


def resume_payment(
    db: Session,
    payment: Payment,
    gateway: BillerGateway,
    customer: UserAccount,
    inquiry_reference: str,
) -> dict:
    if payment.customer_id != customer.id:
        raise IdempotencyConflictError(
            "This idempotency key belongs to a different customer."
        )

    inquiry = (
        db.get(BillInquiry, payment.inquiry_id)
        if payment.inquiry_id is not None
        else None
    )

    if inquiry is None or inquiry.reference != inquiry_reference:
        raise IdempotencyConflictError(
            "This idempotency key was already used for a different request."
        )

    if payment.status in {
        PaymentStatus.COMPLETED,
        PaymentStatus.REJECTED,
        PaymentStatus.REFUNDED,
        PaymentStatus.UNKNOWN,
    }:
        return _payment_response(payment, duplicate=True)

    service, _ = _get_active_service(db, payment.service_id)

    wallet = db.scalar(
        select(Wallet).where(Wallet.id == payment.wallet_id)
    )

    if wallet is None:
        raise WalletNotFoundError("Wallet not found.")

    payment = _continue_payment(
        db,
        payment=payment,
        customer=customer,
        wallet=wallet,
        service=service,
        inquiry=inquiry,
        gateway=gateway,
    )

    return _payment_response(payment, duplicate=True)


def create_payment(
    db: Session,
    *,
    customer: UserAccount,
    inquiry_reference: str,
    idempotency_key: str,
    gateway: BillerGateway,
) -> dict:
    key = idempotency_key.strip()

    if not key:
        raise ValueError("Idempotency key cannot be empty.")

    existing = db.scalar(
        select(Payment).where(Payment.idempotency_key == key)
    )

    if existing is not None:
        return resume_payment(
            db,
            existing,
            gateway,
            customer=customer,
            inquiry_reference=inquiry_reference,
        )

    inquiry = db.scalar(
        select(BillInquiry)
        .where(BillInquiry.reference == inquiry_reference)
        .with_for_update()
    )

    if inquiry is None or inquiry.customer_id != customer.id:
        raise InquiryNotFoundError("Bill inquiry not found.")

    # A concurrent request with the same idempotency key may have committed
    # while we waited for the inquiry row lock. Re-check under the lock before
    # treating the consumed inquiry as a conflict.
    existing = db.scalar(
        select(Payment).where(Payment.idempotency_key == key)
    )

    if existing is not None:
        return resume_payment(
            db,
            existing,
            gateway,
            customer=customer,
            inquiry_reference=inquiry_reference,
        )

    if inquiry.status == BillInquiryStatus.CONSUMED:
        raise InquiryConsumedError(
            "This bill inquiry has already been used for a payment."
        )

    if inquiry.status == BillInquiryStatus.EXPIRED:
        raise InquiryExpiredError("This bill inquiry has expired.")

    if inquiry.status != BillInquiryStatus.ACTIVE:
        raise InquiryExpiredError("This bill inquiry is not available.")

    if _as_utc(inquiry.expires_at) <= _now():
        inquiry.status = BillInquiryStatus.EXPIRED
        db.commit()
        raise InquiryExpiredError("This bill inquiry has expired.")

    service, _ = _get_active_service(db, inquiry.service_id)

    wallet = db.scalar(
        select(Wallet).where(Wallet.user_id == customer.id)
    )

    if wallet is None:
        raise WalletNotFoundError(
            "A wallet is required before paying a bill."
        )

    try:
        risk_service.check_payment(
            db,
            customer=customer,
            service=service,
            amount=inquiry.bill_amount,
        )
    except risk_service.PaymentRejectedError as exc:
        payment = _create_payment_record(
            db,
            customer=customer,
            wallet=wallet,
            service=service,
            inquiry=inquiry,
            idempotency_key=key,
        )
        db.flush()
        payment = _reject_payment(
            db,
            payment=payment,
            customer=customer,
            inquiry=inquiry,
            code=exc.code,
            reason=exc.reason,
        )
        return _payment_response(payment)

    payment = _create_payment_record(
        db,
        customer=customer,
        wallet=wallet,
        service=service,
        inquiry=inquiry,
        idempotency_key=key,
    )

    try:
        db.flush()
    except IntegrityError:
        db.rollback()

        existing = db.scalar(
            select(Payment).where(Payment.idempotency_key == key)
        )

        if existing is not None:
            return resume_payment(
                db,
                existing,
                gateway,
                customer=customer,
                inquiry_reference=inquiry_reference,
            )

        raise InquiryConsumedError(
            "This bill inquiry has already been used for a payment."
        ) from None

    try:
        _copy_field_values(db, payment=payment, inquiry=inquiry)
    except InvalidInputError:
        db.rollback()
        raise

    inquiry.status = BillInquiryStatus.CONSUMED
    inquiry.consumed_at = _now()

    db.commit()
    db.refresh(payment)

    payment = _continue_payment(
        db,
        payment=payment,
        customer=customer,
        wallet=wallet,
        service=service,
        inquiry=inquiry,
        gateway=gateway,
    )

    return _payment_response(payment)


def get_payment_detail(
    db: Session,
    *,
    payment_id: uuid.UUID,
    current_user: UserAccount,
) -> dict:
    payment = db.get(Payment, payment_id)

    if payment is None:
        raise LookupError("Payment not found.")

    if (
        current_user.id != payment.customer_id
        and current_user.role not in {UserRole.ADMIN, UserRole.SUPPORT}
    ):
        raise PermissionError(
            "You do not have permission to view this payment."
        )

    service = db.get(BillerService, payment.service_id)
    biller = db.get(Biller, service.biller_id) if service else None

    field_rows = db.execute(
        select(
            ServiceInputField.field_key,
            ServiceInputField.label,
            PaymentFieldValue.value,
        )
        .join(
            PaymentFieldValue,
            PaymentFieldValue.field_id == ServiceInputField.id,
        )
        .where(PaymentFieldValue.payment_id == payment.id)
        .order_by(ServiceInputField.display_order)
    ).all()

    history = db.scalars(
        select(PaymentStatusHistory)
        .where(PaymentStatusHistory.payment_id == payment.id)
        .order_by(
            PaymentStatusHistory.created_at,
            PaymentStatusHistory.id,
        )
    ).all()

    return {
        **_payment_response(payment),
        "biller_code": biller.code if biller else None,
        "biller_name": biller.name if biller else None,
        "service_code": service.code if service else None,
        "service_name": service.name if service else None,
        "field_values": [
            {
                "field_key": row.field_key,
                "label": row.label,
                "value": row.value,
            }
            for row in field_rows
        ],
        "history": [
            {
                "from_status": (
                    entry.from_status.value
                    if entry.from_status is not None
                    else None
                ),
                "to_status": entry.to_status.value,
                "reason": entry.reason,
                "actor_role": entry.actor_role,
                "created_at": entry.created_at,
            }
            for entry in history
        ],
    }


# Compatibility re-export; the primary implementation lives in
# app.services.payment_retry_service.
from app.services.payment_retry_service import (  # noqa: E402,F401
    apply_reconciliation_outcome,
)
