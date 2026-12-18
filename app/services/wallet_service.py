
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.ledger import (
    AccountType,
    LedgerDirection,
    LedgerEntry,
    LedgerEntryType,
    ReferenceType,
)
from app.models.payment import Payment, PaymentStatus
from app.models.user import UserAccount, UserRole
from app.models.wallet import Wallet, WalletStatus
from app.models.wallet_hold import HoldStatus, WalletHold
from app.services import commission_service
from app.services.ledger_utils import add_financial_audit, get_ledger_balance
from app.services.payment_state import transition_payment

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("9999999999.99")


class IdempotencyConflictError(Exception):
    pass


class WalletUnavailableError(Exception):
    pass


class PaymentFailedError(Exception):
    pass


class HoldConflictError(Exception):
    pass


def _validate_amount(amount: Decimal) -> None:
    if not amount.is_finite() or amount <= ZERO:
        raise ValueError("Amount must be greater than zero.")

    if amount > MAX_AMOUNT or amount != amount.quantize(CENT):
        raise ValueError("Amount must fit the ledger's 12,2 precision.")


def _ensure_user_not_blocked(db: Session, user_id: uuid.UUID) -> None:
    user = db.scalar(
        select(UserAccount)
        .where(UserAccount.id == user_id)
        .with_for_update()
    )

    if user is None:
        raise LookupError("User not found.")

    if user.is_blocked:
        raise WalletUnavailableError(
            "Blocked customers cannot perform this wallet operation."
        )


_add_financial_audit = add_financial_audit
_get_ledger_balance = get_ledger_balance


def simulate_card_payment(amount: Decimal) -> bool:
    """Temporary simulated card payment provider."""
    return True


def create_wallet_for_user(db: Session, user_id: uuid.UUID) -> Wallet:
    user = db.scalar(
        select(UserAccount)
        .where(UserAccount.id == user_id)
        .with_for_update()
    )

    if user is None:
        raise LookupError("User not found.")

    if user.is_blocked:
        raise WalletUnavailableError(
            "Blocked customers cannot create wallets."
        )

    existing_wallet = db.scalar(
        select(Wallet).where(Wallet.user_id == user_id)
    )

    if existing_wallet is not None:
        return existing_wallet

    wallet = Wallet(user_id=user_id, currency="EGP")
    db.add(wallet)

    try:
        db.commit()
        db.refresh(wallet)
        return wallet
    except IntegrityError:
        db.rollback()

        existing_wallet = db.scalar(
            select(Wallet).where(Wallet.user_id == user_id)
        )

        if existing_wallet is not None:
            return existing_wallet

        raise


def get_wallet_balance(db: Session, wallet_id: uuid.UUID) -> dict:
    wallet = db.scalar(
        select(Wallet).where(Wallet.id == wallet_id)
    )

    if wallet is None:
        raise LookupError("Wallet not found.")

    total_balance = _get_ledger_balance(db, wallet_id)

    active_holds_query = (
        select(func.coalesce(func.sum(WalletHold.amount), ZERO))
        .where(
            WalletHold.wallet_id == wallet_id,
            WalletHold.status == HoldStatus.ACTIVE,
        )
    )

    held_balance = Decimal(db.scalar(active_holds_query))

    return {
        "wallet_id": wallet.id,
        "user_id": wallet.user_id,
        "currency": wallet.currency,
        "ledger_balance": total_balance,
        "available_balance": total_balance - held_balance,
        "held_balance": held_balance,
        "status": wallet.status,
    }


def get_wallet_transactions(
    db: Session,
    wallet_id: uuid.UUID,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    wallet = db.scalar(
        select(Wallet).where(Wallet.id == wallet_id)
    )

    if wallet is None:
        raise LookupError("Wallet not found.")

    if page < 1:
        raise ValueError("Page must be at least 1.")

    if page_size < 1 or page_size > 100:
        raise ValueError("Page size must be between 1 and 100.")

    total = db.scalar(
        select(func.count())
        .select_from(LedgerEntry)
        .where(LedgerEntry.wallet_id == wallet_id)
    )

    transactions = db.scalars(
        select(LedgerEntry)
        .where(LedgerEntry.wallet_id == wallet_id)
        .order_by(
            LedgerEntry.created_at.desc(),
            LedgerEntry.id.desc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    return {
        "wallet_id": wallet_id,
        "total": total,
        "page": page,
        "page_size": page_size,
        "transactions": transactions,
    }


def _existing_top_up(
    db: Session,
    idempotency_key: str,
    wallet_id: uuid.UUID,
    amount: Decimal,
) -> LedgerEntry | None:
    existing = db.scalar(
        select(LedgerEntry).where(
            LedgerEntry.idempotency_key == idempotency_key
        )
    )

    if existing is None:
        return None

    same_request = (
        existing.wallet_id == wallet_id
        and existing.amount == amount
        and existing.account_type == AccountType.USER_WALLET
        and existing.entry_type == LedgerEntryType.TOPUP
        and existing.direction == LedgerDirection.CREDIT
        and existing.reference_type == ReferenceType.TOPUP
    )

    if not same_request:
        raise IdempotencyConflictError(
            "This idempotency key has already been used for a different request."
        )

    return existing


def create_card_top_up(
    db: Session,
    wallet_id: uuid.UUID,
    amount: Decimal,
    idempotency_key: str,
    actor_user_id: uuid.UUID,
    actor_role: str,
) -> dict:
    _validate_amount(amount)

    idempotency_key = idempotency_key.strip()

    if not idempotency_key:
        raise ValueError("Idempotency key cannot be empty.")

    wallet = db.scalar(
        select(Wallet)
        .where(Wallet.id == wallet_id)
        .with_for_update()
    )

    if wallet is None:
        raise LookupError("Wallet not found.")

    _ensure_user_not_blocked(db, wallet.user_id)

    existing = _existing_top_up(
        db,
        idempotency_key,
        wallet_id,
        amount,
    )

    if existing is not None:
        balance = get_wallet_balance(db, wallet_id)

        return {
            "wallet_id": wallet_id,
            "ledger_entry_id": existing.id,
            "reference_id": existing.reference_id,
            "amount": existing.amount,
            "duplicate": True,
            "idempotency_key": idempotency_key,
            **balance,
            "status": "SUCCEEDED",
        }

    if wallet.status != WalletStatus.ACTIVE:
        raise WalletUnavailableError("This wallet is not active.")

    if not simulate_card_payment(amount):
        db.rollback()
        raise PaymentFailedError(
            "The simulated card payment was unsuccessful."
        )

    current_balance = _get_ledger_balance(db, wallet_id)
    reference_id = uuid.uuid4()

    entry = LedgerEntry(
        entry_group_id=reference_id,
        wallet_id=wallet_id,
        hold_id=None,
        account_type=AccountType.USER_WALLET,
        entry_type=LedgerEntryType.TOPUP,
        direction=LedgerDirection.CREDIT,
        amount=amount,
        running_balance=current_balance + amount,
        reference_type=ReferenceType.TOPUP,
        reference_id=reference_id,
        idempotency_key=idempotency_key,
    )

    db.add(entry)

    try:
        db.flush()

        _add_financial_audit(
            db,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="WALLET_TOPUP",
            entry=entry,
            reason="Customer requested a card top-up.",
            before_state={
                "wallet_id": str(wallet_id),
                "ledger_balance": str(current_balance),
            },
            after_state={
                "wallet_id": str(wallet_id),
                "ledger_balance": str(current_balance + amount),
                "amount": str(amount),
            },
        )

        db.commit()
        db.refresh(entry)

    except IntegrityError:
        db.rollback()

        existing = _existing_top_up(
            db,
            idempotency_key,
            wallet_id,
            amount,
        )

        if existing is None:
            raise

        entry = existing
        duplicate = True
    else:
        duplicate = False

    balance = get_wallet_balance(db, wallet_id)

    return {
        "wallet_id": wallet_id,
        "ledger_entry_id": entry.id,
        "reference_id": entry.reference_id,
        "amount": entry.amount,
        "duplicate": duplicate,
        "idempotency_key": idempotency_key,
        **balance,
        "status": "SUCCEEDED",
    }


def _hold_operation_response(
    db: Session,
    hold: WalletHold,
    ledger_entry: LedgerEntry,
    duplicate: bool,
    payment: Payment,
) -> dict:
    balance = get_wallet_balance(db, hold.wallet_id)

    return {
        "hold_id": hold.id,
        "wallet_id": hold.wallet_id,
        "payment_id": hold.payment_id,
        "ledger_entry_id": ledger_entry.id,
        "amount": hold.amount,
        "status": hold.status.value,
        "payment_status": payment.status.value,
        "duplicate": duplicate,
        "currency": balance["currency"],
        "ledger_balance": balance["ledger_balance"],
        "available_balance": balance["available_balance"],
        "held_balance": balance["held_balance"],
    }


def _get_hold_ledger_entry(
    db: Session,
    idempotency_key: str,
) -> LedgerEntry:
    entry = db.scalar(
        select(LedgerEntry).where(
            LedgerEntry.idempotency_key == idempotency_key
        )
    )

    if entry is None:
        raise HoldConflictError(
            "The hold operation is missing its ledger entry."
        )

    return entry


def create_wallet_hold(
    db: Session,
    wallet_id: uuid.UUID,
    payment_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_role: str,
) -> dict:
    wallet = db.scalar(
        select(Wallet)
        .where(Wallet.id == wallet_id)
        .with_for_update()
    )

    if wallet is None:
        raise LookupError("Wallet not found.")

    _ensure_user_not_blocked(db, wallet.user_id)

    payment = db.scalar(
        select(Payment)
        .where(Payment.id == payment_id)
        .with_for_update()
    )

    if payment is None:
        raise LookupError("Payment not found.")

    if payment.wallet_id != wallet_id:
        raise HoldConflictError(
            "This payment does not belong to the specified wallet."
        )

    existing_hold = db.scalar(
        select(WalletHold)
        .where(WalletHold.payment_id == payment_id)
        .with_for_update()
    )

    if existing_hold is not None:
        if existing_hold.wallet_id != wallet_id:
            raise HoldConflictError(
                "This payment already has a hold for another wallet."
            )

        entry = _get_hold_ledger_entry(
            db,
            f"wallet-hold:{payment_id}:create",
        )

        return _hold_operation_response(
            db,
            existing_hold,
            entry,
            True,
            payment,
        )

    if payment.status != PaymentStatus.INITIATED:
        raise HoldConflictError(
            "A hold can only be created for an initiated payment."
        )

    if wallet.status != WalletStatus.ACTIVE:
        raise WalletUnavailableError("This wallet is not active.")

    amount = Decimal(payment.total_amount)
    _validate_amount(amount)

    balance = get_wallet_balance(db, wallet_id)

    if balance["available_balance"] < amount:
        raise WalletUnavailableError(
            "The wallet does not have enough available funds."
        )

    previous_payment_status = payment.status.value

    hold = WalletHold(
        wallet_id=wallet_id,
        payment_id=payment_id,
        amount=amount,
        status=HoldStatus.ACTIVE,
        expires_at=None,
    )

    db.add(hold)
    db.flush()

    entry = LedgerEntry(
        entry_group_id=hold.id,
        wallet_id=wallet_id,
        hold_id=hold.id,
        account_type=AccountType.USER_WALLET,
        entry_type=LedgerEntryType.HOLD,
        direction=LedgerDirection.DEBIT,
        amount=amount,
        running_balance=balance["ledger_balance"],
        reference_type=ReferenceType.PAYMENT,
        reference_id=payment_id,
        idempotency_key=f"wallet-hold:{payment_id}:create",
    )

    db.add(entry)
    transition_payment(
        db,
        payment,
        PaymentStatus.FUNDS_HELD,
        reason="Funds reserved for the referenced payment.",
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        details={
            "hold_id": str(hold.id),
            "amount": str(amount),
        },
    )

    try:
        db.flush()

        _add_financial_audit(
            db,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="WALLET_HOLD",
            entry=entry,
            reason="Funds reserved for the referenced payment.",
            before_state={
                "payment_status": previous_payment_status,
                "hold_status": None,
                "available_balance": str(balance["available_balance"]),
            },
            after_state={
                "payment_status": payment.status.value,
                "hold_status": hold.status.value,
                "hold_id": str(hold.id),
                "payment_id": str(payment_id),
                "amount": str(amount),
                "available_balance": str(
                    balance["available_balance"] - amount
                ),
            },
        )

        db.commit()

    except IntegrityError:
        db.rollback()

        existing_hold = db.scalar(
            select(WalletHold).where(
                WalletHold.payment_id == payment_id
            )
        )

        if existing_hold is None or existing_hold.wallet_id != wallet_id:
            raise

        payment = db.get(Payment, payment_id)
        entry = _get_hold_ledger_entry(
            db,
            f"wallet-hold:{payment_id}:create",
        )

        return _hold_operation_response(
            db,
            existing_hold,
            entry,
            True,
            payment,
        )

    db.refresh(hold)
    db.refresh(entry)
    db.refresh(payment)

    return _hold_operation_response(
        db,
        hold,
        entry,
        False,
        payment,
    )


def capture_wallet_hold(
    db: Session,
    wallet_id: uuid.UUID,
    hold_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_role: str,
    biller_reference: str | None = None,
) -> dict:
    wallet = db.scalar(
        select(Wallet)
        .where(Wallet.id == wallet_id)
        .with_for_update()
    )

    if wallet is None:
        raise LookupError("Wallet not found.")

    hold = db.scalar(
        select(WalletHold)
        .where(
            WalletHold.id == hold_id,
            WalletHold.wallet_id == wallet_id,
        )
        .with_for_update()
    )

    if hold is None:
        raise LookupError("Hold not found for this wallet.")

    payment = db.scalar(
        select(Payment)
        .where(Payment.id == hold.payment_id)
        .with_for_update()
    )

    if payment is None:
        raise LookupError("Payment not found.")

    capture_key = f"wallet-hold:{hold.id}:capture"

    if hold.status == HoldStatus.CAPTURED:
        if payment.status != PaymentStatus.COMPLETED:
            raise HoldConflictError(
                "The captured hold has an inconsistent payment status."
            )

        entry = _get_hold_ledger_entry(db, capture_key)

        return _hold_operation_response(
            db, hold, entry, True, payment
        )

    if hold.status != HoldStatus.ACTIVE:
        raise HoldConflictError(
            "Only an active hold can be captured."
        )

    if payment.status not in {
        PaymentStatus.FUNDS_HELD,
        PaymentStatus.SENT_TO_BILLER,
        PaymentStatus.UNKNOWN,
    }:
        raise HoldConflictError(
            "The payment is not in a capturable state."
        )

    previous_hold_status = hold.status.value
    previous_payment_status = payment.status.value
    current_balance = _get_ledger_balance(db, wallet_id)

    entry = LedgerEntry(
        entry_group_id=hold.id,
        wallet_id=wallet_id,
        hold_id=hold.id,
        account_type=AccountType.USER_WALLET,
        entry_type=LedgerEntryType.CHARGE,
        direction=LedgerDirection.DEBIT,
        amount=hold.amount,
        running_balance=current_balance - hold.amount,
        reference_type=ReferenceType.PAYMENT,
        reference_id=hold.payment_id,
        idempotency_key=capture_key,
    )

    hold.status = HoldStatus.CAPTURED

    if biller_reference is not None:
        payment.biller_reference = biller_reference

    db.add(entry)
    transition_payment(
        db,
        payment,
        PaymentStatus.COMPLETED,
        reason="Reserved funds captured for the payment.",
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        details={
            "hold_id": str(hold.id),
            "amount": str(hold.amount),
            "biller_reference": biller_reference,
        },
    )

    commission_service.credit_agent_commission(db, payment)

    _add_financial_audit(
        db,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="WALLET_HOLD_CAPTURE",
        entry=entry,
        reason="Reserved funds captured for the payment.",
        before_state={
            "hold_status": previous_hold_status,
            "payment_status": previous_payment_status,
            "ledger_balance": str(current_balance),
        },
        after_state={
            "hold_status": hold.status.value,
            "payment_status": payment.status.value,
            "hold_id": str(hold.id),
            "payment_id": str(hold.payment_id),
            "amount": str(hold.amount),
            "ledger_balance": str(current_balance - hold.amount),
        },
    )

    db.commit()
    db.refresh(hold)
    db.refresh(payment)
    db.refresh(entry)

    return _hold_operation_response(
        db, hold, entry, False, payment
    )


def release_wallet_hold(
    db: Session,
    wallet_id: uuid.UUID,
    hold_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_role: str,
    failure_code: str | None = None,
    failure_reason: str | None = None,
) -> dict:
    wallet = db.scalar(
        select(Wallet)
        .where(Wallet.id == wallet_id)
        .with_for_update()
    )

    if wallet is None:
        raise LookupError("Wallet not found.")

    hold = db.scalar(
        select(WalletHold)
        .where(
            WalletHold.id == hold_id,
            WalletHold.wallet_id == wallet_id,
        )
        .with_for_update()
    )

    if hold is None:
        raise LookupError("Hold not found for this wallet.")

    payment = db.scalar(
        select(Payment)
        .where(Payment.id == hold.payment_id)
        .with_for_update()
    )

    if payment is None:
        raise LookupError("Payment not found.")

    release_key = f"wallet-hold:{hold.id}:release"

    if hold.status == HoldStatus.RELEASED:
        if payment.status != PaymentStatus.REFUNDED:
            raise HoldConflictError(
                "The released hold has an inconsistent payment status."
            )

        entry = _get_hold_ledger_entry(db, release_key)

        return _hold_operation_response(
            db, hold, entry, True, payment
        )

    if hold.status != HoldStatus.ACTIVE:
        raise HoldConflictError(
            "Only an active hold can be released."
        )

    if payment.status not in {
        PaymentStatus.FUNDS_HELD,
        PaymentStatus.SENT_TO_BILLER,
        PaymentStatus.UNKNOWN,
        PaymentStatus.FAILED,
    }:
        raise HoldConflictError(
            "The payment is not in a releasable state."
        )

    previous_hold_status = hold.status.value
    previous_payment_status = payment.status.value
    current_balance = _get_ledger_balance(db, wallet_id)

    entry = LedgerEntry(
        entry_group_id=hold.id,
        wallet_id=wallet_id,
        hold_id=hold.id,
        account_type=AccountType.USER_WALLET,
        entry_type=LedgerEntryType.HOLD_RELEASE,
        direction=LedgerDirection.CREDIT,
        amount=hold.amount,
        running_balance=current_balance,
        reference_type=ReferenceType.PAYMENT,
        reference_id=hold.payment_id,
        idempotency_key=release_key,
    )

    hold.status = HoldStatus.RELEASED
    hold.released_at = datetime.now(timezone.utc)

    if failure_code is not None:
        payment.failure_code = failure_code

    if failure_reason is not None:
        payment.failure_reason = failure_reason

    db.add(entry)

    if payment.status != PaymentStatus.FAILED:
        transition_payment(
            db,
            payment,
            PaymentStatus.FAILED,
            reason=failure_reason or "The biller refused the payment.",
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            details={
                "hold_id": str(hold.id),
                "failure_code": failure_code,
            },
        )

    transition_payment(
        db,
        payment,
        PaymentStatus.REFUNDED,
        reason="Reserved funds released after payment failure.",
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        details={
            "hold_id": str(hold.id),
            "amount": str(hold.amount),
        },
    )

    _add_financial_audit(
        db,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="WALLET_HOLD_RELEASE",
        entry=entry,
        reason="Reserved funds released after payment failure.",
        before_state={
            "hold_status": previous_hold_status,
            "payment_status": previous_payment_status,
            "available_balance": str(
                current_balance - hold.amount
            ),
        },
        after_state={
            "hold_status": hold.status.value,
            "payment_status": payment.status.value,
            "hold_id": str(hold.id),
            "payment_id": str(hold.payment_id),
            "amount": str(hold.amount),
            "available_balance": str(current_balance),
        },
    )

    db.commit()
    db.refresh(hold)
    db.refresh(payment)
    db.refresh(entry)

    return _hold_operation_response(
        db, hold, entry, False, payment
    )


def create_agent_cash_top_up(
    db: Session,
    wallet_id: uuid.UUID,
    amount: Decimal,
    idempotency_key: str,
    actor_user_id: uuid.UUID,
    actor_role: str,
) -> dict:
    """Credit a customer's wallet after an agent collects cash."""
    if actor_role != UserRole.AGENT.value:
        raise PermissionError(
            "Only agents can perform cash top-ups."
        )

    _validate_amount(amount)

    idempotency_key = idempotency_key.strip()

    if not idempotency_key:
        raise ValueError("Idempotency key cannot be empty.")

    if len(idempotency_key) > 244:
        raise ValueError(
            "Idempotency key must not exceed 244 characters."
        )

    namespaced_key = f"agent-cash:{idempotency_key}"

    wallet = db.scalar(
        select(Wallet)
        .where(Wallet.id == wallet_id)
        .with_for_update()
    )

    if wallet is None:
        raise LookupError("Wallet not found.")

    customer = db.scalar(
        select(UserAccount)
        .where(UserAccount.id == wallet.user_id)
        .with_for_update()
    )

    if customer is None:
        raise LookupError("Customer not found.")

    if customer.role != UserRole.CUSTOMER:
        raise WalletUnavailableError(
            "Agent cash top-ups are only allowed for customer wallets."
        )

    if customer.is_blocked:
        raise WalletUnavailableError(
            "Blocked customers cannot perform this wallet operation."
        )

    existing = _existing_top_up(
        db,
        namespaced_key,
        wallet_id,
        amount,
    )

    if existing is not None:
        balance = get_wallet_balance(db, wallet_id)

        return {
            "wallet_id": wallet_id,
            "ledger_entry_id": existing.id,
            "reference_id": existing.reference_id,
            "amount": existing.amount,
            "duplicate": True,
            "idempotency_key": idempotency_key,
            **balance,
            "status": "SUCCEEDED",
        }

    if wallet.status != WalletStatus.ACTIVE:
        raise WalletUnavailableError("This wallet is not active.")

    current_balance = _get_ledger_balance(db, wallet_id)
    reference_id = uuid.uuid4()

    entry = LedgerEntry(
        entry_group_id=reference_id,
        wallet_id=wallet_id,
        hold_id=None,
        account_type=AccountType.USER_WALLET,
        entry_type=LedgerEntryType.TOPUP,
        direction=LedgerDirection.CREDIT,
        amount=amount,
        running_balance=current_balance + amount,
        reference_type=ReferenceType.TOPUP,
        reference_id=reference_id,
        idempotency_key=namespaced_key,
    )

    db.add(entry)

    try:
        db.flush()

        _add_financial_audit(
            db,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="WALLET_TOPUP",
            entry=entry,
            reason="Agent collected cash for a customer wallet top-up.",
            before_state={
                "wallet_id": str(wallet_id),
                "ledger_balance": str(current_balance),
                "top_up_method": "AGENT_CASH",
            },
            after_state={
                "wallet_id": str(wallet_id),
                "ledger_balance": str(current_balance + amount),
                "amount": str(amount),
                "top_up_method": "AGENT_CASH",
                "agent_user_id": str(actor_user_id),
            },
        )

        db.commit()
        db.refresh(entry)

    except IntegrityError:
        db.rollback()

        existing = _existing_top_up(
            db,
            namespaced_key,
            wallet_id,
            amount,
        )

        if existing is None:
            raise

        entry = existing
        duplicate = True
    else:
        duplicate = False

    balance = get_wallet_balance(db, wallet_id)

    return {
        "wallet_id": wallet_id,
        "ledger_entry_id": entry.id,
        "reference_id": entry.reference_id,
        "amount": entry.amount,
        "duplicate": duplicate,
        "idempotency_key": idempotency_key,
        **balance,
        "status": "SUCCEEDED",
    }
