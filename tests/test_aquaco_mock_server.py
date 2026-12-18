import time
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from mocks.aquaco.app import create_app
from mocks.aquaco.state import AquaCoState

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
AQUA_NS = "urn:paylink:aquaco:v1"


def _soap_xml(operation: str, fields: dict[str, str]) -> str:
    ET.register_namespace("soap", SOAP_NS)
    ET.register_namespace("aqu", AQUA_NS)
    root = ET.Element(f"{{{SOAP_NS}}}Envelope")
    body = ET.SubElement(root, f"{{{SOAP_NS}}}Body")
    operation_element = ET.SubElement(
        body,
        f"{{{AQUA_NS}}}{operation}",
    )
    for name, value in fields.items():
        child = ET.SubElement(operation_element, f"{{{AQUA_NS}}}{name}")
        child.text = str(value)
    return ET.tostring(root, encoding="unicode")


def _local_name(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _response_values(response) -> dict[str, str]:
    root = ET.fromstring(response.text)
    values: dict[str, str] = {}
    for element in root.iter():
        if len(element) == 0:
            values[_local_name(element.tag)] = (element.text or "").strip()
    return values


def _has_soap_fault(response) -> bool:
    root = ET.fromstring(response.text)
    return any(
        _local_name(element.tag) == "Fault"
        for element in root.iter()
    )


def _post_soap(
    client: TestClient,
    operation: str,
    fields: dict[str, str] | None = None,
    *,
    include_action: bool = True,
    raw_body: str | None = None,
):
    headers = {"Content-Type": "text/xml; charset=utf-8"}
    if include_action:
        headers["SOAPAction"] = f"urn:paylink:aquaco:v1#{operation}"
    content = (
        raw_body
        if raw_body is not None
        else _soap_xml(operation, fields or {})
    )
    return client.post("/soap", content=content, headers=headers)


def _inquiry_fields(meter: str = "AQ-1001") -> dict[str, str]:
    return {"ServiceCode": "WATER", "MeterNo": meter}


def _pay_fields(
    *,
    payment_ref: str = "PL-1",
    bill_no: str = "AQ-BILL-1001",
    paid_amount: str = "125.50",
    meter_no: str = "AQ-1001",
    service_code: str = "WATER",
) -> dict[str, str]:
    return {
        "PaymentRef": payment_ref,
        "BillNo": bill_no,
        "PaidAmount": paid_amount,
        "MeterNo": meter_no,
        "ServiceCode": service_code,
    }


@pytest.fixture
def client():
    app = create_app(state=AquaCoState(), delay_seconds=0)
    with TestClient(app) as test_client:
        yield test_client


def test_health(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "AquaCo Mock"}


def test_bill_inquiry_returns_bill(client):
    response = _post_soap(client, "BillInquiry", _inquiry_fields())

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/xml")
    assert "charset=utf-8" in response.headers["content-type"]
    values = _response_values(response)
    assert values["BillNo"] == "AQ-BILL-1001"
    assert values["AmountDue"] == "125.50"
    assert values["CustomerName"] == "AquaCo Customer"
    assert "DueDate" in values
    assert not _has_soap_fault(response)


def test_bill_inquiry_without_soap_action_uses_body_operation(client):
    response = _post_soap(
        client,
        "BillInquiry",
        _inquiry_fields("AQ-2002"),
        include_action=False,
    )

    assert response.status_code == 200
    values = _response_values(response)
    assert values["BillNo"] == "AQ-BILL-2002"
    assert values["AmountDue"] == "250.00"


def test_unknown_meter_inquiry_returns_http_200_fault(client):
    response = _post_soap(client, "BillInquiry", _inquiry_fields("AQ-9999"))

    assert response.status_code == 200
    values = _response_values(response)
    assert values["Code"] == "AQUA-100"
    assert values["Message"] == "Unknown water meter."
    assert values["faultcode"] == "soap:Client"
    assert _has_soap_fault(response)
    root = ET.fromstring(response.text)
    assert any(
        _local_name(element.tag) == "Fault"
        and element.tag == f"{{{SOAP_NS}}}Fault"
        for element in root.iter()
    )


def test_malformed_xml_returns_http_400_fault(client):
    response = _post_soap(
        client,
        "BillInquiry",
        raw_body="<soap:Envelope><broken>",
    )

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("text/xml")
    values = _response_values(response)
    assert values["Code"] == "AQUA-101"


def test_unknown_operation_returns_http_400_fault(client):
    response = _post_soap(
        client,
        "MysteryOperation",
        {"Anything": "value"},
    )

    assert response.status_code == 400
    values = _response_values(response)
    assert values["Code"] == "AQUA-101"


def test_empty_service_code_returns_invalid_request_fault(client):
    response = _post_soap(
        client,
        "BillInquiry",
        {"ServiceCode": "   ", "MeterNo": "AQ-1001"},
    )

    assert response.status_code == 200
    values = _response_values(response)
    assert values["Code"] == "AQUA-101"


def test_payment_success_and_idempotent_replay(client):
    first = _post_soap(client, "PayBill", _pay_fields())
    assert first.status_code == 200
    first_values = _response_values(first)
    assert first_values["Status"] == "PAID"
    assert first_values["TransactionNo"]

    replay = _post_soap(client, "PayBill", _pay_fields())
    assert replay.status_code == 200
    replay_values = _response_values(replay)
    assert replay_values["Status"] == "PAID"
    assert replay_values["TransactionNo"] == first_values["TransactionNo"]


def test_overpayment_rejected_and_bill_remains_unpaid(client):
    overpayment = _post_soap(
        client,
        "PayBill",
        _pay_fields(
            payment_ref="PL-OVER",
            bill_no="AQ-BILL-2002",
            paid_amount="300.00",
            meter_no="AQ-2002",
        ),
    )
    assert overpayment.status_code == 200
    assert _response_values(overpayment)["Code"] == "AQUA-201"

    exact = _post_soap(
        client,
        "PayBill",
        _pay_fields(
            payment_ref="PL-EXACT",
            bill_no="AQ-BILL-2002",
            paid_amount="250.00",
            meter_no="AQ-2002",
        ),
    )
    assert exact.status_code == 200
    assert _response_values(exact)["Status"] == "PAID"


def test_underpayment_rejected_and_bill_remains_unpaid(client):
    underpayment = _post_soap(
        client,
        "PayBill",
        _pay_fields(paid_amount="100.00"),
    )
    assert underpayment.status_code == 200
    assert _response_values(underpayment)["Code"] == "AQUA-203"

    exact = _post_soap(
        client,
        "PayBill",
        _pay_fields(payment_ref="PL-EXACT"),
    )
    assert exact.status_code == 200
    assert _response_values(exact)["Status"] == "PAID"


def test_payment_reference_conflict(client):
    first = _post_soap(client, "PayBill", _pay_fields(payment_ref="PL-DUP"))
    assert _response_values(first)["Status"] == "PAID"

    different_bill = _post_soap(
        client,
        "PayBill",
        _pay_fields(
            payment_ref="PL-DUP",
            bill_no="AQ-BILL-2002",
            paid_amount="250.00",
            meter_no="AQ-2002",
        ),
    )
    assert different_bill.status_code == 200
    assert _response_values(different_bill)["Code"] == "AQUA-204"

    different_amount = _post_soap(
        client,
        "PayBill",
        _pay_fields(
            payment_ref="PL-DUP",
            bill_no="AQ-BILL-1001",
            paid_amount="100.00",
        ),
    )
    assert different_amount.status_code == 200
    assert _response_values(different_amount)["Code"] == "AQUA-204"


def test_payment_for_unknown_bill_returns_aqua_202(client):
    response = _post_soap(
        client,
        "PayBill",
        _pay_fields(
            payment_ref="PL-MISSING",
            bill_no="AQ-BILL-MISSING",
        ),
    )

    assert response.status_code == 200
    assert _response_values(response)["Code"] == "AQUA-202"


def test_already_paid_bill_returns_aqua_200(client):
    first = _post_soap(client, "PayBill", _pay_fields(payment_ref="PL-1"))
    assert _response_values(first)["Status"] == "PAID"

    second = _post_soap(client, "PayBill", _pay_fields(payment_ref="PL-2"))
    assert second.status_code == 200
    assert _response_values(second)["Code"] == "AQUA-200"


def test_pending_flow_polls_until_paid(client):
    payment = _post_soap(
        client,
        "PayBill",
        _pay_fields(
            payment_ref="PL-PENDING",
            bill_no="AQ-BILL-PENDING",
            paid_amount="100.00",
            meter_no="AQ-PENDING",
        ),
    )
    assert payment.status_code == 200
    payment_values = _response_values(payment)
    assert payment_values["Status"] == "PENDING"
    transaction_no = payment_values["TransactionNo"]

    first_status = _post_soap(
        client,
        "GetPaymentStatus",
        {"PaymentRef": "PL-PENDING"},
    )
    first_values = _response_values(first_status)
    assert first_values["Status"] == "PENDING"
    assert first_values["TransactionNo"] == transaction_no

    second_status = _post_soap(
        client,
        "GetPaymentStatus",
        {"PaymentRef": "PL-PENDING"},
    )
    second_values = _response_values(second_status)
    assert second_values["Status"] == "PAID"
    assert second_values["TransactionNo"] == transaction_no

    another_payment = _post_soap(
        client,
        "PayBill",
        _pay_fields(
            payment_ref="PL-PENDING-2",
            bill_no="AQ-BILL-PENDING",
            paid_amount="100.00",
            meter_no="AQ-PENDING",
        ),
    )
    assert _response_values(another_payment)["Code"] == "AQUA-200"


def test_unknown_payment_status_reference_returns_aqua_300(client):
    response = _post_soap(
        client,
        "GetPaymentStatus",
        {"PaymentRef": "PL-DOES-NOT-EXIST"},
    )

    assert response.status_code == 200
    assert _response_values(response)["Code"] == "AQUA-300"


def test_down_meter_returns_http_503(client):
    response = _post_soap(client, "BillInquiry", _inquiry_fields("AQ-DOWN"))

    assert response.status_code == 503
    assert "Fault" not in response.text


def test_slow_meter_uses_configured_slow_delay():
    app = create_app(
        state=AquaCoState(pending_checks=1, slow_seconds=0.05),
        delay_seconds=0,
    )
    with TestClient(app) as slow_client:
        started = time.monotonic()
        response = _post_soap(
            slow_client,
            "BillInquiry",
            _inquiry_fields("AQ-SLOW"),
        )
        elapsed = time.monotonic() - started

    assert response.status_code == 200
    assert _response_values(response)["BillNo"] == "AQ-BILL-SLOW"
    assert _response_values(response)["AmountDue"] == "75.00"
    assert elapsed >= 0.04


def test_seed_bill_and_pending_checks_override(client):
    seed_response = client.post(
        "/_mock/bills",
        json={
            "meter_number": "AQ-SEEDED",
            "service_code": "WATER",
            "bill_no": "AQ-BILL-SEEDED",
            "amount_due": "42.50",
            "customer_name": "Seeded Customer",
            "pending_checks": 2,
        },
    )
    assert seed_response.status_code == 200

    inquiry = _post_soap(client, "BillInquiry", _inquiry_fields("AQ-SEEDED"))
    inquiry_values = _response_values(inquiry)
    assert inquiry_values["BillNo"] == "AQ-BILL-SEEDED"
    assert inquiry_values["AmountDue"] == "42.50"
    assert inquiry_values["CustomerName"] == "Seeded Customer"

    payment = _post_soap(
        client,
        "PayBill",
        _pay_fields(
            payment_ref="PL-SEEDED",
            bill_no="AQ-BILL-SEEDED",
            paid_amount="42.50",
            meter_no="AQ-SEEDED",
        ),
    )
    assert _response_values(payment)["Status"] == "PENDING"

    statuses = [
        _response_values(
            _post_soap(
                client,
                "GetPaymentStatus",
                {"PaymentRef": "PL-SEEDED"},
            )
        )["Status"]
        for _ in range(3)
    ]
    assert statuses == ["PENDING", "PENDING", "PAID"]


def test_reset_clears_state_and_apps_are_isolated(client):
    first = _post_soap(client, "PayBill", _pay_fields())
    assert _response_values(first)["Status"] == "PAID"

    second_app = create_app(state=AquaCoState(), delay_seconds=0)
    with TestClient(second_app) as second_client:
        isolated = _post_soap(
            second_client,
            "PayBill",
            _pay_fields(payment_ref="PL-OTHER-APP"),
        )
        assert _response_values(isolated)["Status"] == "PAID"

    reset_response = client.post("/_mock/reset")
    assert reset_response.status_code == 200

    after_reset = _post_soap(
        client,
        "PayBill",
        _pay_fields(payment_ref="PL-AFTER-RESET"),
    )
    assert _response_values(after_reset)["Status"] == "PAID"


def test_fixture_payment_state_does_not_leak_between_tests(client):
    response = _post_soap(
        client,
        "PayBill",
        _pay_fields(payment_ref="PL-FRESH-FIXTURE"),
    )

    assert response.status_code == 200
    assert _response_values(response)["Status"] == "PAID"


def test_soap_delay_is_applied_using_async_sleep():
    app = create_app(
        state=AquaCoState(pending_checks=1, slow_seconds=0),
        delay_seconds=0.05,
    )
    with TestClient(app) as delayed_client:
        started = time.monotonic()
        response = _post_soap(
            delayed_client,
            "BillInquiry",
            _inquiry_fields("AQ-1001"),
        )
        elapsed = time.monotonic() - started

    assert response.status_code == 200
    assert _response_values(response)["BillNo"] == "AQ-BILL-1001"
    assert elapsed >= 0.04
