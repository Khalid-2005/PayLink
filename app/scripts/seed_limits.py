"""Seed default payment limit rules.

Usage:
    python -m app.scripts.seed_limits
"""

from typing import Any

from app.services import risk_service


def run_seed(db) -> dict[str, Any]:
    return risk_service.seed_default_limit_rules(db)


def main() -> None:
    from app.database.connection import SessionLocal

    with SessionLocal() as db:
        result = run_seed(db)

    print(result)


if __name__ == "__main__":
    main()
