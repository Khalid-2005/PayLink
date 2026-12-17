import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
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
from app.schemas.configuration import (
    validate_limit_rule_invariants,
    validate_reason,
)
from app.services.audit_service import commit_with_audit, snapshot_entity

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


class LimitRuleNotFoundError(Exception):
    pass


class LimitRuleValidationError(ValueError):
    pass


class LimitRuleConflictError(Exception):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _today_in_egypt(now: datetime | None = None) -> date:
    return _as_utc(now or _utcnow()).astimezone(EGYPT_TZ).date()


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
    at_date: date | None = None,
) -> tuple[Decimal, Decimal, Decimal]:
    """Resolve active single and daily limits from DB rules or defaults."""
    effective_date = at_date or _today_in_egypt()

    candidates = db.scalars(
        select(LimitRule)
        .where(
            LimitRule.is_active.is_(True),
            LimitRule.effective_from <= effective_date,
            or_(
                LimitRule.effective_to.is_(None),
                LimitRule.effective_to >= effective_date,
            ),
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
        .order_by(
            LimitRule.effective_from.desc(),
            LimitRule.updated_at.desc(),
            LimitRule.id.desc(),
        )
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

    effective_date = (
        current_now.astimezone(EGYPT_TZ).date()
        if now is not None
        else None
    )
    min_single, max_single, daily_limit = _resolve_limits(
        db,
        customer=customer,
        service=service,
        at_date=effective_date,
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


def _limit_rule_conflict(_: IntegrityError) -> LimitRuleConflictError:
    return LimitRuleConflictError(
        "The requested limit rule change conflicts with existing data."
    )


def _require_limit_service(
    db: Session,
    service_id: uuid.UUID | None,
) -> None:
    if service_id is not None and db.get(BillerService, service_id) is None:
        raise LimitRuleNotFoundError("Service not found.")


def list_limit_rules(
    db: Session,
    *,
    scope: LimitScope | None = None,
    service_id: uuid.UUID | None = None,
    verification_level: VerificationLevel | None = None,
    include_inactive: bool = False,
) -> list[LimitRule]:
    statement = select(LimitRule).order_by(
        LimitRule.effective_from.desc(),
        LimitRule.updated_at.desc(),
        LimitRule.id.desc(),
    )
    if scope is not None:
        statement = statement.where(LimitRule.scope == scope)
    if service_id is not None:
        statement = statement.where(LimitRule.service_id == service_id)
    if verification_level is not None:
        statement = statement.where(
            LimitRule.verification_level == verification_level
        )
    if not include_inactive:
        statement = statement.where(LimitRule.is_active.is_(True))

    return list(db.scalars(statement).all())


def get_limit_rule(db: Session, rule_id: uuid.UUID) -> LimitRule:
    rule = db.get(LimitRule, rule_id)
    if rule is None:
        raise LimitRuleNotFoundError("Limit rule not found.")
    return rule


def create_limit_rule(
    db: Session,
    data: dict[str, Any],
    *,
    actor_user_id: uuid.UUID,
    actor_role: str,
    reason: str,
    ip_address: str | None = None,
) -> LimitRule:
    clean_reason = validate_reason(reason)

    scope = data["scope"]
    service_id = data.get("service_id")
    min_single_payment = data.get("min_single_payment", MIN_PAYMENT)
    single_payment_limit = data["single_payment_limit"]
    daily_amount_limit = data["daily_amount_limit"]
    daily_txn_limit = data.get("daily_txn_limit", 0)
    effective_from = data.get("effective_from") or _today_in_egypt()
    effective_to = data.get("effective_to")

    try:
        validate_limit_rule_invariants(
            scope=scope,
            service_id=service_id,
            min_single_payment=min_single_payment,
            single_payment_limit=single_payment_limit,
            daily_amount_limit=daily_amount_limit,
            daily_txn_limit=daily_txn_limit,
            effective_from=effective_from,
            effective_to=effective_to,
        )
    except ValueError as exc:
        raise LimitRuleValidationError(str(exc)) from exc

    _require_limit_service(db, service_id)

    now = _utcnow()
    rule = LimitRule(
        service_id=service_id,
        scope=scope,
        verification_level=data.get("verification_level"),
        min_single_payment=min_single_payment,
        single_payment_limit=single_payment_limit,
        daily_amount_limit=daily_amount_limit,
        daily_txn_limit=daily_txn_limit,
        effective_from=effective_from,
        effective_to=effective_to,
        is_active=data.get("is_active", True),
        updated_by=actor_user_id,
        created_at=now,
        updated_at=now,
    )
    db.add(rule)

    commit_with_audit(
        db,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="LIMIT_RULE_CREATE",
        entity_type="LimitRule",
        entity=rule,
        before_state={},
        reason=clean_reason,
        ip_address=ip_address,
        on_conflict=_limit_rule_conflict,
    )

    db.refresh(rule)
    return rule


def update_limit_rule(
    db: Session,
    rule_id: uuid.UUID,
    data: dict[str, Any],
    *,
    actor_user_id: uuid.UUID,
    actor_role: str,
    reason: str,
    ip_address: str | None = None,
) -> LimitRule:
    clean_reason = validate_reason(reason)
    rule = get_limit_rule(db, rule_id)
    before_state = snapshot_entity(rule)

    payload = {k: v for k, v in data.items() if k != "reason"}
    non_nullable = (
        "scope",
        "min_single_payment",
        "single_payment_limit",
        "daily_amount_limit",
        "daily_txn_limit",
        "effective_from",
        "is_active",
    )
    for key in non_nullable:
        if key in payload and payload[key] is None:
            raise LimitRuleValidationError(f"{key} cannot be null.")

    merged_scope = payload.get("scope", rule.scope)
    merged_service_id = (
        payload["service_id"] if "service_id" in payload else rule.service_id
    )
    merged_verification_level = (
        payload["verification_level"]
        if "verification_level" in payload
        else rule.verification_level
    )
    merged_min_single = payload.get(
        "min_single_payment", rule.min_single_payment
    )
    merged_single_limit = payload.get(
        "single_payment_limit", rule.single_payment_limit
    )
    merged_daily_amount = payload.get(
        "daily_amount_limit", rule.daily_amount_limit
    )
    merged_daily_txn = payload.get("daily_txn_limit", rule.daily_txn_limit)
    merged_effective_from = payload.get("effective_from", rule.effective_from)
    merged_effective_to = (
        payload["effective_to"]
        if "effective_to" in payload
        else rule.effective_to
    )
    merged_is_active = payload.get("is_active", rule.is_active)

    try:
        validate_limit_rule_invariants(
            scope=merged_scope,
            service_id=merged_service_id,
            min_single_payment=merged_min_single,
            single_payment_limit=merged_single_limit,
            daily_amount_limit=merged_daily_amount,
            daily_txn_limit=merged_daily_txn,
            effective_from=merged_effective_from,
            effective_to=merged_effective_to,
        )
    except ValueError as exc:
        raise LimitRuleValidationError(str(exc)) from exc

    _require_limit_service(db, merged_service_id)

    rule.scope = merged_scope
    rule.service_id = merged_service_id
    rule.verification_level = merged_verification_level
    rule.min_single_payment = merged_min_single
    rule.single_payment_limit = merged_single_limit
    rule.daily_amount_limit = merged_daily_amount
    rule.daily_txn_limit = merged_daily_txn
    rule.effective_from = merged_effective_from
    rule.effective_to = merged_effective_to
    rule.is_active = merged_is_active
    rule.updated_by = actor_user_id
    rule.updated_at = _utcnow()

    commit_with_audit(
        db,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="LIMIT_RULE_UPDATE",
        entity_type="LimitRule",
        entity=rule,
        before_state=before_state,
        reason=clean_reason,
        ip_address=ip_address,
        on_conflict=_limit_rule_conflict,
    )

    db.refresh(rule)
    return rule


def deactivate_limit_rule(
    db: Session,
    rule_id: uuid.UUID,
    *,
    actor_user_id: uuid.UUID,
    actor_role: str,
    reason: str,
    ip_address: str | None = None,
) -> LimitRule:
    clean_reason = validate_reason(reason)
    rule = get_limit_rule(db, rule_id)
    before_state = snapshot_entity(rule)

    rule.is_active = False
    rule.updated_by = actor_user_id
    rule.updated_at = _utcnow()

    commit_with_audit(
        db,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="LIMIT_RULE_DEACTIVATE",
        entity_type="LimitRule",
        entity=rule,
        before_state=before_state,
        reason=clean_reason,
        ip_address=ip_address,
        on_conflict=_limit_rule_conflict,
    )

    db.refresh(rule)
    return rule
