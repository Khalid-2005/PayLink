import hashlib
import hmac
import json
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

import httpx

from app.integrations.billers.base import (
    BillerAdapter,
    BillerInquiryRequest,
    BillerInquiryResult,
    BillerPaymentRequest,
    BillerPaymentResult,
    BillerProtocolError,
    BillerRejected,
    BillerStatusResult,
    BillerTimeout,
    BillerUnavailable,
    BillerValidationError,
)


class ElectroCoAdapter(BillerAdapter):
    """ElectroCo API v2 adapter. All amounts crossing the boundary are piasters."""

    def __init__(
        self,
        base_url: str,
        signing_secret: str,
        timeout: float = 10.0,
        client: httpx.Client | None = None,
    ) -> None:
        if not signing_secret:
            raise ValueError("ElectroCo v2 signing secret is required.")
        self.base_url = base_url.rstrip("/")
        self.signing_secret = signing_secret.encode("utf-8")
        self.timeout = timeout
        self._client = client

    @staticmethod
    def _to_piasters(amount: Decimal) -> int:
        if not amount.is_finite() or amount <= 0:
            raise BillerProtocolError("ElectroCo amount must be a positive decimal.")
        piasters = amount * Decimal("100")
        if piasters != piasters.to_integral_value():
            raise BillerProtocolError("ElectroCo amount has more than two decimals.")
        return int(piasters)

    @staticmethod
    def _from_piasters(value: object) -> Decimal:
        try:
            integer = int(value)
        except (TypeError, ValueError) as exc:
            raise BillerProtocolError("ElectroCo returned invalid piasters.") from exc
        if integer <= 0:
            raise BillerProtocolError("ElectroCo returned a non-positive amount.")
        return (Decimal(integer) / Decimal("100")).quantize(Decimal("0.01"))

    def _signature(self, method: str, path: str, timestamp: str, body: bytes) -> str:
        canonical = b"\n".join(
            [method.upper().encode(), path.encode(), timestamp.encode(), body]
        )
        digest = hmac.new(self.signing_secret, canonical, hashlib.sha256).hexdigest()
        return f"sha256={digest}"

    def _request(self, method: str, path: str, payload: dict | None = None) -> httpx.Response:
        body = (
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
            if payload is not None else b""
        )
        timestamp = str(int(time.time()))
        headers = {
            "Content-Type": "application/json",
            "X-API-Version": "2",
            "X-ElectroCo-Timestamp": timestamp,
            "X-ElectroCo-Signature": self._signature(method, path, timestamp, body),
        }
        try:
            if self._client is not None:
                return self._client.request(method, path, content=body, headers=headers)
            with httpx.Client(base_url=self.base_url, timeout=self.timeout) as client:
                return client.request(method, path, content=body, headers=headers)
        except httpx.TimeoutException as exc:
            raise BillerTimeout("ElectroCo did not respond within the timeout.") from exc
        except httpx.RequestError as exc:
            raise BillerUnavailable("ElectroCo could not be reached.") from exc

    @staticmethod
    def _json(response: httpx.Response) -> dict:
        try:
            data = response.json()
        except ValueError as exc:
            raise BillerProtocolError("ElectroCo returned malformed JSON.") from exc
        if not isinstance(data, dict):
            raise BillerProtocolError("ElectroCo returned an unexpected JSON payload.")
        return data

    def _raise_for_error_response(self, response: httpx.Response) -> None:
        if response.status_code >= 500:
            raise BillerUnavailable("ElectroCo is currently unavailable.")
        if response.status_code >= 400:
            data = self._json(response) if response.content else {}
            message = str(data.get("message") or "ElectroCo rejected the request.")
            code = str(data.get("error_code") or "BILLER_VALIDATION_ERROR")
            raise BillerValidationError(message, code=code)

    def inquire(self, request: BillerInquiryRequest) -> BillerInquiryResult:
        meter = request.input_values.get("meter_number") or request.input_values.get("meter_id")
        if not meter:
            raise BillerValidationError("meter_number is required", code="METER_REQUIRED")
        response = self._request("POST", "/v2/inquiries", {
            "service_id": request.service_code,
            "meter_id": meter,
        })
        self._raise_for_error_response(response)
        data = self._json(response)
        if data.get("error_code"):
            raise BillerRejected(str(data.get("message") or "Inquiry rejected"), code=str(data["error_code"]))
        return BillerInquiryResult(
            bill_amount=self._from_piasters(data.get("amount_piasters")),
            biller_reference=str(data["invoice_reference"]) if data.get("invoice_reference") else None,
            raw=data,
        )

    def pay(self, request: BillerPaymentRequest) -> BillerPaymentResult:
        response = self._request("POST", "/v2/payments", {
            "service_id": request.service_code,
            "client_reference": request.payment_reference,
            "invoice_reference": request.biller_reference,
            "amount_piasters": self._to_piasters(request.amount),
            "meter_id": request.input_values.get("meter_number") or request.input_values.get("meter_id"),
        })
        self._raise_for_error_response(response)
        data = self._json(response)
        status = str(data.get("payment_status", "")).upper()
        reference = str(data.get("provider_reference")) if data.get("provider_reference") else None
        if status in {"PAID", "COMPLETED", "SUCCESS"}:
            return BillerPaymentResult(outcome="COMPLETED", biller_reference=reference, raw=data)
        if status in {"REJECTED", "FAILED", "DECLINED"}:
            raise BillerRejected(str(data.get("message") or "ElectroCo refused the payment."), code=str(data.get("error_code") or "BILLER_REJECTED"))
        raise BillerProtocolError(f"ElectroCo v2 returned unknown payment_status: {status!r}.")

    def query_status(self, reference: str) -> BillerStatusResult:
        path = f"/v2/payments/{quote(reference, safe='')}"
        response = self._request("GET", path)
        if response.status_code == 404:
            return BillerStatusResult(outcome="FAILED", failure_code="BILLER_NOT_FOUND", failure_message="ElectroCo has no record of this payment.")
        self._raise_for_error_response(response)
        data = self._json(response)
        status = str(data.get("payment_status", "")).upper()
        provider_reference = str(data.get("provider_reference")) if data.get("provider_reference") else None
        if status in {"PAID", "COMPLETED", "SUCCESS"}:
            return BillerStatusResult(outcome="COMPLETED", biller_reference=provider_reference)
        if status in {"REJECTED", "FAILED", "DECLINED"}:
            return BillerStatusResult(outcome="FAILED", biller_reference=provider_reference, failure_code=str(data.get("error_code") or "BILLER_REJECTED"), failure_message=str(data.get("message") or "The biller refused the payment."))
        if status in {"PENDING", "PROCESSING", "ACCEPTED"}:
            return BillerStatusResult(outcome="PENDING", biller_reference=provider_reference)
        raise BillerProtocolError(f"ElectroCo v2 returned unknown payment_status: {status!r}.")
