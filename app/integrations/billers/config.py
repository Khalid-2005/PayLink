import os

DEFAULT_ELECTROCO_BASE_URL = "http://localhost:9001"
DEFAULT_AQUACO_BASE_URL = "http://localhost:9002"
DEFAULT_TOPUPNET_BASE_URL = "http://localhost:9003"
DEFAULT_ELECTROCO_SIGNING_SECRET = "local-electroco-v2-secret-change-me"
DEFAULT_TOPUPNET_CALLBACK_SECRET = "local-topupnet-callback-secret-change-me"
DEFAULT_BILLER_TIMEOUT_SECONDS = 10.0
DEFAULT_INQUIRY_TTL_MINUTES = 10


def get_electroco_base_url() -> str:
    return os.getenv(
        "PAYLINK_ELECTROCO_BASE_URL",
        DEFAULT_ELECTROCO_BASE_URL,
    )


def get_aquaco_base_url() -> str:
    return os.getenv(
        "PAYLINK_AQUACO_BASE_URL",
        DEFAULT_AQUACO_BASE_URL,
    )


def get_biller_timeout() -> float:
    value = os.getenv(
        "PAYLINK_BILLER_TIMEOUT_SECONDS",
        str(DEFAULT_BILLER_TIMEOUT_SECONDS),
    )

    try:
        timeout = float(value)
    except ValueError as exc:
        raise RuntimeError("PAYLINK_BILLER_TIMEOUT_SECONDS must be a number.") from exc

    if timeout <= 0:
        raise RuntimeError("PAYLINK_BILLER_TIMEOUT_SECONDS must be greater than zero.")

    return timeout


def get_inquiry_ttl_minutes() -> int:
    value = os.getenv(
        "PAYLINK_INQUIRY_TTL_MINUTES",
        str(DEFAULT_INQUIRY_TTL_MINUTES),
    )

    try:
        minutes = int(value)
    except ValueError as exc:
        raise RuntimeError("PAYLINK_INQUIRY_TTL_MINUTES must be an integer.") from exc

    if minutes <= 0:
        raise RuntimeError("PAYLINK_INQUIRY_TTL_MINUTES must be greater than zero.")

    return minutes


def get_electroco_signing_secret() -> str:
    return os.getenv("PAYLINK_ELECTROCO_SIGNING_SECRET", DEFAULT_ELECTROCO_SIGNING_SECRET)


def get_topupnet_base_url() -> str:
    return os.getenv("PAYLINK_TOPUPNET_BASE_URL", DEFAULT_TOPUPNET_BASE_URL)


def get_topupnet_callback_secret() -> str:
    return os.getenv("PAYLINK_TOPUPNET_CALLBACK_SECRET", DEFAULT_TOPUPNET_CALLBACK_SECRET)
