
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol


class BillerError(Exception):
    """Base exception for normalized biller integration errors."""


class BillerTimeout(BillerError):
    """The biller did not answer within the configured timeout."""


class BillerUnavailable(BillerError):
    """The biller could not be reached or returned a server error."""


class BillerProtocolError(BillerError):
    """The biller returned an unexpected or malformed response."""


class BillerRejected(BillerError):
    """The biller explicitly refused the payment."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "BILLER_REJECTED",
    ) -> None:
        super().__init__(message)
        self.code = code


class BillerValidationError(BillerError):
    """The biller rejected the request before processing it."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "BILLER_VALIDATION_ERROR",
    ) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class BillerInquiryRequest:
    service_code: str
    input_values: dict[str, str]


@dataclass(frozen=True)
class BillerInquiryResult:
    bill_amount: Decimal
    biller_reference: str | None = None
    raw: dict | None = None


@dataclass(frozen=True)
class BillerPaymentRequest:
    payment_reference: str
    biller_reference: str | None
    service_code: str
    input_values: dict[str, str]
    amount: Decimal


@dataclass(frozen=True)
class BillerPaymentResult:
    outcome: Literal["COMPLETED", "FAILED", "UNKNOWN"]
    biller_reference: str | None = None
    failure_code: str | None = None
    failure_message: str | None = None
    raw: dict | None = None


@dataclass(frozen=True)
class BillerStatusResult:
    outcome: Literal["COMPLETED", "FAILED", "PENDING"]
    biller_reference: str | None = None
    failure_code: str | None = None
    failure_message: str | None = None


class BillerAdapter(Protocol):
    def inquire(self, request: BillerInquiryRequest) -> BillerInquiryResult:
        ...

    def pay(self, request: BillerPaymentRequest) -> BillerPaymentResult:
        ...

    def query_status(self, reference: str) -> BillerStatusResult:
        ...
