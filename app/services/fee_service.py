import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.biller import Biller, BillerCategory
from app.models.biller_service import BillerService
from app.models.fee_rule import FeeRule, FeeType
from app.models.fee_tier import FeeTier
from app.models.promotion import Promotion

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("9999999999.99")
EGYPT_TZ = ZoneInfo("Africa/Cairo")

DEFAULT_FIXED_FEE = Decimal("2.50")
DEFAULT_TELCO_RATE = Decimal("0.0150")
DEFAULT_TELCO_MIN_FEE = Decimal("1.00")
DEFAULT_INTERNET_LOW_FEE = Decimal("2.00")
DEFAULT_INTERNET_HIGH_FEE = Decimal("4.00")
DEFAULT_INTERNET_THRESHOLD = Decimal("200.00")


class FeeConfigurationError(Exception):
    """Raised when no applicable fee rule/promotion can price a bill."""


@dataclass(frozen=True)
class FeeCalculation:
    fee_amount: Decimal
    total_amount: Decimal
    promotion_id: uuid.UUID | None = None
    rule_id: uuid.UUID | None = None


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _as_decimal(value: Decimal | int | str | None) -> Decimal:
    if value is None:
        raise FeeConfigurationError("Fee configuration value cannot be missing.")

    if isinstance(value, float) or not isinstance(value, (Decimal, int, str)):
        raise FeeConfigurationError("Fee configuration values must be Decimals.")

    decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))

    if not decimal_value.is_finite():
        raise FeeConfigurationError("Fee configuration values must be finite.")

    return decimal_value


def _validate_amount(amount: Decimal) -> Decimal:
    if not isinstance(amount, Decimal):
        raise TypeError("Amount must be a Decimal.")

    if not amount.is_finite() or amount <= ZERO:
        raise ValueError("Amount must be finite and greater than zero.")

    if amount > MAX_AMOUNT or amount != amount.quantize(CENT):
        raise ValueError("Amount must fit the 2-decimal money precision.")

    return _money(amount)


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
    amount = _validate_amount(amount)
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
        .order_by(
            Promotion.start_date.desc(),
            Promotion.created_at.desc(),
            Promotion.id.desc(),
        )
        .limit(1)
    )

    if promotion is not None:
        fee = _money(_as_decimal(promotion.fee_override))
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
        .order_by(
            FeeRule.effective_from.desc(),
            FeeRule.created_at.desc(),
            FeeRule.id.desc(),
        )
        .limit(1)
    )

    if rule is None:
        raise FeeConfigurationError(
            "No active fee rule or promotion is configured for this service."
        )

    fee = ZERO

    if rule.fee_type == FeeType.FIXED:
        if rule.fixed_amount is None:
            raise FeeConfigurationError(
                "Fixed fee rule is missing fixed_amount."
            )
        fee = _as_decimal(rule.fixed_amount)
    elif rule.fee_type == FeeType.PERCENTAGE:
        if rule.percentage_rate is None:
            raise FeeConfigurationError(
                "Percentage fee rule is missing percentage_rate."
            )
        rate = _as_decimal(rule.percentage_rate)
        fee = _money(amount * rate)
    elif rule.fee_type == FeeType.TIERED:
        tier = db.scalar(
            select(FeeTier)
            .where(
                FeeTier.fee_rule_id == rule.id,
                FeeTier.from_amount <= amount,
                FeeTier.to_amount >= amount,
            )
            .order_by(FeeTier.from_amount.asc(), FeeTier.id.asc())
            .limit(1)
        )

        if tier is None:
            raise FeeConfigurationError(
                "No fee tier matches the bill amount for this service."
            )

        fee = _money(
            _as_decimal(tier.fee_amount)
            + amount * _as_decimal(tier.percentage_rate)
        )
    else:
        raise FeeConfigurationError("Unsupported fee rule type.")

    if rule.min_fee is not None:
        fee = max(fee, _as_decimal(rule.min_fee))

    if fee < ZERO:
        fee = ZERO

    fee = _money(fee)

    return FeeCalculation(
        fee_amount=fee,
        total_amount=_money(amount + fee),
        rule_id=rule.id,
    )


def _default_rule_values(
    category: BillerCategory,
) -> tuple[FeeType, Decimal | None, Decimal | None, Decimal | None]:
    if category in {BillerCategory.ELECTRICITY, BillerCategory.WATER}:
        return FeeType.FIXED, DEFAULT_FIXED_FEE, None, None

    if category == BillerCategory.TELCO:
        return (
            FeeType.PERCENTAGE,
            None,
            DEFAULT_TELCO_RATE,
            DEFAULT_TELCO_MIN_FEE,
        )

    if category == BillerCategory.INTERNET:
        return FeeType.TIERED, None, None, None

    raise FeeConfigurationError(
        f"No default fee configuration for biller category {category.value}."
    )


def seed_default_fee_rules(
    db: Session,
    *,
    effective_from: date | None = None,
) -> dict[str, int]:
    """Create default active fee rules for services lacking one.

    Safe to call repeatedly across dates: a service with any active open-ended
    rule covering the seed date (``effective_from <= seed_date`` and
    ``effective_to is None``) is skipped.
    """
    seed_date = effective_from or _today_in_egypt()
    services = db.scalars(
        select(BillerService).order_by(
            BillerService.created_at.asc(),
            BillerService.id.asc(),
        )
    ).all()

    created_rules = 0
    created_tiers = 0
    skipped = 0

    for service in services:
        biller = db.get(Biller, service.biller_id)

        if biller is None:
            skipped += 1
            continue

        existing = db.scalar(
            select(FeeRule.id)
            .where(
                FeeRule.service_id == service.id,
                FeeRule.is_active.is_(True),
                FeeRule.effective_from <= seed_date,
                FeeRule.effective_to.is_(None),
            )
            .limit(1)
        )

        if existing is not None:
            skipped += 1
            continue

        fee_type, fixed_amount, percentage_rate, min_fee = (
            _default_rule_values(biller.category)
        )

        rule = FeeRule(
            service_id=service.id,
            fee_type=fee_type,
            fixed_amount=fixed_amount,
            percentage_rate=percentage_rate,
            min_fee=min_fee,
            effective_from=seed_date,
            effective_to=None,
            is_active=True,
        )
        db.add(rule)
        db.flush()
        created_rules += 1

        if fee_type == FeeType.TIERED:
            tiers = [
                FeeTier(
                    fee_rule_id=rule.id,
                    from_amount=ZERO,
                    to_amount=DEFAULT_INTERNET_THRESHOLD,
                    fee_amount=DEFAULT_INTERNET_LOW_FEE,
                    percentage_rate=ZERO,
                ),
                FeeTier(
                    fee_rule_id=rule.id,
                    from_amount=DEFAULT_INTERNET_THRESHOLD + CENT,
                    to_amount=MAX_AMOUNT,
                    fee_amount=DEFAULT_INTERNET_HIGH_FEE,
                    percentage_rate=ZERO,
                ),
            ]
            db.add_all(tiers)
            created_tiers += len(tiers)

    db.commit()

    return {
        "rules_created": created_rules,
        "tiers_created": created_tiers,
        "services_skipped": skipped,
    }


def seed_zero_fee_promotion(
    db: Session,
    *,
    start_date: date,
    end_date: date,
    biller_id: uuid.UUID | None = None,
    service_id: uuid.UUID | None = None,
    biller_code: str | None = None,
    service_code: str | None = None,
    name: str | None = None,
) -> tuple[Promotion, bool]:
    """Create (idempotently) a zero-fee promotion for an explicit target."""
    if start_date > end_date:
        raise ValueError("Promotion start_date must be on or before end_date.")

    biller: Biller | None = None

    if biller_id is not None:
        biller = db.get(Biller, biller_id)
    elif biller_code is not None:
        biller = db.scalar(
            select(Biller).where(Biller.code == biller_code)
        )

    if biller_id is not None or biller_code is not None:
        if biller is None:
            raise ValueError("Biller not found.")

    service: BillerService | None = None

    if service_id is not None:
        service = db.get(BillerService, service_id)

        if service is None:
            raise ValueError("Service not found.")

        if biller is not None and service.biller_id != biller.id:
            raise ValueError("Service does not belong to the selected biller.")

        if biller is None:
            biller = db.get(Biller, service.biller_id)

            if biller is None:
                raise ValueError("Biller not found.")
    elif service_code is not None:
        query = select(BillerService).where(
            BillerService.code == service_code
        )

        if biller is not None:
            query = query.where(BillerService.biller_id == biller.id)

        matches = db.scalars(query).all()

        if len(matches) == 0:
            raise ValueError("Service not found.")

        if len(matches) > 1:
            raise ValueError(
                "Service code is ambiguous; provide a biller or service id."
            )

        service = matches[0]

        if biller is None:
            biller = db.get(Biller, service.biller_id)

            if biller is None:
                raise ValueError("Biller not found.")
    elif biller is not None:
        services = db.scalars(
            select(BillerService).where(
                BillerService.biller_id == biller.id
            )
        ).all()

        if len(services) != 1:
            raise ValueError(
                "Provide a service id or service code for this biller."
            )

        service = services[0]
    else:
        raise ValueError(
            "A biller and/or service must be explicitly configured "
            "for a promotion."
        )

    promotion_name = name or (
        f"Zero-fee promotion: {biller.code}/{service.code}"
    )

    existing = db.scalar(
        select(Promotion)
        .where(
            Promotion.biller_id == biller.id,
            Promotion.service_id == service.id,
            Promotion.name == promotion_name,
            Promotion.start_date == start_date,
            Promotion.end_date == end_date,
        )
        .order_by(
            Promotion.created_at.desc(),
            Promotion.id.desc(),
        )
        .limit(1)
    )

    if existing is not None:
        return existing, False

    promotion = Promotion(
        biller_id=biller.id,
        service_id=service.id,
        name=promotion_name,
        start_date=start_date,
        end_date=end_date,
        fee_override=ZERO,
        is_active=True,
    )
    db.add(promotion)
    db.commit()
    db.refresh(promotion)

    return promotion, True
