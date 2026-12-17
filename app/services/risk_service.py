from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import (
    DEFAULT_BASIC_DAILY_LIMIT,
    DEFAULT_MAX_PAYMENT,
    DEFAULT_MIN_PAYMENT,
    DEFAULT_VERIFIED_DAILY_LIMIT,
    get_velocity_block_minutes,
    get_velocity_max_attempts,
    get_velocity_window_seconds,
)
from app.models.audit_log import AuditLog
from app.models.biller_service import BillerService
from app.models.limit_rule import LimitRule, LimitScope
from app.models.payment import Payment, PaymentStatus
from app.models.user import UserAccount, VerificationLevel

ZERO = Decimal("0.00")
MIN_PAYMENT = DEFAULT_MIN_PAYMENT
MAX_PAYMENT = DEFAULT_MAX_PAYMENT
BASIC_DAILY_LIMIT = DEFAULT_BASIC_DAILY_LIMIT
VERIFIED_DAILY_LIMIT = DEFAULT_VERIFIED_DAILY_LIMIT
EGYPT_TZ = ZoneInfo("Africa/Cairo")


class PaymentRejectedError(Exception):
    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _egypt_day_bounds_utc(
    now: datetime | None = None,
) -> tuple[datetime, datetime]:
    current = _as_utc(now or _utcnow()).astimezone(EGYPT_TZ)
    start_egypt = current.replace(hour=0, minute=0, second=0, microsecond=0)
    end_egypt = start_egypt + timedelta(days=1)

    return (
        start_egypt.astimezone(timezone.utc),
        end_egypt.astimezone(timezone.utc),
    )


def _resolve_limits(
    db: Session,
    *,
    customer: UserAccount,
    service: BillerService,
) -> tuple[Decimal, Decimal, Decimal]:
    """Resolve active single and daily limits from DB rules or defaults."""
    candidates = db.scalars(
        select(LimitRule)
        .where(
            LimitRule.is_active.is_(True),
            or_(
                and_(
                    LimitRule.scope == LimitScope.PER_SERVICE,
                    LimitRule.service_id == service.id,
                ),
                and_(
                    LimitRule.scope == LimitScope.GLOBAL,
                    LimitRule.service_id.is_(None),
                ),
            ),
            or_(
                LimitRule.verification_level == customer.verification_level,
                LimitRule.verification_level.is_(None),
            ),
        )
        .order_by(LimitRule.updated_at.desc(), LimitRule.id.desc())
    ).all()

    priority_order = (
        (LimitScope.PER_SERVICE, customer.verification_level),
        (LimitScope.PER_SERVICE, None),
        (LimitScope.GLOBAL, customer.verification_level),
        (LimitScope.GLOBAL, None),
    )

    selected_rule: LimitRule | None = None
    for scope, level in priority_order:
        selected_rule = next(
            (
                rule
                for rule in candidates
                if rule.scope == scope and rule.verification_level == level
            ),
            None,
        )
        if selected_rule is not None:
            break

    if selected_rule is not None:
        return (
            Decimal(selected_rule.min_single_payment),
            Decimal(selected_rule.single_payment_limit),
            Decimal(selected_rule.daily_amount_limit),
        )

    daily_limit = (
        VERIFIED_DAILY_LIMIT
        if customer.verification_level == VerificationLevel.VERIFIED
        else BASIC_DAILY_LIMIT
    )
    return MIN_PAYMENT, MAX_PAYMENT, daily_limit


def _check_velocity(
    db: Session,
    *,
    customer: UserAccount,
    now: datetime,
    actor: UserAccount | None = None,
    ip_address: str | None = None,
) -> None:
    if customer.blocked_until is not None:
        blocked_until_utc = _as_utc(customer.blocked_until)
        if blocked_until_utc > now:
            raise PaymentRejectedError(
                "VELOCITY_BLOCKED",
                "Payment velocity limit exceeded. Please try again later.",
            )
        customer.blocked_until = None
        customer.block_reason = None

    max_attempts = get_velocity_max_attempts()
    window_seconds = get_velocity_window_seconds()
    block_minutes = get_velocity_block_minutes()
    window_start = now - timedelta(seconds=window_seconds)

    recent_attempts = (
        db.scalar(
            select(func.count(Payment.id)).where(
                Payment.customer_id == customer.id,
                Payment.created_at >= window_start,
            )
        )
        or 0
    )

    if recent_attempts >= max_attempts:
        block_until = now + timedelta(minutes=block_minutes)
        block_reason = (
            f"Velocity limit exceeded: more than {max_attempts} payment "
            f"attempts within {window_seconds} seconds."
        )
        before_state = {
            "is_blocked": customer.is_blocked,
            "blocked_until": None,
            "block_reason": None,
        }
        customer.blocked_until = block_until
        customer.block_reason = block_reason
        customer.updated_at = now

        acting_user = actor or customer
        db.add(
            AuditLog(
                actor_user_id=acting_user.id,
                actor_role=acting_user.role.value,
                action="USER_VELOCITY_BLOCK",
                entity_type="USER_ACCOUNT",
                entity_id=customer.id,
                amount=None,
                reason=block_reason,
                ip_address=ip_address,
                before_state=before_state,
                after_state={
                    "is_blocked": customer.is_blocked,
                    "blocked_until": block_until.isoformat(),
                    "block_reason": block_reason,
                },
            )
        )

        raise PaymentRejectedError(
            "VELOCITY_BLOCKED",
            (
                f"Too many payment attempts. Account temporarily blocked for "
                f"{block_minutes} minutes."
            ),
        )


def check_payment(
    db: Session,
    *,
    customer: UserAccount,
    service: BillerService,
    amount: Decimal,
    now: datetime | None = None,
    actor: UserAccount | None = None,
    ip_address: str | None = None,
) -> None:
    """Enforce FR-19 velocity blocking and FR-18 single/daily payment limits."""
    current_now = _as_utc(now or _utcnow())

    _check_velocity(
        db,
        customer=customer,
        now=current_now,
        actor=actor,
        ip_address=ip_address,
    )

    min_single, max_single, daily_limit = _resolve_limits(
        db,
        customer=customer,
        service=service,
    )

    if amount < min_single:
        raise PaymentRejectedError(
            "AMOUNT_BELOW_MINIMUM",
            f"The minimum payment amount is {min_single} EGP.",
        )

    if amount > max_single:
        raise PaymentRejectedError(
            "AMOUNT_ABOVE_MAXIMUM",
            f"The maximum payment amount is {max_single} EGP.",
        )

    if amount < service.min_amount:
        raise PaymentRejectedError(
            "SERVICE_AMOUNT_BELOW_MINIMUM",
            "The amount is below the minimum allowed for this service.",
        )

    if amount > service.max_amount:
        raise PaymentRejectedError(
            "SERVICE_AMOUNT_ABOVE_MAXIMUM",
            "The amount is above the maximum allowed for this service.",
        )

    start_utc, end_utc = _egypt_day_bounds_utc(current_now)

    daily_total = db.scalar(
        select(func.coalesce(func.sum(Payment.amount), ZERO)).where(
            Payment.customer_id == customer.id,
            Payment.status == PaymentStatus.COMPLETED,
            Payment.completed_at.is_not(None),
            Payment.completed_at >= start_utc,
            Payment.completed_at < end_utc,
        )
    )

    daily_total = Decimal(daily_total or ZERO)

    if daily_total + amount > daily_limit:
        raise PaymentRejectedError(
            "DAILY_LIMIT_EXCEEDED",
            (
                "This payment would exceed the daily payment limit "
                f"of {daily_limit} EGP."
            ),
        )


def seed_default_limit_rules(db: Session) -> dict[str, int]:
    """Idempotently seed default GLOBAL LimitRule rows for BASIC and VERIFIED."""
    defaults = (
        (
            VerificationLevel.BASIC,
            MIN_PAYMENT,
            MAX_PAYMENT,
            BASIC_DAILY_LIMIT,
        ),
        (
            VerificationLevel.VERIFIED,
            MIN_PAYMENT,
            MAX_PAYMENT,
            VERIFIED_DAILY_LIMIT,
        ),
    )

    rules_created = 0
    skipped = 0

    for level, min_single, max_single, daily_limit in defaults:
        existing = db.scalar(
            select(LimitRule.id)
            .where(
                LimitRule.scope == LimitScope.GLOBAL,
                LimitRule.service_id.is_(None),
                LimitRule.verification_level == level,
                LimitRule.is_active.is_(True),
            )
            .limit(1)
        )

        if existing is not None:
            skipped += 1
            continue

        db.add(
            LimitRule(
                service_id=None,
                scope=LimitScope.GLOBAL,
                verification_level=level,
                min_single_payment=min_single,
                single_payment_limit=max_single,
                daily_amount_limit=daily_limit,
                daily_txn_limit=0,
                is_active=True,
            )
        )
        rules_created += 1

    db.commit()
    return {
        "rules_created": rules_created,
        "skipped": skipped,
    }
