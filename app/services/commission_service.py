import uuid
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.commission_rule import CommissionRule
from app.models.ledger import (
    AccountType,
    LedgerDirection,
    LedgerEntry,
    LedgerEntryType,
    ReferenceType,
)
from app.models.payment import Payment, PaymentStatus
from app.models.wallet import Wallet, WalletStatus
from app.services.ledger_utils import add_financial_audit, get_ledger_balance

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
DEFAULT_COMMISSION_RATE = Decimal("0.4000")
EGYPT_TZ = ZoneInfo("Africa/Cairo")


class CommissionConfigurationError(Exception):
    """Raised when no active agent commission rule can be found."""


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _today_in_egypt() -> date:
    return datetime.now(timezone.utc).astimezone(EGYPT_TZ).date()


def _date_in_egypt(value: datetime | None) -> date | None:
    if value is None:
        return None

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)

    return value.astimezone(EGYPT_TZ).date()


def _as_decimal(value: Decimal | int | str) -> Decimal:
    if isinstance(value, float) or not isinstance(value, (Decimal, int, str)):
        raise CommissionConfigurationError(
            "Commission configuration values must be Decimals."
        )

    decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))

    if not decimal_value.is_finite():
        raise CommissionConfigurationError(
            "Commission configuration values must be finite."
        )

    return decimal_value


def get_active_commission_rate(
    db: Session,
    *,
    at_date: date | None = None,
) -> Decimal:
    effective_date = at_date or _today_in_egypt()

    rule = db.scalar(
        select(CommissionRule)
        .where(
            CommissionRule.is_active.is_(True),
            CommissionRule.effective_from <= effective_date,
            or_(
                CommissionRule.effective_to.is_(None),
                CommissionRule.effective_to >= effective_date,
            ),
        )
        .order_by(
            CommissionRule.effective_from.desc(),
            CommissionRule.created_at.desc(),
            CommissionRule.id.desc(),
        )
        .limit(1)
    )

    if rule is None:
        raise CommissionConfigurationError(
            "No active agent commission rule is configured."
        )

    return _as_decimal(rule.rate)


def calculate_commission(
    db: Session,
    fee_amount: Decimal,
    at_date: date | None = None,
) -> Decimal:
    fee = _as_decimal(fee_amount)

    if fee < ZERO:
        raise ValueError("Fee amount cannot be negative.")

    fee = _money(fee)
    if fee == ZERO:
        return ZERO

    rate = get_active_commission_rate(db, at_date=at_date)

    return _money(fee * rate)


def _get_or_create_agent_wallet(
    db: Session,
    agent_id: uuid.UUID,
) -> Wallet:
    wallet = db.scalar(
        select(Wallet)
        .where(Wallet.user_id == agent_id)
        .with_for_update()
    )

    if wallet is not None:
        return wallet

    wallet = Wallet(
        user_id=agent_id,
        currency="EGP",
        status=WalletStatus.ACTIVE,
    )
    try:
        # Use a savepoint so a concurrent wallet insert doesn't roll back
        # the surrounding payment-capture / commission transaction.
        with db.begin_nested():
            db.add(wallet)
            db.flush()
    except IntegrityError:
        wallet = db.scalar(
            select(Wallet)
            .where(Wallet.user_id == agent_id)
            .with_for_update()
        )
        if wallet is None:
            raise

    return wallet


def credit_agent_commission(
    db: Session,
    payment: Payment,
) -> LedgerEntry | None:
    """Credit an agent's wallet commission for a completed payment.

    The caller is responsible for committing the payment transition, ledger
    entry, and audit record in the same transaction.
    """
    if payment.agent_id is None:
        return None

    if payment.status != PaymentStatus.COMPLETED:
        return None

    idempotency_key = f"payment:{payment.id}:commission"

    existing = db.scalar(
        select(LedgerEntry).where(
            LedgerEntry.idempotency_key == idempotency_key
        )
    )

    if existing is not None:
        payment.commission_amount = existing.amount
        return existing

    commission = calculate_commission(
        db,
        payment.fee_amount,
        at_date=_date_in_egypt(payment.completed_at),
    )

    if commission <= ZERO:
        payment.commission_amount = ZERO
        return None

    agent_wallet = _get_or_create_agent_wallet(db, payment.agent_id)
    current_balance = get_ledger_balance(db, agent_wallet.id)

    entry = LedgerEntry(
        entry_group_id=payment.id,
        wallet_id=agent_wallet.id,
        hold_id=None,
        account_type=AccountType.USER_WALLET,
        entry_type=LedgerEntryType.COMMISSION,
        direction=LedgerDirection.CREDIT,
        amount=commission,
        running_balance=current_balance + commission,
        reference_type=ReferenceType.PAYMENT,
        reference_id=payment.id,
        idempotency_key=idempotency_key,
    )

    db.add(entry)
    payment.commission_amount = commission
    db.flush()

    add_financial_audit(
        db,
        actor_user_id=payment.agent_id,
        actor_role="AGENT",
        action="AGENT_COMMISSION",
        entry=entry,
        reason=(
            "Agent commission credited for completed payment "
            f"{payment.reference}."
        ),
        before_state={
            "wallet_id": str(agent_wallet.id),
            "agent_id": str(payment.agent_id),
            "payment_id": str(payment.id),
            "ledger_balance": str(current_balance),
        },
        after_state={
            "wallet_id": str(agent_wallet.id),
            "agent_id": str(payment.agent_id),
            "payment_id": str(payment.id),
            "ledger_balance": str(current_balance + commission),
            "amount": str(commission),
            "payment_fee_amount": str(payment.fee_amount),
        },
    )

    return entry


def seed_default_commission_rule(
    db: Session,
    *,
    rate: Decimal = DEFAULT_COMMISSION_RATE,
    effective_from: date | None = None,
) -> tuple[CommissionRule, bool]:
    """Create the default 40% commission rule idempotently."""
    seed_date = effective_from or _today_in_egypt()
    normalized_rate = _as_decimal(rate).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )

    if normalized_rate < ZERO:
        raise ValueError("Commission rate cannot be negative.")

    existing = db.scalar(
        select(CommissionRule)
        .where(
            CommissionRule.is_active.is_(True),
            CommissionRule.rate == normalized_rate,
            CommissionRule.effective_from <= seed_date,
            or_(
                CommissionRule.effective_to.is_(None),
                CommissionRule.effective_to >= seed_date,
            ),
        )
        .order_by(
            CommissionRule.effective_from.desc(),
            CommissionRule.created_at.desc(),
            CommissionRule.id.desc(),
        )
        .limit(1)
    )

    if existing is not None:
        return existing, False

    rule = CommissionRule(
        rate=normalized_rate,
        effective_from=seed_date,
        effective_to=None,
        is_active=True,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)

    return rule, True
