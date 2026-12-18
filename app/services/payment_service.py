
import re
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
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
from app.models.audit_log import AuditLog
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
EGYPT_TZ = ZoneInfo("Africa/Cairo")


class PaymentServiceError(Exception):
    pass


class ServiceUnavailableError(PaymentServiceError):
    pass


class InvalidInputError(PaymentServiceError):
    pass


class TargetCustomerRequiredError(InvalidInputError):
    pass


class PaymentAuthorizationError(PaymentServiceError):
    pass


class TargetCustomerNotFoundError(PaymentServiceError):
    pass


class TargetCustomerUnavailableError(PaymentServiceError):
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


def _resolve_target_customer(
    db: Session,
    *,
    actor: UserAccount,
    target_customer_id: uuid.UUID | None,
) -> UserAccount:
    if actor.role == UserRole.CUSTOMER:
        if target_customer_id is not None and target_customer_id != actor.id:
            raise PaymentAuthorizationError(
                "Customers can only act on their own account."
            )

        return actor

    if actor.role != UserRole.AGENT:
        raise PaymentAuthorizationError(
            "You do not have permission to perform this action."
        )

    if not actor.is_active or actor.is_blocked:
        raise PaymentAuthorizationError(
            "Agent account is not active or is blocked."
        )

    if target_customer_id is None:
        raise TargetCustomerRequiredError(
            "Agents must provide a target customer_id."
        )

    target = db.get(UserAccount, target_customer_id)

    if target is None:
        raise TargetCustomerNotFoundError("Target customer not found.")

    if target.role != UserRole.CUSTOMER:
        raise TargetCustomerUnavailableError(
            "Payments can only be made on behalf of a customer."
        )

    if not target.is_active or target.is_blocked:
        raise TargetCustomerUnavailableError(
            "The target customer account is unavailable."
        )

    return target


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
    target_customer_id: uuid.UUID | None = None,
) -> dict:
    target_customer = _resolve_target_customer(
        db,
        actor=customer,
        target_customer_id=target_customer_id,
    )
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
        customer_id=target_customer.id,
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
    agent_id: uuid.UUID | None = None,
) -> Payment:
    payment = Payment(
        reference=_generate_reference("PL"),
        idempotency_key=idempotency_key,
        wallet_id=wallet.id,
        customer_id=customer.id,
        agent_id=agent_id,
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
    customer: UserAccount | None = None,
) -> dict:
    return {
        "id": payment.id,
        "reference": payment.reference,
        "status": payment.status.value,
        "amount": payment.amount,
        "fee_amount": payment.fee_amount,
        "commission_amount": payment.commission_amount,
        "total_amount": payment.total_amount,
        "customer_id": payment.customer_id,
        "customer_name": customer.full_name if customer else None,
        "customer_phone": customer.phone_number if customer else None,
        "agent_id": payment.agent_id,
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
    actor: UserAccount | None = None,
) -> Payment:
    acting_user = actor or customer
    payment.failure_code = code
    payment.failure_reason = reason

    transition_payment(
        db,
        payment,
        PaymentStatus.REJECTED,
        reason=reason,
        actor_user_id=acting_user.id,
        actor_role=acting_user.role.value,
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
    actor: UserAccount | None = None,
) -> Payment:
    acting_user = actor or customer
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
                actor_user_id=acting_user.id,
                actor_role=acting_user.role.value,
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
                actor=acting_user,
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
                    actor=acting_user,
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
                actor_user_id=acting_user.id,
                actor_role=acting_user.role.value,
                biller_reference=payment.biller_reference,
            )

        return db.get(Payment, payment.id)

    if payment.status == PaymentStatus.FAILED:
        if hold_id is not None:
            wallet_service.release_wallet_hold(
                db=db,
                wallet_id=wallet.id,
                hold_id=hold_id,
                actor_user_id=acting_user.id,
                actor_role=acting_user.role.value,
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
            actor_user_id=acting_user.id,
            actor_role=acting_user.role.value,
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
            actor_user_id=acting_user.id,
            actor_role=acting_user.role.value,
            failure_code=getattr(exc, "code", "BILLER_REJECTED"),
            failure_reason=str(exc),
        )
        return db.get(Payment, payment.id)
    except (BillerTimeout, BillerUnavailable, BillerProtocolError) as exc:
        mark_payment_unknown(
            db,
            payment.id,
            str(exc),
            actor_user_id=acting_user.id,
            actor_role=acting_user.role.value,
        )
        return db.get(Payment, payment.id)

    if result.outcome == "COMPLETED":
        wallet_service.capture_wallet_hold(
            db=db,
            wallet_id=wallet.id,
            hold_id=hold_id,
            actor_user_id=acting_user.id,
            actor_role=acting_user.role.value,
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
            actor_user_id=acting_user.id,
            actor_role=acting_user.role.value,
        )
        return db.get(Payment, payment.id)

    wallet_service.release_wallet_hold(
        db=db,
        wallet_id=wallet.id,
        hold_id=hold_id,
        actor_user_id=acting_user.id,
        actor_role=acting_user.role.value,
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
    target_customer_id: uuid.UUID | None = None,
) -> dict:
    actor = customer
    target_customer = _resolve_target_customer(
        db,
        actor=actor,
        target_customer_id=target_customer_id,
    )

    if actor.role == UserRole.AGENT:
        if (
            payment.customer_id != target_customer.id
            or payment.agent_id != actor.id
        ):
            raise IdempotencyConflictError(
                "This idempotency key belongs to a different agent, "
                "customer, or request."
            )
    elif (
        payment.customer_id != target_customer.id
        or payment.agent_id is not None
    ):
        raise IdempotencyConflictError(
            "This idempotency key belongs to a different customer or "
            "agent-assisted payment."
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
        return _payment_response(
            payment,
            duplicate=True,
            customer=target_customer,
        )

    service, _ = _get_active_service(db, payment.service_id)

    wallet = db.scalar(
        select(Wallet).where(Wallet.id == payment.wallet_id)
    )

    if wallet is None:
        raise WalletNotFoundError("Wallet not found.")

    payment = _continue_payment(
        db,
        payment=payment,
        customer=target_customer,
        wallet=wallet,
        service=service,
        inquiry=inquiry,
        gateway=gateway,
        actor=actor,
    )

    return _payment_response(
        payment,
        duplicate=True,
        customer=target_customer,
    )


def create_payment(
    db: Session,
    *,
    customer: UserAccount,
    inquiry_reference: str,
    idempotency_key: str,
    gateway: BillerGateway,
    target_customer_id: uuid.UUID | None = None,
    ip_address: str | None = None,
) -> dict:
    key = idempotency_key.strip()

    if not key:
        raise ValueError("Idempotency key cannot be empty.")

    actor = customer
    target_customer = _resolve_target_customer(
        db,
        actor=actor,
        target_customer_id=target_customer_id,
    )
    agent_id = actor.id if actor.role == UserRole.AGENT else None

    existing = db.scalar(
        select(Payment).where(Payment.idempotency_key == key)
    )

    if existing is not None:
        return resume_payment(
            db,
            existing,
            gateway,
            customer=actor,
            inquiry_reference=inquiry_reference,
            target_customer_id=target_customer.id,
        )

    inquiry = db.scalar(
        select(BillInquiry)
        .where(BillInquiry.reference == inquiry_reference)
        .with_for_update()
    )

    if inquiry is None or inquiry.customer_id != target_customer.id:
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
            customer=actor,
            inquiry_reference=inquiry_reference,
            target_customer_id=target_customer.id,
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
        select(Wallet).where(Wallet.user_id == target_customer.id)
    )

    if wallet is None:
        raise WalletNotFoundError(
            "A wallet is required before paying a bill."
        )

    target_customer = db.scalar(
        select(UserAccount)
        .where(UserAccount.id == target_customer.id)
        .with_for_update()
    )

    if target_customer is None:
        raise TargetCustomerNotFoundError("Target customer not found.")

    try:
        risk_service.check_payment(
            db,
            customer=target_customer,
            service=service,
            amount=inquiry.bill_amount,
            actor=actor,
            ip_address=ip_address,
        )
    except risk_service.PaymentRejectedError as exc:
        payment = _create_payment_record(
            db,
            customer=target_customer,
            wallet=wallet,
            service=service,
            inquiry=inquiry,
            idempotency_key=key,
            agent_id=agent_id,
        )
        db.flush()
        payment = _reject_payment(
            db,
            payment=payment,
            customer=target_customer,
            inquiry=inquiry,
            code=exc.code,
            reason=exc.reason,
            actor=actor,
        )
        return _payment_response(payment, customer=target_customer)

    payment = _create_payment_record(
        db,
        customer=target_customer,
        wallet=wallet,
        service=service,
        inquiry=inquiry,
        idempotency_key=key,
        agent_id=agent_id,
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
                customer=actor,
                inquiry_reference=inquiry_reference,
                target_customer_id=target_customer.id,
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
        customer=target_customer,
        wallet=wallet,
        service=service,
        inquiry=inquiry,
        gateway=gateway,
        actor=actor,
    )

    return _payment_response(payment, customer=target_customer)


def record_unauthorized_payment_access(
    db: Session,
    *,
    actor: UserAccount,
    action: str,
    reason: str,
    entity_id: uuid.UUID | None = None,
    ip_address: str | None = None,
    details: dict | None = None,
) -> AuditLog:
    """Persist an audit log record for an unauthorized payment access attempt."""
    target_entity_id = entity_id or uuid.UUID(int=0)
    after_state: dict = {
        "denied": True,
        "action": action,
        "entity_id": str(entity_id) if entity_id is not None else None,
    }
    if details:
        after_state["details"] = details

    audit = AuditLog(
        actor_user_id=actor.id,
        actor_role=actor.role.value,
        action=action,
        entity_type="PAYMENT",
        entity_id=target_entity_id,
        amount=None,
        reason=reason,
        ip_address=ip_address,
        before_state={"authorized": False},
        after_state=after_state,
    )
    db.add(audit)
    db.commit()
    db.refresh(audit)
    return audit


def _normalize_date_from(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        return _as_utc(value)
    return datetime.combine(value, time.min, tzinfo=EGYPT_TZ).astimezone(
        timezone.utc
    )


def _normalize_date_to(value: date | datetime) -> tuple[datetime, bool]:
    if isinstance(value, datetime):
        return _as_utc(value), True
    next_day = datetime.combine(value, time.min, tzinfo=EGYPT_TZ) + timedelta(
        days=1
    )
    return next_day.astimezone(timezone.utc), False


def search_payments(
    db: Session,
    *,
    current_user: UserAccount,
    reference: str | None = None,
    biller_reference: str | None = None,
    customer_id: uuid.UUID | None = None,
    status: PaymentStatus | None = None,
    date_from: date | datetime | None = None,
    date_to: date | datetime | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    """Search payment history for authorized Support and Admin users."""
    if current_user.role not in {UserRole.SUPPORT, UserRole.ADMIN}:
        raise PermissionError(
            "You do not have permission to search payment history."
        )

    if page < 1:
        raise ValueError("Page must be at least 1.")

    if page_size < 1 or page_size > 100:
        raise ValueError("Page size must be between 1 and 100.")

    filters = []

    if reference is not None and reference.strip():
        filters.append(Payment.reference == reference.strip())

    if biller_reference is not None and biller_reference.strip():
        filters.append(Payment.biller_reference == biller_reference.strip())

    if customer_id is not None:
        filters.append(Payment.customer_id == customer_id)

    if status is not None:
        filters.append(Payment.status == status)

    if date_from is not None:
        filters.append(Payment.created_at >= _normalize_date_from(date_from))

    if date_to is not None:
        end_dt, inclusive = _normalize_date_to(date_to)
        if inclusive:
            filters.append(Payment.created_at <= end_dt)
        else:
            filters.append(Payment.created_at < end_dt)

    total = (
        db.scalar(
            select(func.count(Payment.id)).where(*filters)
        )
        or 0
    )

    if total == 0:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "message": "No payments found matching the search criteria.",
        }

    rows = db.execute(
        select(
            Payment,
            UserAccount.full_name.label("customer_name"),
            UserAccount.phone_number.label("customer_phone"),
            BillerService.code.label("service_code"),
            BillerService.name.label("service_name"),
            Biller.code.label("biller_code"),
            Biller.name.label("biller_name"),
        )
        .join(UserAccount, UserAccount.id == Payment.customer_id)
        .join(BillerService, BillerService.id == Payment.service_id)
        .join(Biller, Biller.id == BillerService.biller_id)
        .where(*filters)
        .order_by(Payment.created_at.desc(), Payment.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    items = [
        {
            "id": row.Payment.id,
            "reference": row.Payment.reference,
            "status": row.Payment.status.value,
            "amount": row.Payment.amount,
            "fee_amount": row.Payment.fee_amount,
            "commission_amount": row.Payment.commission_amount,
            "total_amount": row.Payment.total_amount,
            "customer_id": row.Payment.customer_id,
            "customer_name": row.customer_name,
            "customer_phone": row.customer_phone,
            "agent_id": row.Payment.agent_id,
            "biller_code": row.biller_code,
            "biller_name": row.biller_name,
            "service_code": row.service_code,
            "service_name": row.service_name,
            "biller_reference": row.Payment.biller_reference,
            "failure_code": row.Payment.failure_code,
            "failure_reason": row.Payment.failure_reason,
            "created_at": row.Payment.created_at,
            "completed_at": row.Payment.completed_at,
        }
        for row in rows
    ]

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "message": None,
    }


def get_payment_detail(
    db: Session,
    *,
    payment_id: uuid.UUID,
    current_user: UserAccount,
) -> dict:
    payment = db.get(Payment, payment_id)

    if payment is None:
        raise LookupError("Payment not found.")

    is_assigned_agent = (
        current_user.role == UserRole.AGENT
        and payment.agent_id == current_user.id
    )

    if (
        current_user.id != payment.customer_id
        and not is_assigned_agent
        and current_user.role not in {UserRole.ADMIN, UserRole.SUPPORT}
    ):
        raise PermissionError(
            "You do not have permission to view this payment."
        )

    customer_row = db.get(UserAccount, payment.customer_id)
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
        **_payment_response(payment, customer=customer_row),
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
                "actor_user_id": entry.actor_user_id,
                "actor_role": entry.actor_role,
                "details": entry.details,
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
