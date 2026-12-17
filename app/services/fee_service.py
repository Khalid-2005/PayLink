
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.fee_rule import FeeRule, FeeType
from app.models.fee_tier import FeeTier
from app.models.promotion import Promotion

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
EGYPT_TZ = ZoneInfo("Africa/Cairo")


@dataclass(frozen=True)
class FeeCalculation:
    fee_amount: Decimal
    total_amount: Decimal
    promotion_id: uuid.UUID | None = None
    rule_id: uuid.UUID | None = None


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _today_in_egypt() -> date:
    return datetime.now(timezone.utc).astimezone(EGYPT_TZ).date()


def calculate_fee(
    db: Session,
    *,
    service_id: uuid.UUID,
    biller_id: uuid.UUID,
    amount: Decimal,
    at_date: date | None = None,
) -> FeeCalculation:
    effective_date = at_date or _today_in_egypt()

    promotion = db.scalar(
        select(Promotion)
        .where(
            Promotion.biller_id == biller_id,
            Promotion.service_id == service_id,
            Promotion.is_active.is_(True),
            Promotion.start_date <= effective_date,
            Promotion.end_date >= effective_date,
        )
        .order_by(Promotion.start_date.desc())
        .limit(1)
    )

    if promotion is not None:
        fee = _money(Decimal(promotion.fee_override))
        if fee < ZERO:
            fee = ZERO

        return FeeCalculation(
            fee_amount=fee,
            total_amount=_money(amount + fee),
            promotion_id=promotion.id,
            rule_id=None,
        )

    rule = db.scalar(
        select(FeeRule)
        .where(
            FeeRule.service_id == service_id,
            FeeRule.is_active.is_(True),
            FeeRule.effective_from <= effective_date,
            or_(
                FeeRule.effective_to.is_(None),
                FeeRule.effective_to >= effective_date,
            ),
        )
        .order_by(FeeRule.effective_from.desc())
        .limit(1)
    )

    if rule is None:
        return FeeCalculation(
            fee_amount=ZERO,
            total_amount=_money(amount),
        )

    fee = ZERO

    if rule.fee_type == FeeType.FIXED:
        fee = Decimal(rule.fixed_amount or ZERO)
    elif rule.fee_type == FeeType.PERCENTAGE:
        rate = Decimal(rule.percentage_rate or ZERO)
        fee = _money(amount * rate)
    elif rule.fee_type == FeeType.TIERED:
        tier = db.scalar(
            select(FeeTier)
            .where(
                FeeTier.fee_rule_id == rule.id,
                FeeTier.from_amount <= amount,
                FeeTier.to_amount >= amount,
            )
            .order_by(FeeTier.from_amount)
            .limit(1)
        )

        if tier is not None:
            fee = _money(
                Decimal(tier.fee_amount)
                + amount * Decimal(tier.percentage_rate)
            )

    if rule.min_fee is not None:
        fee = max(fee, Decimal(rule.min_fee))

    if fee < ZERO:
        fee = ZERO

    fee = _money(fee)

    return FeeCalculation(
        fee_amount=fee,
        total_amount=_money(amount + fee),
        rule_id=rule.id,
    )
