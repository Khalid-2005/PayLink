import json
from decimal import Decimal

import httpx
import pytest

from app.integrations.billers.base import (
    BillerInquiryRequest,
    BillerPaymentRequest,
    BillerProtocolError,
    BillerRejected,
    BillerTimeout,
    BillerUnavailable,
)
from app.integrations.billers.electroco import ElectroCoAdapter


def _adapter(handler):
    client = httpx.Client(
        base_url="http://electroco.test",
        transport=httpx.MockTransport(handler),
    )
    return ElectroCoAdapter(
        base_url="http://electroco.test",
        signing_secret="test-electroco-secret",
        timeout=10,
        client=client,
    )


def test_inquiry_success():
    def handler(request):
        assert request.url.path == "/v2/inquiries"
        payload = json.loads(request.content)
        assert payload == {"service_id": "ELEC", "meter_id": "M-100"}
        assert request.headers["X-API-Version"] == "2"
        assert request.headers["X-ElectroCo-Signature"].startswith("sha256=")
        return httpx.Response(
            200,
            json={"amount_piasters": 12550, "invoice_reference": "B-1"},
        )

    result = _adapter(handler).inquire(
        BillerInquiryRequest(
            service_code="ELEC",
            input_values={"meter_number": "M-100"},
        )
    )

    assert result.bill_amount == Decimal("125.50")
    assert result.biller_reference == "B-1"


def test_inquiry_timeout_is_mapped():
    def handler(request):
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(BillerTimeout):
        _adapter(handler).inquire(
            BillerInquiryRequest(
                service_code="ELEC",
                input_values={"meter_number": "M-100"},
            )
        )


def test_server_error_is_mapped_to_unavailable():
    def handler(request):
        return httpx.Response(503, text="down")

    with pytest.raises(BillerUnavailable):
        _adapter(handler).inquire(
            BillerInquiryRequest(
                service_code="ELEC",
                input_values={"meter_number": "M-100"},
            )
        )


def test_malformed_json_is_mapped_to_protocol_error():
    def handler(request):
        return httpx.Response(200, text="not-json")

    with pytest.raises(BillerProtocolError):
        _adapter(handler).inquire(
            BillerInquiryRequest(
                service_code="ELEC",
                input_values={"meter_number": "M-100"},
            )
        )


def test_payment_completed_and_rejected():
    def completed_handler(request):
        payload = json.loads(request.content)
        assert request.url.path == "/v2/payments"
        assert payload["amount_piasters"] == 12550
        assert payload["client_reference"] == "PL-1"
        return httpx.Response(200, json={"payment_status": "PAID", "provider_reference": "PAY-1"})

    result = _adapter(completed_handler).pay(
        BillerPaymentRequest(
            payment_reference="PL-1",
            biller_reference="B-1",
            service_code="ELEC",
            input_values={"meter_number": "M-100"},
            amount=Decimal("125.50"),
        )
    )
    assert result.outcome == "COMPLETED"
    assert result.biller_reference == "PAY-1"

    def rejected_handler(request):
        return httpx.Response(
            200,
            json={
                "payment_status": "REJECTED",
                "error_code": "BILL_PAID",
                "message": "Already paid.",
            },
        )

    with pytest.raises(BillerRejected) as exc_info:
        _adapter(rejected_handler).pay(
            BillerPaymentRequest(
                payment_reference="PL-2",
                biller_reference="B-1",
                service_code="ELEC",
                input_values={"meter_number": "M-100"},
                amount=Decimal("125.50"),
            )
        )

    assert exc_info.value.code == "BILL_PAID"


def test_query_status_outcomes():
    def status_handler(status, code=200, error_code=None, message=None):
        def handler(request):
            body = {"payment_status": status}
            if error_code:
                body["error_code"] = error_code
            if message:
                body["message"] = message
            return httpx.Response(code, json=body)

        return handler

    pending = _adapter(status_handler("PENDING")).query_status("PL-1")
    assert pending.outcome == "PENDING"

    completed = _adapter(status_handler("PAID")).query_status("PL-1")
    assert completed.outcome == "COMPLETED"

    failed = _adapter(
        status_handler(
            "REJECTED",
            error_code="BILL_PAID",
            message="Already paid.",
        )
    ).query_status("PL-1")
    assert failed.outcome == "FAILED"
    assert failed.failure_code == "BILL_PAID"

    missing = _adapter(
        lambda request: httpx.Response(404, json={"message": "Not found"})
    ).query_status("PL-1")
    assert missing.outcome == "FAILED"
    assert missing.failure_code == "BILLER_NOT_FOUND"
    assert missing.failure_message
