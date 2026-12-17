
from decimal import Decimal, InvalidOperation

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
    """ElectroCo REST/JSON adapter."""

    def __init__(
        self,
        base_url: str,
        timeout: float = 10.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url
        self.timeout = timeout
        self._client = client

    def _request(
        self,
        method: str,
        path: str,
        **kwargs,
    ) -> httpx.Response:
        try:
            if self._client is not None:
                return self._client.request(method, path, **kwargs)

            with httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout,
            ) as client:
                return client.request(method, path, **kwargs)

        except httpx.TimeoutException as exc:
            raise BillerTimeout(
                "ElectroCo did not respond within the timeout."
            ) from exc
        except httpx.RequestError as exc:
            raise BillerUnavailable(
                "ElectroCo could not be reached."
            ) from exc

    @staticmethod
    def _json(response: httpx.Response) -> dict:
        try:
            data = response.json()
        except ValueError as exc:
            raise BillerProtocolError(
                "ElectroCo returned malformed JSON."
            ) from exc

        if not isinstance(data, dict):
            raise BillerProtocolError(
                "ElectroCo returned an unexpected JSON payload."
            )

        return data

    @staticmethod
    def _raise_for_error_response(response: httpx.Response) -> None:
        if response.status_code >= 500:
            raise BillerUnavailable(
                "ElectroCo is currently unavailable."
            )

        if response.status_code >= 400:
            message = "ElectroCo rejected the request."
            code = "BILLER_VALIDATION_ERROR"

            try:
                data = response.json()
                if isinstance(data, dict):
                    message = str(
                        data.get("message")
                        or data.get("error")
                        or message
                    )
                    code = str(data.get("error_code") or code)
            except ValueError:
                pass

            raise BillerValidationError(message, code=code)

    def inquire(
        self,
        request: BillerInquiryRequest,
    ) -> BillerInquiryResult:
        payload = {
            "service_code": request.service_code,
            **request.input_values,
        }

        response = self._request(
            "POST",
            "/inquiries",
            json=payload,
        )

        self._raise_for_error_response(response)
        data = self._json(response)

        if data.get("error_code"):
            raise BillerRejected(
                str(data.get("message") or "ElectroCo rejected the inquiry."),
                code=str(data["error_code"]),
            )

        try:
            bill_amount = Decimal(str(data["bill_amount"]))
        except (KeyError, TypeError, InvalidOperation) as exc:
            raise BillerProtocolError(
                "ElectroCo did not return a valid bill amount."
            ) from exc

        if not bill_amount.is_finite() or bill_amount <= 0:
            raise BillerProtocolError(
                "ElectroCo returned an invalid bill amount."
            )

        biller_reference = data.get("bill_reference")
        if biller_reference is not None:
            biller_reference = str(biller_reference)

        return BillerInquiryResult(
            bill_amount=bill_amount,
            biller_reference=biller_reference,
            raw=data,
        )

    def pay(self, request: BillerPaymentRequest) -> BillerPaymentResult:
        payload = {
            "service_code": request.service_code,
            "payment_reference": request.payment_reference,
            "bill_reference": request.biller_reference,
            "amount": str(request.amount),
            **request.input_values,
        }

        response = self._request(
            "POST",
            "/payments",
            json=payload,
        )

        self._raise_for_error_response(response)
        data = self._json(response)

        status = str(data.get("status", "")).upper()
        biller_reference = data.get("biller_reference")
        if biller_reference is not None:
            biller_reference = str(biller_reference)

        if status in {"PAID", "COMPLETED", "SUCCESS"}:
            return BillerPaymentResult(
                outcome="COMPLETED",
                biller_reference=biller_reference,
                raw=data,
            )

        if status in {"REJECTED", "FAILED", "DECLINED"}:
            raise BillerRejected(
                str(data.get("message") or "ElectroCo refused the payment."),
                code=str(data.get("error_code") or "BILLER_REJECTED"),
            )

        raise BillerProtocolError(
            f"ElectroCo returned an unknown payment status: {status!r}."
        )

    def query_status(self, reference: str) -> BillerStatusResult:
        response = self._request(
            "GET",
            f"/payments/{reference}",
        )

        if response.status_code == 404:
            return BillerStatusResult(
                outcome="FAILED",
                failure_code="BILLER_NOT_FOUND",
                failure_message=(
                    "ElectroCo has no record of this payment."
                ),
            )

        self._raise_for_error_response(response)
        data = self._json(response)

        status = str(data.get("status", "")).upper()
        biller_reference = data.get("biller_reference")
        if biller_reference is not None:
            biller_reference = str(biller_reference)

        if status in {"PAID", "COMPLETED", "SUCCESS"}:
            return BillerStatusResult(
                outcome="COMPLETED",
                biller_reference=biller_reference,
            )

        if status in {"REJECTED", "FAILED", "DECLINED"}:
            return BillerStatusResult(
                outcome="FAILED",
                biller_reference=biller_reference,
                failure_code=str(
                    data.get("error_code") or "BILLER_REJECTED"
                ),
                failure_message=str(
                    data.get("message") or "The biller refused the payment."
                ),
            )

        if status in {"PENDING", "PROCESSING", "ACCEPTED"}:
            return BillerStatusResult(
                outcome="PENDING",
                biller_reference=biller_reference,
            )

        raise BillerProtocolError(
            f"ElectroCo returned an unknown status: {status!r}."
        )
