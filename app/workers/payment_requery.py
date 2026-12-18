"""
Worker that processes Unknown payments and stale SentToBiller payments.

Usage:
    python -m app.workers.payment_requery --once
    python -m app.workers.payment_requery --loop
"""

import argparse
import time
from datetime import datetime, timezone

from app.database.connection import SessionLocal
from app.integrations.billers.registry import BillerGateway, get_biller_gateway
from app.services.payment_retry_service import (
    process_due_requeries,
    recover_stale_sent_to_biller,
)


def run_once(
    *,
    session_factory=None,
    gateway: BillerGateway | None = None,
    now: datetime | None = None,
) -> dict:
    factory = session_factory or SessionLocal
    current_time = now or datetime.now(timezone.utc)
    active_gateway = gateway or get_biller_gateway()

    with factory() as db:
        recovered = recover_stale_sent_to_biller(
            db,
            now=current_time,
        )
        requeries = process_due_requeries(
            db,
            now=current_time,
            gateway=active_gateway,
        )
        db.commit()

    return {
        "recovered": recovered,
        "requeried": requeries,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Process biller re-queries for Unknown payments.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single pass and exit.",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Run continuously.",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=30,
        help="Seconds between loop passes.",
    )
    args = parser.parse_args()

    if not args.once and not args.loop:
        parser.error("Specify --once or --loop.")

    if args.once:
        print(run_once())
        return

    while True:
        try:
            print(run_once())
        except Exception as exc:  # pragma: no cover - operational loop
            print(f"Re-query pass failed: {exc}")

        time.sleep(args.interval)


if __name__ == "__main__":
    main()
