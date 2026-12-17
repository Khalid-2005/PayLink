import uuid
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.ledger import (
    AccountType,
    LedgerDirection,
    LedgerEntry,
    LedgerEntryType,
)

ZERO = Decimal("0.00")


def get_ledger_balance(db: Session, wallet_id: uuid.UUID) -> Decimal:
    balance_query = (
        select(
            func.coalesce(
                func.sum(
                    case(
                        (
                            LedgerEntry.direction == LedgerDirection.CREDIT,
                            LedgerEntry.amount,
                        ),
                        else_=-LedgerEntry.amount,
                    )
                ),
                ZERO,
            )
        )
        .where(
            LedgerEntry.wallet_id == wallet_id,
            LedgerEntry.account_type == AccountType.USER_WALLET,
            LedgerEntry.entry_type.notin_(
                [LedgerEntryType.HOLD, LedgerEntryType.HOLD_RELEASE]
            ),
        )
    )

    return Decimal(db.scalar(balance_query))


def add_financial_audit(
    db: Session,
    *,
    actor_user_id: uuid.UUID,
    actor_role: str,
    action: str,
    entry: LedgerEntry,
    reason: str,
    before_state: dict,
    after_state: dict,
) -> None:
    """Add an audit record for a financial ledger entry.

    The caller must commit the audit record and ledger entry
    in the same database transaction.
    """
    db.add(
        AuditLog(
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action=action,
            entity_type="LedgerEntry",
            entity_id=entry.id,
            amount=entry.amount,
            reason=reason,
            ip_address=None,
            before_state=before_state,
            after_state=after_state,
        )
    )
