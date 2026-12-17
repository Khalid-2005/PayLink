
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.biller_service import BillerService
from app.models.payment import Payment, PaymentStatus
from app.models.user import UserAccount, VerificationLevel

ZERO = Decimal("0.00")
MIN_PAYMENT = Decimal("5.00")
MAX_PAYMENT = Decimal("10000.00")
BASIC_DAILY_LIMIT = Decimal("5000.00")
VERIFIED_DAILY_LIMIT = Decimal("30000.00")
EGYPT_TZ = ZoneInfo("Africa/Cairo")


class PaymentRejectedError(Exception):
    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


def _egypt_day_bounds_utc(now: datetime | None = None) -> tuple[datetime, datetime]:
    current = (now or datetime.now(timezone.utc)).astimezone(EGYPT_TZ)
    start_egypt = current.replace(hour=0, minute=0, second=0, microsecond=0)
    end_egypt = start_egypt + timedelta(days=1)

    return (
        start_egypt.astimezone(timezone.utc),
        end_egypt.astimezone(timezone.utc),
    )


def check_payment(
    db: Session,
    *,
    customer: UserAccount,
    service: BillerService,
    amount: Decimal,
) -> None:
    if amount < MIN_PAYMENT:
        raise PaymentRejectedError(
            "AMOUNT_BELOW_MINIMUM",
            f"The minimum payment amount is {MIN_PAYMENT} EGP.",
        )

    if amount > MAX_PAYMENT:
        raise PaymentRejectedError(
            "AMOUNT_ABOVE_MAXIMUM",
            f"The maximum payment amount is {MAX_PAYMENT} EGP.",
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

    start_utc, end_utc = _egypt_day_bounds_utc()

    daily_total = db.scalar(
        select(func.coalesce(func.sum(Payment.amount), ZERO)).where(
            Payment.customer_id == customer.id,
            Payment.status == PaymentStatus.COMPLETED,
            Payment.completed_at >= start_utc,
            Payment.completed_at < end_utc,
        )
    )

    daily_total = Decimal(daily_total or ZERO)

    if customer.verification_level == VerificationLevel.VERIFIED:
        daily_limit = VERIFIED_DAILY_LIMIT
    else:
        daily_limit = BASIC_DAILY_LIMIT

    if daily_total + amount > daily_limit:
        raise PaymentRejectedError(
            "DAILY_LIMIT_EXCEEDED",
            (
                "This payment would exceed the daily payment limit "
                f"of {daily_limit} EGP."
            ),
        )
