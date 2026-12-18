from decimal import Decimal, InvalidOperation

import httpx

from app.integrations.billers.base import (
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


class TopUpNetAdapter:
    """REST adapter for TopUpNet's asynchronous accepted-then-callback contract."""

    def __init__(self, base_url: str, timeout: float = 10.0, client: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._client = client

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            if self._client is not None:
                return self._client.request(method, path, **kwargs)
            with httpx.Client(base_url=self.base_url, timeout=self.timeout) as client:
                return client.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise BillerTimeout("TopUpNet timed out.") from exc
        except httpx.RequestError as exc:
            raise BillerUnavailable("TopUpNet is unavailable.") from exc

    @staticmethod
    def _data(response: httpx.Response) -> dict:
        if response.status_code >= 500:
            raise BillerUnavailable("TopUpNet is currently unavailable.")
        try:
            data = response.json()
        except ValueError as exc:
            raise BillerProtocolError("TopUpNet returned malformed JSON.") from exc
        if not isinstance(data, dict):
            raise BillerProtocolError("TopUpNet returned an unexpected payload.")
        if response.status_code >= 400:
            raise BillerRejected(
                str(data.get("detail") or data.get("message") or "TopUpNet rejected request."),
                code=str(data.get("error_code") or "TOPUPNET_REJECTED"),
            )
        return data

    def inquire(self, request: BillerInquiryRequest) -> BillerInquiryResult:
        phone = request.input_values.get("phone_number") or request.input_values.get("mobile_number")
        amount = request.input_values.get("amount")
        if not phone or amount is None:
            raise BillerValidationError("TopUpNet requires phone_number and amount.", code="TOPUPNET_INPUT_REQUIRED")
        try:
            decimal_amount = Decimal(str(amount))
        except InvalidOperation as exc:
            raise BillerValidationError("Invalid top-up amount.", code="INVALID_AMOUNT") from exc
        data = self._data(self._request("POST", "/mock-billers/topupnet/inquiries", json={"phone_number": phone, "amount": str(decimal_amount), "service_id": request.service_code}))
        try:
            bill_amount = Decimal(str(data["amount"]))
        except (KeyError, InvalidOperation) as exc:
            raise BillerProtocolError("TopUpNet inquiry omitted amount.") from exc
        return BillerInquiryResult(bill_amount=bill_amount, biller_reference=str(data["invoice_reference"]), raw=data)

    def pay(self, request: BillerPaymentRequest) -> BillerPaymentResult:
        phone = request.input_values.get("phone_number") or request.input_values.get("mobile_number")
        data = self._data(self._request("POST", "/mock-billers/topupnet/topups", json={
            "phone_number": phone,
            "amount": str(request.amount),
            "payment_reference": request.payment_reference,
            "invoice_reference": request.biller_reference,
        }))
        if str(data.get("status", "")).lower() != "accepted" or not data.get("transaction_id"):
            raise BillerProtocolError("TopUpNet did not return an accepted transaction.")
        # The final state is intentionally deferred to the authenticated callback.
        return BillerPaymentResult(outcome="UNKNOWN", biller_reference=str(data["transaction_id"]), failure_code="TOPUPNET_ACCEPTED", failure_message="TopUpNet accepted the top-up; awaiting callback.", raw=data)

    def query_status(self, reference: str) -> BillerStatusResult:
        data = self._data(self._request("GET", f"/mock-billers/topupnet/transactions/{reference}"))
        status = str(data.get("status", "accepted")).lower()
        if status in {"success", "completed"}:
            return BillerStatusResult(outcome="COMPLETED", biller_reference=reference)
        if status in {"failed", "rejected"}:
            return BillerStatusResult(outcome="FAILED", biller_reference=reference, failure_code="TOPUPNET_FAILED", failure_message=str(data.get("failure_reason") or "TopUpNet failed the top-up."))
        return BillerStatusResult(outcome="PENDING", biller_reference=reference)
