import os
import threading
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

DEFAULT_PENDING_CHECKS = 1
DEFAULT_SLOW_SECONDS = 11.0


class AquaCoFault(Exception):
    """Business-level SOAP fault returned by the AquaCo mock."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Bill:
    meter_number: str
    service_code: str
    bill_no: str
    amount_due: Decimal
    customer_name: str = "AquaCo Customer"
    due_date: str = "2026-12-31"
    pending_checks: int = 0
    paid: bool = False
    pending_payment_ref: str | None = None


@dataclass
class PaymentRecord:
    payment_ref: str
    bill_no: str
    amount: Decimal
    transaction_no: str
    status: str
    initial_status: str
    pending_checks_remaining: int = 0


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


class AquaCoState:
    """Thread-safe in-memory state for the AquaCo SOAP mock server."""

    DOWN_METER = "AQ-DOWN"
    SLOW_METER = "AQ-SLOW"
    SLOW_BILL_NO = "AQ-BILL-SLOW"

    def __init__(
        self,
        pending_checks: int | None = None,
        slow_seconds: float | None = None,
    ) -> None:
        self._lock = threading.Lock()
        configured_pending = (
            pending_checks
            if pending_checks is not None
            else _env_int(
                "AQUACO_MOCK_PENDING_CHECKS",
                DEFAULT_PENDING_CHECKS,
            )
        )
        configured_slow = (
            slow_seconds
            if slow_seconds is not None
            else _env_float(
                "AQUACO_MOCK_SLOW_SECONDS",
                DEFAULT_SLOW_SECONDS,
            )
        )
        self.pending_checks = max(0, configured_pending)
        self.slow_seconds = max(0.0, configured_slow)
        self._initialize_locked()

    def _initialize_locked(self) -> None:
        self._bills_by_meter: dict[str, Bill] = {}
        self._bills_by_no: dict[str, Bill] = {}
        self._payments: dict[str, PaymentRecord] = {}
        self._transaction_counter = 0

        fixtures = [
            Bill(
                meter_number="AQ-1001",
                service_code="WATER",
                bill_no="AQ-BILL-1001",
                amount_due=Decimal("125.50"),
            ),
            Bill(
                meter_number="AQ-2002",
                service_code="WATER",
                bill_no="AQ-BILL-2002",
                amount_due=Decimal("250.00"),
            ),
            Bill(
                meter_number="AQ-PENDING",
                service_code="WATER",
                bill_no="AQ-BILL-PENDING",
                amount_due=Decimal("100.00"),
                pending_checks=self.pending_checks,
            ),
            Bill(
                meter_number="AQ-SLOW",
                service_code="WATER",
                bill_no="AQ-BILL-SLOW",
                amount_due=Decimal("75.00"),
            ),
        ]

        for bill in fixtures:
            self._add_bill_locked(bill)

    def _add_bill_locked(self, bill: Bill) -> None:
        old_for_meter = self._bills_by_meter.get(bill.meter_number)
        if old_for_meter is not None:
            self._bills_by_no.pop(old_for_meter.bill_no, None)

        old_for_bill_no = self._bills_by_no.get(bill.bill_no)
        if (
            old_for_bill_no is not None
            and old_for_bill_no.meter_number != bill.meter_number
        ):
            self._bills_by_meter.pop(old_for_bill_no.meter_number, None)

        self._bills_by_meter[bill.meter_number] = bill
        self._bills_by_no[bill.bill_no] = bill

    def reset(self) -> None:
        with self._lock:
            self._initialize_locked()

    def seed_bill(
        self,
        *,
        meter_number: str,
        service_code: str,
        bill_no: str,
        amount_due: str | Decimal,
        customer_name: str = "AquaCo Customer",
        pending_checks: int = 0,
    ) -> None:
        meter = str(meter_number).strip()
        service = str(service_code).strip()
        bill_number = str(bill_no).strip()

        if not meter:
            raise ValueError("meter_number is required.")
        if not service:
            raise ValueError("service_code is required.")
        if not bill_number:
            raise ValueError("bill_no is required.")

        try:
            amount = Decimal(str(amount_due).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("amount_due must be a valid decimal.") from exc

        if not amount.is_finite() or amount <= 0:
            raise ValueError("amount_due must be a positive finite decimal.")

        checks = int(pending_checks)
        if checks < 0:
            raise ValueError("pending_checks must not be negative.")

        bill = Bill(
            meter_number=meter,
            service_code=service,
            bill_no=bill_number,
            amount_due=amount,
            customer_name=str(customer_name).strip() or "AquaCo Customer",
            pending_checks=checks,
        )
        with self._lock:
            self._add_bill_locked(bill)

    def inquiry(self, service_code: str, meter_number: str) -> dict[str, str]:
        service = (service_code or "").strip()
        meter = (meter_number or "").strip()

        if not service:
            raise AquaCoFault("AQUA-101", "ServiceCode is required.")
        if not meter:
            raise AquaCoFault("AQUA-101", "MeterNo is required.")

        with self._lock:
            bill = self._bills_by_meter.get(meter)

        if bill is None:
            raise AquaCoFault("AQUA-100", "Unknown water meter.")

        return {
            "bill_no": bill.bill_no,
            "amount_due": format(bill.amount_due, ".2f"),
            "customer_name": bill.customer_name,
            "due_date": bill.due_date,
        }

    def pay(
        self,
        *,
        payment_ref: str,
        bill_no: str,
        paid_amount: str,
        meter_no: str,
        service_code: str,
    ) -> dict[str, str]:
        reference = (payment_ref or "").strip()
        bill_number = (bill_no or "").strip()
        amount_text = (paid_amount or "").strip()
        meter = (meter_no or "").strip()
        service = (service_code or "").strip()

        if not reference:
            raise AquaCoFault("AQUA-101", "PaymentRef is required.")
        if not bill_number:
            raise AquaCoFault("AQUA-101", "BillNo is required.")
        if not amount_text:
            raise AquaCoFault("AQUA-101", "PaidAmount is required.")
        if not meter:
            raise AquaCoFault("AQUA-101", "MeterNo is required.")
        if not service:
            raise AquaCoFault("AQUA-101", "ServiceCode is required.")

        try:
            amount = Decimal(amount_text)
        except (InvalidOperation, ValueError) as exc:
            raise AquaCoFault(
                "AQUA-101",
                "PaidAmount must be a valid decimal.",
            ) from exc

        if not amount.is_finite():
            raise AquaCoFault("AQUA-101", "PaidAmount must be finite.")

        with self._lock:
            existing = self._payments.get(reference)
            if existing is not None:
                if existing.bill_no == bill_number and existing.amount == amount:
                    return {
                        "transaction_no": existing.transaction_no,
                        "status": existing.initial_status,
                    }
                raise AquaCoFault(
                    "AQUA-204",
                    "PaymentRef was already used for a different bill or amount.",
                )

            bill = self._bills_by_no.get(bill_number)
            if bill is None:
                raise AquaCoFault("AQUA-202", "Bill was not found.")

            if bill.paid or bill.pending_payment_ref is not None:
                raise AquaCoFault("AQUA-200", "Bill has already been paid.")

            if amount > bill.amount_due:
                raise AquaCoFault(
                    "AQUA-201",
                    "PaidAmount exceeds the outstanding balance.",
                )
            if amount < bill.amount_due:
                raise AquaCoFault(
                    "AQUA-203",
                    "PaidAmount is less than the outstanding balance.",
                )

            self._transaction_counter += 1
            transaction_no = f"AQ-TXN-{self._transaction_counter:06d}"

            if bill.pending_checks > 0:
                status = "PENDING"
                remaining = bill.pending_checks
                bill.pending_payment_ref = reference
            else:
                status = "PAID"
                remaining = 0
                bill.paid = True

            record = PaymentRecord(
                payment_ref=reference,
                bill_no=bill_number,
                amount=amount,
                transaction_no=transaction_no,
                status=status,
                initial_status=status,
                pending_checks_remaining=remaining,
            )
            self._payments[reference] = record

            return {
                "transaction_no": record.transaction_no,
                "status": record.status,
            }

    def status(self, payment_ref: str) -> dict[str, str]:
        reference = (payment_ref or "").strip()
        if not reference:
            raise AquaCoFault("AQUA-101", "PaymentRef is required.")

        with self._lock:
            record = self._payments.get(reference)
            if record is None:
                raise AquaCoFault("AQUA-300", "Unknown payment reference.")

            if record.status == "PENDING":
                if record.pending_checks_remaining > 0:
                    record.pending_checks_remaining -= 1
                    return {
                        "transaction_no": record.transaction_no,
                        "status": "PENDING",
                    }
                record.status = "PAID"
                bill = self._bills_by_no.get(record.bill_no)
                if bill is not None:
                    bill.paid = True
                    bill.pending_payment_ref = None

            return {
                "transaction_no": record.transaction_no,
                "status": record.status,
            }
