from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from app.models.fee_rule import FeeType
from app.models.limit_rule import LimitScope
from app.models.user import VerificationLevel

EGYPT_TZ = ZoneInfo("Africa/Cairo")
ZERO = Decimal("0.00")
CENT = Decimal("0.01")
RATE_QUANT = Decimal("0.0001")
RATE_ZERO = Decimal("0.0000")
RATE_ONE = Decimal("1.0000")
MAX_MONEY = Decimal("9999999999.99")


def _today_in_egypt() -> date:
    return datetime.now(timezone.utc).astimezone(EGYPT_TZ).date()


def validate_reason(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Reason must be a string.")
    stripped = value.strip()
    if not stripped:
        raise ValueError("Reason cannot be empty or whitespace-only.")
    if len(stripped) > 500:
        raise ValueError("Reason must be at most 500 characters.")
    return stripped


def _parse_finite_decimal(
    value: Any,
    *,
    quant: Decimal,
    precision_label: str,
) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("Boolean values are not valid numeric values.")

    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, str)):
        try:
            dec = Decimal(str(value).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("Value must be a valid decimal number.") from exc
    elif isinstance(value, float):
        try:
            dec = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("Value must be a valid decimal number.") from exc
    else:
        raise ValueError("Value must be a valid decimal number.")

    if not dec.is_finite():
        raise ValueError("Value must be finite.")

    quantized = dec.quantize(quant)
    if dec != quantized:
        raise ValueError(
            f"Value must have at most {precision_label} decimal precision."
        )
    return quantized


def _validate_money(value: Any) -> Decimal:
    quantized = _parse_finite_decimal(
        value,
        quant=CENT,
        precision_label="2-decimal",
    )
    if quantized.copy_abs() > MAX_MONEY:
        raise ValueError("Monetary value exceeds maximum supported precision.")
    return quantized


def _validate_non_negative_money(value: Decimal) -> Decimal:
    if value < ZERO:
        raise ValueError("Monetary value must be greater than or equal to 0.")
    return value


def _validate_positive_money(value: Decimal) -> Decimal:
    if value <= ZERO:
        raise ValueError("Monetary value must be greater than 0.")
    return value


def _validate_rate(value: Any) -> Decimal:
    quantized = _parse_finite_decimal(
        value,
        quant=RATE_QUANT,
        precision_label="4-decimal",
    )
    if quantized < RATE_ZERO or quantized > RATE_ONE:
        raise ValueError("Percentage rate must be between 0 and 1.")
    return quantized


def _validate_supported_scope(scope: LimitScope) -> LimitScope:
    if scope not in (LimitScope.GLOBAL, LimitScope.PER_SERVICE):
        raise ValueError(
            f"Limit scope '{scope.value}' is not supported; only GLOBAL and "
            "PER_SERVICE are allowed."
        )
    return scope


ReasonStr = Annotated[
    str,
    BeforeValidator(validate_reason),
    Field(min_length=1, max_length=500),
]
NonNegativeMoney = Annotated[
    Decimal,
    BeforeValidator(_validate_money),
    AfterValidator(_validate_non_negative_money),
]
PositiveMoney = Annotated[
    Decimal,
    BeforeValidator(_validate_money),
    AfterValidator(_validate_positive_money),
]
RateDecimal = Annotated[
    Decimal,
    BeforeValidator(_validate_rate),
]
SupportedLimitScope = Annotated[
    LimitScope,
    AfterValidator(_validate_supported_scope),
]


class TierLike(Protocol):
    from_amount: Decimal
    to_amount: Decimal
    fee_amount: Decimal
    percentage_rate: Decimal


def validate_date_window(
    effective_from: date,
    effective_to: date | None,
) -> None:
    if effective_to is not None and effective_to < effective_from:
        raise ValueError("effective_to must be on or after effective_from.")


def validate_fee_rule_invariants(
    *,
    fee_type: FeeType,
    fixed_amount: Decimal | None,
    percentage_rate: Decimal | None,
    min_fee: Decimal | None,
    effective_from: date,
    effective_to: date | None,
    tiers: list[TierLike] | None,
) -> None:
    validate_date_window(effective_from, effective_to)

    if min_fee is not None and min_fee < ZERO:
        raise ValueError("min_fee must be greater than or equal to 0.")

    tier_list = list(tiers or [])

    if fee_type == FeeType.FIXED:
        if fixed_amount is None:
            raise ValueError("fixed_amount is required for FIXED fee rules.")
        if fixed_amount < ZERO:
            raise ValueError("fixed_amount must be greater than or equal to 0.")
        if percentage_rate is not None:
            raise ValueError(
                "percentage_rate must be null for FIXED fee rules."
            )
        if tier_list:
            raise ValueError("tiers must be empty for FIXED fee rules.")

    elif fee_type == FeeType.PERCENTAGE:
        if percentage_rate is None:
            raise ValueError(
                "percentage_rate is required for PERCENTAGE fee rules."
            )
        if percentage_rate < RATE_ZERO or percentage_rate > RATE_ONE:
            raise ValueError("percentage_rate must be between 0 and 1.")
        if fixed_amount is not None:
            raise ValueError(
                "fixed_amount must be null for PERCENTAGE fee rules."
            )
        if tier_list:
            raise ValueError("tiers must be empty for PERCENTAGE fee rules.")

    elif fee_type == FeeType.TIERED:
        if not tier_list:
            raise ValueError("tiers must be non-empty for TIERED fee rules.")
        if fixed_amount is not None:
            raise ValueError("fixed_amount must be null for TIERED fee rules.")
        if percentage_rate is not None:
            raise ValueError(
                "percentage_rate must be null for TIERED fee rules."
            )

        sorted_tiers = sorted(
            tier_list,
            key=lambda tier: (tier.from_amount, tier.to_amount),
        )
        previous_to: Decimal | None = None
        for tier in sorted_tiers:
            if tier.from_amount < ZERO:
                raise ValueError(
                    "Tier from_amount must be greater than or equal to 0."
                )
            if tier.to_amount < tier.from_amount:
                raise ValueError(
                    "Tier to_amount must be greater than or equal to "
                    "from_amount."
                )
            if tier.fee_amount < ZERO:
                raise ValueError(
                    "Tier fee_amount must be greater than or equal to 0."
                )
            if (
                tier.percentage_rate < RATE_ZERO
                or tier.percentage_rate > RATE_ONE
            ):
                raise ValueError(
                    "Tier percentage_rate must be between 0 and 1."
                )
            if previous_to is not None and tier.from_amount <= previous_to:
                raise ValueError(
                    "Fee tiers must not have overlapping amount intervals."
                )
            previous_to = tier.to_amount


def validate_limit_rule_invariants(
    *,
    scope: LimitScope,
    service_id: UUID | None,
    min_single_payment: Decimal,
    single_payment_limit: Decimal,
    daily_amount_limit: Decimal,
    daily_txn_limit: int,
    effective_from: date,
    effective_to: date | None,
) -> None:
    _validate_supported_scope(scope)
    validate_date_window(effective_from, effective_to)

    if scope == LimitScope.GLOBAL and service_id is not None:
        raise ValueError("service_id must be null when scope is GLOBAL.")

    if scope == LimitScope.PER_SERVICE and service_id is None:
        raise ValueError("service_id is required when scope is PER_SERVICE.")

    if min_single_payment <= ZERO:
        raise ValueError("min_single_payment must be greater than 0.")

    if single_payment_limit < min_single_payment:
        raise ValueError(
            "single_payment_limit must be greater than or equal to "
            "min_single_payment."
        )

    if daily_amount_limit <= ZERO:
        raise ValueError("daily_amount_limit must be greater than 0.")

    if daily_txn_limit < 0:
        raise ValueError("daily_txn_limit must be greater than or equal to 0.")


class ConfigDeactivateRequest(BaseModel):
    reason: ReasonStr


class FeeTierPayload(BaseModel):
    from_amount: NonNegativeMoney
    to_amount: NonNegativeMoney
    fee_amount: NonNegativeMoney
    percentage_rate: RateDecimal = RATE_ZERO

    @model_validator(mode="after")
    def validate_bounds(self):
        if self.to_amount < self.from_amount:
            raise ValueError(
                "to_amount must be greater than or equal to from_amount."
            )
        return self


class FeeTierRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    fee_rule_id: UUID
    from_amount: Decimal
    to_amount: Decimal
    fee_amount: Decimal
    percentage_rate: Decimal


class FeeRuleCreate(BaseModel):
    service_id: UUID
    fee_type: FeeType
    fixed_amount: NonNegativeMoney | None = None
    percentage_rate: RateDecimal | None = None
    min_fee: NonNegativeMoney | None = None
    effective_from: date = Field(default_factory=_today_in_egypt)
    effective_to: date | None = None
    is_active: bool = True
    tiers: list[FeeTierPayload] | None = None
    reason: ReasonStr

    @model_validator(mode="after")
    def validate_rule(self):
        validate_fee_rule_invariants(
            fee_type=self.fee_type,
            fixed_amount=self.fixed_amount,
            percentage_rate=self.percentage_rate,
            min_fee=self.min_fee,
            effective_from=self.effective_from,
            effective_to=self.effective_to,
            tiers=self.tiers,
        )
        return self


class FeeRuleUpdate(BaseModel):
    service_id: UUID | None = None
    fee_type: FeeType | None = None
    fixed_amount: NonNegativeMoney | None = None
    percentage_rate: RateDecimal | None = None
    min_fee: NonNegativeMoney | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    is_active: bool | None = None
    tiers: list[FeeTierPayload] | None = None
    reason: ReasonStr

    @model_validator(mode="after")
    def validate_partial_fields(self):
        if "service_id" in self.model_fields_set and self.service_id is None:
            raise ValueError("service_id cannot be null.")
        if "fee_type" in self.model_fields_set and self.fee_type is None:
            raise ValueError("fee_type cannot be null.")
        if (
            "effective_from" in self.model_fields_set
            and self.effective_from is None
        ):
            raise ValueError("effective_from cannot be null.")
        if "is_active" in self.model_fields_set and self.is_active is None:
            raise ValueError("is_active cannot be null.")
        if self.effective_from is not None and self.effective_to is not None:
            validate_date_window(self.effective_from, self.effective_to)
        return self


class FeeRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    service_id: UUID
    fee_type: FeeType
    fixed_amount: Decimal | None
    percentage_rate: Decimal | None
    min_fee: Decimal | None
    effective_from: date
    effective_to: date | None
    is_active: bool
    created_by: UUID | None
    created_at: datetime
    tiers: list[FeeTierRead] = []


class LimitRuleCreate(BaseModel):
    scope: SupportedLimitScope
    service_id: UUID | None = None
    verification_level: VerificationLevel | None = None
    min_single_payment: PositiveMoney = Decimal("5.00")
    single_payment_limit: PositiveMoney
    daily_amount_limit: PositiveMoney
    daily_txn_limit: int = Field(default=0, ge=0)
    effective_from: date = Field(default_factory=_today_in_egypt)
    effective_to: date | None = None
    is_active: bool = True
    reason: ReasonStr

    @model_validator(mode="after")
    def validate_rule(self):
        validate_limit_rule_invariants(
            scope=self.scope,
            service_id=self.service_id,
            min_single_payment=self.min_single_payment,
            single_payment_limit=self.single_payment_limit,
            daily_amount_limit=self.daily_amount_limit,
            daily_txn_limit=self.daily_txn_limit,
            effective_from=self.effective_from,
            effective_to=self.effective_to,
        )
        return self


class LimitRuleUpdate(BaseModel):
    scope: SupportedLimitScope | None = None
    service_id: UUID | None = None
    verification_level: VerificationLevel | None = None
    min_single_payment: PositiveMoney | None = None
    single_payment_limit: PositiveMoney | None = None
    daily_amount_limit: PositiveMoney | None = None
    daily_txn_limit: int | None = Field(default=None, ge=0)
    effective_from: date | None = None
    effective_to: date | None = None
    is_active: bool | None = None
    reason: ReasonStr

    @model_validator(mode="after")
    def validate_partial_fields(self):
        non_nullable = (
            "scope",
            "min_single_payment",
            "single_payment_limit",
            "daily_amount_limit",
            "daily_txn_limit",
            "effective_from",
            "is_active",
        )
        for field_name in non_nullable:
            if (
                field_name in self.model_fields_set
                and getattr(self, field_name) is None
            ):
                raise ValueError(f"{field_name} cannot be null.")
        if (
            self.min_single_payment is not None
            and self.single_payment_limit is not None
            and self.single_payment_limit < self.min_single_payment
        ):
            raise ValueError(
                "single_payment_limit must be greater than or equal to "
                "min_single_payment."
            )
        if self.effective_from is not None and self.effective_to is not None:
            validate_date_window(self.effective_from, self.effective_to)
        return self


class LimitRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    service_id: UUID | None
    scope: LimitScope
    verification_level: VerificationLevel | None
    min_single_payment: Decimal
    single_payment_limit: Decimal
    daily_amount_limit: Decimal
    daily_txn_limit: int
    effective_from: date
    effective_to: date | None
    is_active: bool
    updated_by: UUID | None
    created_at: datetime
    updated_at: datetime
