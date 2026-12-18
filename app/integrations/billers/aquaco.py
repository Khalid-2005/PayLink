import xml.etree.ElementTree as ET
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

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
AQUA_NS = "urn:paylink:aquaco:v1"
SOAP_ACTION_PREFIX = "urn:paylink:aquaco:v1#"
SOAP_CONTENT_TYPE = "text/xml; charset=utf-8"

ET.register_namespace("soap", SOAP_NS)
ET.register_namespace("aqu", AQUA_NS)


def _local_name(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        tag = tag.rsplit("}", 1)[-1]
    if ":" in tag:
        tag = tag.rsplit(":", 1)[-1]
    return tag


def _element_text(element: ET.Element) -> str:
    return (element.text or "").strip()


def _build_request_xml(
    operation: str,
    fields: list[tuple[str, str]],
) -> str:
    root = ET.Element(f"{{{SOAP_NS}}}Envelope")
    body = ET.SubElement(root, f"{{{SOAP_NS}}}Body")
    operation_element = ET.SubElement(body, f"{{{AQUA_NS}}}{operation}")
    for name, value in fields:
        child = ET.SubElement(operation_element, f"{{{AQUA_NS}}}{name}")
        child.text = str(value)
    return ET.tostring(root, encoding="unicode")


class AquaCoAdapter(BillerAdapter):
    """AquaCo SOAP/XML adapter."""

    def __init__(
        self,
        base_url: str,
        timeout: float = 10.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url
        self.timeout = timeout
        self._client = client

    def _post_soap(
        self,
        operation: str,
        fields: list[tuple[str, str]],
    ) -> httpx.Response:
        xml_payload = _build_request_xml(operation, fields)
        headers = {
            "Content-Type": SOAP_CONTENT_TYPE,
            "SOAPAction": f"{SOAP_ACTION_PREFIX}{operation}",
        }
        content = xml_payload.encode("utf-8")

        try:
            if self._client is not None:
                return self._client.post(
                    "/soap",
                    content=content,
                    headers=headers,
                )

            with httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout,
            ) as client:
                return client.post(
                    "/soap",
                    content=content,
                    headers=headers,
                )
        except httpx.TimeoutException as exc:
            raise BillerTimeout("AquaCo did not respond within the timeout.") from exc
        except httpx.RequestError as exc:
            raise BillerUnavailable("AquaCo could not be reached.") from exc

    @staticmethod
    def _parse_xml(response: httpx.Response) -> ET.Element:
        text = response.text
        upper_text = text.upper()
        if "<!DOCTYPE" in upper_text or "<!ENTITY" in upper_text:
            raise BillerProtocolError("AquaCo returned a disallowed XML payload.")
        try:
            return ET.fromstring(text)
        except (ET.ParseError, ValueError) as exc:
            raise BillerProtocolError("AquaCo returned malformed XML.") from exc

    @classmethod
    def _try_extract_fault(
        cls,
        response: httpx.Response,
    ) -> tuple[str, str] | None:
        try:
            root = cls._parse_xml(response)
        except BillerProtocolError:
            return None
        return cls._extract_fault(root)

    @staticmethod
    def _extract_fault(root: ET.Element) -> tuple[str, str] | None:
        fault = None
        for element in root.iter():
            if _local_name(element.tag) == "Fault":
                fault = element
                break

        if fault is None:
            return None

        structured_code = ""
        structured_message = ""

        aqua_error = None
        for element in fault.iter():
            if _local_name(element.tag) == "AquaError":
                aqua_error = element
                break

        if aqua_error is not None:
            for element in aqua_error.iter():
                if element is aqua_error:
                    continue
                name = _local_name(element.tag)
                if name == "Code" and not structured_code:
                    structured_code = _element_text(element)
                elif name == "Message" and not structured_message:
                    structured_message = _element_text(element)

        fallback_code = ""
        fallback_message = ""
        if not structured_code or not structured_message:
            for element in fault.iter():
                name = _local_name(element.tag)
                if name == "faultcode" and not fallback_code:
                    fallback_code = _element_text(element)
                elif name == "faultstring" and not fallback_message:
                    fallback_message = _element_text(element)

        code = structured_code or fallback_code or "AQUA_FAULT"
        message = (
            structured_message or fallback_message or "AquaCo returned a SOAP fault."
        )
        return code, message

    @staticmethod
    def _extract_fields(root: ET.Element) -> dict[str, str]:
        fields: dict[str, str] = {}
        for element in root.iter():
            if len(element) > 0:
                continue
            name = _local_name(element.tag)
            if not name or name in {"Envelope", "Body", "Header"}:
                continue
            fields[name] = _element_text(element)
        return fields

    def _request_root(
        self,
        operation: str,
        fields: list[tuple[str, str]],
    ) -> ET.Element:
        response = self._post_soap(operation, fields)

        if response.status_code >= 500:
            raise BillerUnavailable("AquaCo is currently unavailable.")

        if response.status_code >= 400:
            fault = self._try_extract_fault(response)
            if fault is not None:
                code, message = fault
                raise BillerValidationError(message, code=code)
            raise BillerValidationError(
                "AquaCo rejected the request.",
                code="BILLER_VALIDATION_ERROR",
            )

        return self._parse_xml(response)

    def inquire(
        self,
        request: BillerInquiryRequest,
    ) -> BillerInquiryResult:
        meter_number = request.input_values.get("meter_number")
        if meter_number is None or str(meter_number).strip() == "":
            raise BillerValidationError(
                "AquaCo requires meter_number.",
                code="AQUA-101",
            )

        root = self._request_root(
            "BillInquiry",
            [
                ("ServiceCode", request.service_code),
                ("MeterNo", str(meter_number)),
            ],
        )

        fault = self._extract_fault(root)
        if fault is not None:
            code, message = fault
            raise BillerValidationError(message, code=code)

        fields = self._extract_fields(root)
        amount_text = fields.get("AmountDue")
        if not amount_text:
            raise BillerProtocolError("AquaCo did not return a valid bill amount.")

        try:
            bill_amount = Decimal(str(amount_text))
        except (InvalidOperation, ValueError) as exc:
            raise BillerProtocolError(
                "AquaCo did not return a valid bill amount."
            ) from exc

        if not bill_amount.is_finite() or bill_amount <= 0:
            raise BillerProtocolError("AquaCo returned an invalid bill amount.")

        biller_reference = fields.get("BillNo")
        if not biller_reference:
            raise BillerProtocolError("AquaCo did not return a bill reference.")

        return BillerInquiryResult(
            bill_amount=bill_amount,
            biller_reference=biller_reference,
            raw=fields,
        )

    def pay(self, request: BillerPaymentRequest) -> BillerPaymentResult:
        biller_reference = request.biller_reference
        if biller_reference is None or str(biller_reference).strip() == "":
            raise BillerValidationError(
                "AquaCo requires a bill reference.",
                code="AQUA-101",
            )

        meter_number = request.input_values.get("meter_number", "")
        if meter_number is None:
            meter_number = ""

        root = self._request_root(
            "PayBill",
            [
                ("PaymentRef", request.payment_reference),
                ("BillNo", str(biller_reference)),
                ("PaidAmount", format(request.amount, "f")),
                ("MeterNo", str(meter_number)),
                ("ServiceCode", request.service_code),
            ],
        )

        fault = self._extract_fault(root)
        if fault is not None:
            code, message = fault
            if code == "AQUA-101":
                raise BillerValidationError(message, code=code)
            raise BillerRejected(message, code=code)

        fields = self._extract_fields(root)
        status = (fields.get("Status") or "").upper()
        transaction_no = fields.get("TransactionNo") or None

        if status == "PAID":
            return BillerPaymentResult(
                outcome="COMPLETED",
                biller_reference=transaction_no,
                raw=fields,
            )

        if status == "PENDING":
            return BillerPaymentResult(
                outcome="UNKNOWN",
                biller_reference=transaction_no,
                failure_message=("AquaCo reported the payment as pending."),
                raw=fields,
            )

        if status in {"REJECTED", "FAILED"}:
            message = (
                fields.get("ErrorMessage")
                or fields.get("Message")
                or "AquaCo reported the payment failed."
            )
            code = fields.get("ErrorCode") or fields.get("Code") or "BILLER_REJECTED"
            raise BillerRejected(str(message), code=str(code))

        raise BillerProtocolError(
            f"AquaCo returned an unknown payment status: {status!r}."
        )

    def query_status(self, reference: str) -> BillerStatusResult:
        root = self._request_root(
            "GetPaymentStatus",
            [("PaymentRef", reference)],
        )

        fault = self._extract_fault(root)
        if fault is not None:
            code, message = fault
            if code == "AQUA-300":
                return BillerStatusResult(
                    outcome="FAILED",
                    failure_code="BILLER_NOT_FOUND",
                    failure_message=message,
                )
            raise BillerProtocolError(f"AquaCo status query failed: {message}")

        fields = self._extract_fields(root)
        status = (fields.get("Status") or "").upper()
        transaction_no = fields.get("TransactionNo") or None

        if status == "PAID":
            return BillerStatusResult(
                outcome="COMPLETED",
                biller_reference=transaction_no,
            )

        if status == "PENDING":
            return BillerStatusResult(
                outcome="PENDING",
                biller_reference=transaction_no,
            )

        if status in {"REJECTED", "FAILED"}:
            failure_code = fields.get("ErrorCode") or "BILLER_REJECTED"
            failure_message = (
                fields.get("ErrorMessage") or "AquaCo reported the payment failed."
            )
            return BillerStatusResult(
                outcome="FAILED",
                biller_reference=transaction_no,
                failure_code=str(failure_code),
                failure_message=str(failure_message),
            )

        raise BillerProtocolError(
            f"AquaCo returned an unknown payment status: {status!r}."
        )
