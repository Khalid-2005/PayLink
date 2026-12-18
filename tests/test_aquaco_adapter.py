import xml.etree.ElementTree as ET
from decimal import Decimal

import httpx
import pytest

from app.integrations.billers.aquaco import AquaCoAdapter
from app.integrations.billers.base import (
    BillerInquiryRequest,
    BillerPaymentRequest,
    BillerProtocolError,
    BillerRejected,
    BillerTimeout,
    BillerUnavailable,
    BillerValidationError,
)

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
AQUA_NS = "urn:paylink:aquaco:v1"


def _envelope(body: str, *, prefix: str = "soap", aqua: str = "aqu") -> str:
    return (
        f'<{prefix}:Envelope xmlns:{prefix}="{SOAP_NS}" '
        f'xmlns:{aqua}="{AQUA_NS}">'
        f"<{prefix}:Body>{body}</{prefix}:Body>"
        f"</{prefix}:Envelope>"
    )


def _adapter(handler) -> AquaCoAdapter:
    client = httpx.Client(
        base_url="http://aquaco.test",
        transport=httpx.MockTransport(handler),
    )
    return AquaCoAdapter(
        base_url="http://aquaco.test",
        timeout=10,
        client=client,
    )


def _inquiry_request(
    meter_number: str | None = "AQ-1001",
    service_code: str = "WATER",
) -> BillerInquiryRequest:
    values = {}
    if meter_number is not None:
        values["meter_number"] = meter_number
    return BillerInquiryRequest(
        service_code=service_code,
        input_values=values,
    )


def _payment_request(
    payment_reference: str = "PL-1",
    biller_reference: str | None = "AQ-BILL-1001",
    amount: Decimal = Decimal("125.50"),
    meter_number: str = "AQ-1001",
    service_code: str = "WATER",
) -> BillerPaymentRequest:
    return BillerPaymentRequest(
        payment_reference=payment_reference,
        biller_reference=biller_reference,
        service_code=service_code,
        input_values={"meter_number": meter_number},
        amount=amount,
    )


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def test_inquiry_success_builds_soap_request_and_parses_response():
    def handler(request):
        assert request.url.path == "/soap"
        assert (
            request.headers["SOAPAction"]
            == "urn:paylink:aquaco:v1#BillInquiry"
        )
        assert request.headers["content-type"].startswith("text/xml")
        root = ET.fromstring(request.content)
        values = {
            _local_name(element.tag): (element.text or "")
            for element in root.iter()
            if len(element) == 0
        }
        assert values["MeterNo"] == "AQ-1001"
        assert values["ServiceCode"] == "WATER"
        return httpx.Response(
            200,
            text=_envelope(
                "<aqu:BillInquiryResponse>"
                "<aqu:BillNo>AQ-BILL-1001</aqu:BillNo>"
                "<aqu:AmountDue>125.50</aqu:AmountDue>"
                "<aqu:CustomerName>AquaCo Customer</aqu:CustomerName>"
                "<aqu:DueDate>2026-12-31</aqu:DueDate>"
                "</aqu:BillInquiryResponse>"
            ),
        )

    result = _adapter(handler).inquire(_inquiry_request())

    assert result.bill_amount == Decimal("125.50")
    assert result.biller_reference == "AQ-BILL-1001"
    assert result.raw
    assert result.raw["AmountDue"] == "125.50"


def test_request_xml_escapes_special_characters():
    captured = {}

    def handler(request):
        captured["body"] = request.content.decode("utf-8")
        return httpx.Response(
            200,
            text=_envelope(
                "<aqu:BillInquiryResponse>"
                "<aqu:BillNo>AQ-BILL-1</aqu:BillNo>"
                "<aqu:AmountDue>10.00</aqu:AmountDue>"
                "</aqu:BillInquiryResponse>"
            ),
        )

    result = _adapter(handler).inquire(
        _inquiry_request(
            meter_number="M-&<1>",
            service_code="WA&TER",
        )
    )

    assert result.bill_amount == Decimal("10.00")
    assert "&amp;" in captured["body"]
    assert "&lt;" in captured["body"]
    assert "M-&<1>" not in captured["body"]

    root = ET.fromstring(captured["body"])
    values = {
        _local_name(element.tag): element.text or ""
        for element in root.iter()
        if len(element) == 0
    }
    assert values["MeterNo"] == "M-&<1>"
    assert values["ServiceCode"] == "WA&TER"


def test_inquiry_timeout_is_mapped():
    def handler(request):
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(BillerTimeout):
        _adapter(handler).inquire(_inquiry_request())


def test_request_error_is_mapped_to_unavailable():
    def handler(request):
        raise httpx.ConnectError("connection failed", request=request)

    with pytest.raises(BillerUnavailable):
        _adapter(handler).inquire(_inquiry_request())


def test_server_error_is_mapped_to_unavailable():
    def handler(request):
        return httpx.Response(503, text="down")

    with pytest.raises(BillerUnavailable):
        _adapter(handler).inquire(_inquiry_request())


def test_client_error_with_soap_fault_is_validation_error():
    fault = _envelope(
        "<soap:Fault>"
        "<faultcode>soap:Client</faultcode>"
        "<faultstring>Bad request.</faultstring>"
        "<detail>"
        "<aqu:AquaError>"
        "<aqu:Code>AQUA-101</aqu:Code>"
        "<aqu:Message>Bad request.</aqu:Message>"
        "</aqu:AquaError>"
        "</detail>"
        "</soap:Fault>"
    )

    def handler(request):
        return httpx.Response(400, text=fault)

    with pytest.raises(BillerValidationError) as exc_info:
        _adapter(handler).inquire(_inquiry_request())

    assert exc_info.value.code == "AQUA-101"
    assert "Bad request." in str(exc_info.value)


def test_client_error_without_parseable_body_is_validation_error():
    def handler(request):
        return httpx.Response(400, text="bad request")

    with pytest.raises(BillerValidationError):
        _adapter(handler).inquire(_inquiry_request())


def test_malformed_xml_is_mapped_to_protocol_error():
    def handler(request):
        return httpx.Response(200, text="not-xml")

    with pytest.raises(BillerProtocolError):
        _adapter(handler).inquire(_inquiry_request())


@pytest.mark.parametrize(
    "payload",
    [
        "<!DOCTYPE foo><foo/>",
        "<!ENTITY xxe SYSTEM 'file:///etc/passwd'><foo/>",
    ],
)
def test_doctype_and_entity_payloads_are_rejected(payload):
    def handler(request):
        return httpx.Response(200, text=payload)

    with pytest.raises(BillerProtocolError):
        _adapter(handler).inquire(_inquiry_request())


def test_inquiry_soap_fault_is_validation_error():
    fault = _envelope(
        "<soap:Fault>"
        "<faultcode>soap:Client</faultcode>"
        "<faultstring>Unknown water meter.</faultstring>"
        "<detail>"
        "<aqu:AquaError>"
        "<aqu:Code>AQUA-100</aqu:Code>"
        "<aqu:Message>Unknown water meter.</aqu:Message>"
        "</aqu:AquaError>"
        "</detail>"
        "</soap:Fault>"
    )

    def handler(request):
        return httpx.Response(200, text=fault)

    with pytest.raises(BillerValidationError) as exc_info:
        _adapter(handler).inquire(_inquiry_request())

    assert exc_info.value.code == "AQUA-100"
    assert str(exc_info.value) == "Unknown water meter."


def test_soap_fault_falls_back_to_faultcode_and_faultstring():
    fault = _envelope(
        "<soap:Fault>"
        "<faultcode>soap:Server</faultcode>"
        "<faultstring>Server failure.</faultstring>"
        "</soap:Fault>"
    )

    def handler(request):
        return httpx.Response(200, text=fault)

    with pytest.raises(BillerValidationError) as exc_info:
        _adapter(handler).inquire(_inquiry_request())

    assert exc_info.value.code == "soap:Server"
    assert str(exc_info.value) == "Server failure."


def test_soap_fault_without_code_defaults_to_aqua_fault():
    fault = _envelope("<soap:Fault></soap:Fault>")

    def handler(request):
        return httpx.Response(200, text=fault)

    with pytest.raises(BillerValidationError) as exc_info:
        _adapter(handler).inquire(_inquiry_request())

    assert exc_info.value.code == "AQUA_FAULT"


@pytest.mark.parametrize(
    "amount",
    ["0", "-5.00", "NaN", "Infinity", "abc"],
)
def test_inquiry_invalid_amount_is_protocol_error(amount):
    def handler(request):
        return httpx.Response(
            200,
            text=_envelope(
                "<aqu:BillInquiryResponse>"
                "<aqu:BillNo>AQ-BILL-1001</aqu:BillNo>"
                f"<aqu:AmountDue>{amount}</aqu:AmountDue>"
                "</aqu:BillInquiryResponse>"
            ),
        )

    with pytest.raises(BillerProtocolError):
        _adapter(handler).inquire(_inquiry_request())


def test_inquiry_missing_amount_or_bill_no_is_protocol_error():
    responses = [
        _envelope(
            "<aqu:BillInquiryResponse>"
            "<aqu:BillNo>AQ-BILL-1001</aqu:BillNo>"
            "</aqu:BillInquiryResponse>"
        ),
        _envelope(
            "<aqu:BillInquiryResponse>"
            "<aqu:AmountDue>125.50</aqu:AmountDue>"
            "</aqu:BillInquiryResponse>"
        ),
    ]

    for body in responses:
        def handler(request, body=body):
            return httpx.Response(200, text=body)

        with pytest.raises(BillerProtocolError):
            _adapter(handler).inquire(_inquiry_request())


def test_inquiry_requires_meter_number():
    called = False

    def handler(request):
        nonlocal called
        called = True
        return httpx.Response(200, text="")

    with pytest.raises(BillerValidationError) as exc_info:
        _adapter(handler).inquire(_inquiry_request(meter_number=None))

    assert exc_info.value.code == "AQUA-101"
    assert not called


def test_payment_success_paid():
    def handler(request):
        assert (
            request.headers["SOAPAction"]
            == "urn:paylink:aquaco:v1#PayBill"
        )
        root = ET.fromstring(request.content)
        values = {
            _local_name(element.tag): (element.text or "")
            for element in root.iter()
            if len(element) == 0
        }
        assert values["PaymentRef"] == "PL-1"
        assert values["BillNo"] == "AQ-BILL-1001"
        assert values["PaidAmount"] == "125.50"
        assert values["MeterNo"] == "AQ-1001"
        assert values["ServiceCode"] == "WATER"
        return httpx.Response(
            200,
            text=_envelope(
                "<aqu:PayBillResponse>"
                "<aqu:TransactionNo>AQ-TXN-000001</aqu:TransactionNo>"
                "<aqu:Status>PAID</aqu:Status>"
                "</aqu:PayBillResponse>"
            ),
        )

    result = _adapter(handler).pay(_payment_request())

    assert result.outcome == "COMPLETED"
    assert result.biller_reference == "AQ-TXN-000001"
    assert result.raw
    assert result.raw["Status"] == "PAID"


def test_payment_requires_bill_reference():
    called = False

    def handler(request):
        nonlocal called
        called = True
        return httpx.Response(200, text="")

    with pytest.raises(BillerValidationError) as exc_info:
        _adapter(handler).pay(_payment_request(biller_reference=None))

    assert exc_info.value.code == "AQUA-101"
    assert not called


def test_payment_validation_fault_is_validation_error():
    fault = _envelope(
        "<soap:Fault>"
        "<faultcode>soap:Client</faultcode>"
        "<faultstring>Invalid request.</faultstring>"
        "<detail>"
        "<aqu:AquaError>"
        "<aqu:Code>AQUA-101</aqu:Code>"
        "<aqu:Message>Invalid request.</aqu:Message>"
        "</aqu:AquaError>"
        "</detail>"
        "</soap:Fault>"
    )

    def handler(request):
        return httpx.Response(200, text=fault)

    with pytest.raises(BillerValidationError) as exc_info:
        _adapter(handler).pay(_payment_request())

    assert exc_info.value.code == "AQUA-101"


def test_payment_rejection_fault_is_biller_rejected():
    fault = _envelope(
        "<soap:Fault>"
        "<faultcode>soap:Client</faultcode>"
        "<faultstring>Amount exceeds balance.</faultstring>"
        "<detail>"
        "<aqu:AquaError>"
        "<aqu:Code>AQUA-201</aqu:Code>"
        "<aqu:Message>Amount exceeds balance.</aqu:Message>"
        "</aqu:AquaError>"
        "</detail>"
        "</soap:Fault>"
    )

    def handler(request):
        return httpx.Response(200, text=fault)

    with pytest.raises(BillerRejected) as exc_info:
        _adapter(handler).pay(_payment_request())

    assert exc_info.value.code == "AQUA-201"
    assert str(exc_info.value) == "Amount exceeds balance."


def test_payment_pending_maps_to_unknown():
    def handler(request):
        return httpx.Response(
            200,
            text=_envelope(
                "<aqu:PayBillResponse>"
                "<aqu:TransactionNo>AQ-TXN-000009</aqu:TransactionNo>"
                "<aqu:Status>PENDING</aqu:Status>"
                "</aqu:PayBillResponse>"
            ),
        )

    result = _adapter(handler).pay(_payment_request())

    assert result.outcome == "UNKNOWN"
    assert result.biller_reference == "AQ-TXN-000009"
    assert result.failure_message == "AquaCo reported the payment as pending."
    assert result.raw
    assert result.raw["Status"] == "PENDING"


def test_payment_rejected_status_raises_biller_rejected():
    def handler(request):
        return httpx.Response(
            200,
            text=_envelope(
                "<aqu:PayBillResponse>"
                "<aqu:TransactionNo>AQ-TXN-000010</aqu:TransactionNo>"
                "<aqu:Status>REJECTED</aqu:Status>"
                "<aqu:ErrorCode>AQUA-200</aqu:ErrorCode>"
                "<aqu:ErrorMessage>Already paid.</aqu:ErrorMessage>"
                "</aqu:PayBillResponse>"
            ),
        )

    with pytest.raises(BillerRejected) as exc_info:
        _adapter(handler).pay(_payment_request())

    assert exc_info.value.code == "AQUA-200"
    assert str(exc_info.value) == "Already paid."


@pytest.mark.parametrize("status", ["", "UNKNOWN", "WAITING"])
def test_payment_unknown_status_is_protocol_error(status):
    status_xml = f"<aqu:Status>{status}</aqu:Status>" if status else ""

    def handler(request):
        return httpx.Response(
            200,
            text=_envelope(
                "<aqu:PayBillResponse>"
                "<aqu:TransactionNo>AQ-TXN-000011</aqu:TransactionNo>"
                f"{status_xml}"
                "</aqu:PayBillResponse>"
            ),
        )

    with pytest.raises(BillerProtocolError):
        _adapter(handler).pay(_payment_request())


def test_namespace_agnostic_response_parsing():
    def handler(request):
        return httpx.Response(
            200,
            text=(
                '<env:Envelope xmlns:env="http://schemas.xmlsoap.org/soap/envelope/" '
                'xmlns:other="urn:example:different">'
                "<env:Body>"
                "<other:BillInquiryResponse>"
                "<other:BillNo>AQ-BILL-DIFF</other:BillNo>"
                "<other:AmountDue>42.00</other:AmountDue>"
                "</other:BillInquiryResponse>"
                "</env:Body>"
                "</env:Envelope>"
            ),
        )

    result = _adapter(handler).inquire(_inquiry_request())

    assert result.bill_amount == Decimal("42.00")
    assert result.biller_reference == "AQ-BILL-DIFF"


def test_query_status_outcomes():
    def status_handler(status, *, error_code=None, message=None):
        def handler(request):
            assert request.url.path == "/soap"
            assert (
                request.headers["SOAPAction"]
                == "urn:paylink:aquaco:v1#GetPaymentStatus"
            )
            root = ET.fromstring(request.content)
            values = {
                _local_name(element.tag): (element.text or "")
                for element in root.iter()
                if len(element) == 0
            }
            assert values["PaymentRef"] == "PL-1"
            extra = ""
            if error_code:
                extra += f"<aqu:ErrorCode>{error_code}</aqu:ErrorCode>"
            if message:
                extra += f"<aqu:ErrorMessage>{message}</aqu:ErrorMessage>"
            return httpx.Response(
                200,
                text=_envelope(
                    "<aqu:GetPaymentStatusResponse>"
                    "<aqu:TransactionNo>AQ-TXN-000001</aqu:TransactionNo>"
                    f"<aqu:Status>{status}</aqu:Status>"
                    f"{extra}"
                    "</aqu:GetPaymentStatusResponse>"
                ),
            )

        return handler

    completed = _adapter(status_handler("PAID")).query_status("PL-1")
    assert completed.outcome == "COMPLETED"
    assert completed.biller_reference == "AQ-TXN-000001"

    pending = _adapter(status_handler("PENDING")).query_status("PL-1")
    assert pending.outcome == "PENDING"
    assert pending.biller_reference == "AQ-TXN-000001"

    failed = _adapter(
        status_handler(
            "REJECTED",
            error_code="AQUA-200",
            message="Already paid.",
        )
    ).query_status("PL-1")
    assert failed.outcome == "FAILED"
    assert failed.biller_reference == "AQ-TXN-000001"
    assert failed.failure_code == "AQUA-200"
    assert failed.failure_message == "Already paid."


def test_query_status_unknown_reference_fault_returns_failed():
    fault = _envelope(
        "<soap:Fault>"
        "<faultcode>soap:Client</faultcode>"
        "<faultstring>Unknown payment reference.</faultstring>"
        "<detail>"
        "<aqu:AquaError>"
        "<aqu:Code>AQUA-300</aqu:Code>"
        "<aqu:Message>Unknown payment reference.</aqu:Message>"
        "</aqu:AquaError>"
        "</detail>"
        "</soap:Fault>"
    )

    def handler(request):
        return httpx.Response(200, text=fault)

    result = _adapter(handler).query_status("PL-MISSING")

    assert result.outcome == "FAILED"
    assert result.failure_code == "BILLER_NOT_FOUND"
    assert result.failure_message == "Unknown payment reference."


def test_query_status_other_fault_is_protocol_error():
    fault = _envelope(
        "<soap:Fault>"
        "<faultcode>soap:Server</faultcode>"
        "<faultstring>Unexpected failure.</faultstring>"
        "<detail>"
        "<aqu:AquaError>"
        "<aqu:Code>AQUA-500</aqu:Code>"
        "<aqu:Message>Unexpected failure.</aqu:Message>"
        "</aqu:AquaError>"
        "</detail>"
        "</soap:Fault>"
    )

    def handler(request):
        return httpx.Response(200, text=fault)

    with pytest.raises(BillerProtocolError):
        _adapter(handler).query_status("PL-1")


@pytest.mark.parametrize("status", ["", "UNKNOWN", "WAITING"])
def test_query_status_unknown_or_missing_status_is_protocol_error(status):
    status_xml = f"<aqu:Status>{status}</aqu:Status>" if status else ""

    def handler(request):
        return httpx.Response(
            200,
            text=_envelope(
                "<aqu:GetPaymentStatusResponse>"
                "<aqu:TransactionNo>AQ-TXN-000001</aqu:TransactionNo>"
                f"{status_xml}"
                "</aqu:GetPaymentStatusResponse>"
            ),
        )

    with pytest.raises(BillerProtocolError):
        _adapter(handler).query_status("PL-1")
