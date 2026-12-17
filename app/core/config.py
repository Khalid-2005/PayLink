import os
from decimal import Decimal

DEFAULT_MIN_PAYMENT = Decimal("5.00")
DEFAULT_MAX_PAYMENT = Decimal("10000.00")
DEFAULT_BASIC_DAILY_LIMIT = Decimal("5000.00")
DEFAULT_VERIFIED_DAILY_LIMIT = Decimal("30000.00")

DEFAULT_VELOCITY_MAX_ATTEMPTS = 5
DEFAULT_VELOCITY_WINDOW_SECONDS = 60
DEFAULT_VELOCITY_BLOCK_MINUTES = 10


def _get_positive_int_env(name: str, default: int) -> int:
    value = os.getenv(name, str(default))

    try:
        parsed = int(value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer.") from exc

    if parsed <= 0:
        raise RuntimeError(f"{name} must be greater than zero.")

    return parsed


def get_velocity_max_attempts() -> int:
    return _get_positive_int_env(
        "PAYLINK_VELOCITY_MAX_ATTEMPTS",
        DEFAULT_VELOCITY_MAX_ATTEMPTS,
    )


def get_velocity_window_seconds() -> int:
    return _get_positive_int_env(
        "PAYLINK_VELOCITY_WINDOW_SECONDS",
        DEFAULT_VELOCITY_WINDOW_SECONDS,
    )


def get_velocity_block_minutes() -> int:
    return _get_positive_int_env(
        "PAYLINK_VELOCITY_BLOCK_MINUTES",
        DEFAULT_VELOCITY_BLOCK_MINUTES,
    )
