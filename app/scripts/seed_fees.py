"""Seed default fee and commission configuration.

Usage:
    python -m app.scripts.seed_fees
    python -m app.scripts.seed_fees --effective-from 2026-12-17
    python -m app.scripts.seed_fees --promotion-biller-code ELECTROCO \
        --promotion-service-code ELEC --promotion-start 2026-12-17 \
        --promotion-end 2026-12-31
"""

import argparse
from datetime import date
from typing import Any

from app.services import commission_service, fee_service


def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def run_seed(
    db,
    *,
    effective_from: date | None = None,
    promotion_biller_id: Any = None,
    promotion_service_id: Any = None,
    promotion_biller_code: str | None = None,
    promotion_service_code: str | None = None,
    promotion_start: date | None = None,
    promotion_end: date | None = None,
    promotion_name: str | None = None,
) -> dict[str, Any]:
    fee_result = fee_service.seed_default_fee_rules(
        db,
        effective_from=effective_from,
    )
    commission_rule, commission_created = (
        commission_service.seed_default_commission_rule(
            db,
            effective_from=effective_from,
        )
    )

    promotion_result = None
    promotion_requested = any(
        value is not None
        for value in (
            promotion_biller_id,
            promotion_service_id,
            promotion_biller_code,
            promotion_service_code,
        )
    )

    if promotion_requested:
        if promotion_start is None or promotion_end is None:
            raise ValueError(
                "Promotion start and end dates are required when "
                "configuring a promotion."
            )

        promotion, promotion_created = fee_service.seed_zero_fee_promotion(
            db,
            start_date=promotion_start,
            end_date=promotion_end,
            biller_id=promotion_biller_id,
            service_id=promotion_service_id,
            biller_code=promotion_biller_code,
            service_code=promotion_service_code,
            name=promotion_name,
        )
        promotion_result = {
            "id": str(promotion.id),
            "created": promotion_created,
        }

    return {
        "fees": fee_result,
        "commission": {
            "id": str(commission_rule.id),
            "created": commission_created,
            "rate": str(commission_rule.rate),
        },
        "promotion": promotion_result,
    }


def main() -> None:
    from app.database.connection import SessionLocal

    parser = argparse.ArgumentParser(
        description="Seed default fee rules, commission rule, and promotions.",
    )
    parser.add_argument(
        "--effective-from",
        type=_parse_date,
        default=None,
        help="Effective date for default rules (YYYY-MM-DD).",
    )
    parser.add_argument("--promotion-biller-id", default=None)
    parser.add_argument("--promotion-service-id", default=None)
    parser.add_argument("--promotion-biller-code", default=None)
    parser.add_argument("--promotion-service-code", default=None)
    parser.add_argument("--promotion-start", type=_parse_date, default=None)
    parser.add_argument("--promotion-end", type=_parse_date, default=None)
    parser.add_argument("--promotion-name", default=None)
    args = parser.parse_args()

    with SessionLocal() as db:
        result = run_seed(
            db,
            effective_from=args.effective_from,
            promotion_biller_id=args.promotion_biller_id,
            promotion_service_id=args.promotion_service_id,
            promotion_biller_code=args.promotion_biller_code,
            promotion_service_code=args.promotion_service_code,
            promotion_start=args.promotion_start,
            promotion_end=args.promotion_end,
            promotion_name=args.promotion_name,
        )

    print(result)


if __name__ == "__main__":
    main()
