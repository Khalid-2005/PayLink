import xml.etree.ElementTree as ET
from dataclasses import dataclass

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
AQUA_NS = "urn:paylink:aquaco:v1"
SOAP_ACTION_PREFIX = "urn:paylink:aquaco:v1#"

SUPPORTED_OPERATIONS = {
    "BillInquiry",
    "PayBill",
    "GetPaymentStatus",
}

ET.register_namespace("soap", SOAP_NS)
ET.register_namespace("aqu", AQUA_NS)


class SoapRequestError(Exception):
    """Raised when an incoming SOAP request cannot be parsed or dispatched."""


@dataclass(frozen=True)
class SoapRequest:
    operation: str
    fields: dict[str, str]


def _local_name(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        tag = tag.rsplit("}", 1)[-1]
    if ":" in tag:
        tag = tag.rsplit(":", 1)[-1]
    return tag


def _envelope() -> tuple[ET.Element, ET.Element]:
    root = ET.Element(f"{{{SOAP_NS}}}Envelope")
    body = ET.SubElement(root, f"{{{SOAP_NS}}}Body")
    return root, body


def _serialize(root: ET.Element) -> str:
    return ET.tostring(root, encoding="unicode")


def build_response_envelope(
    response_name: str,
    fields: list[tuple[str, str]],
) -> str:
    root, body = _envelope()
    response = ET.SubElement(body, f"{{{AQUA_NS}}}{response_name}")
    for name, value in fields:
        element = ET.SubElement(response, f"{{{AQUA_NS}}}{name}")
        element.text = str(value)
    return _serialize(root)


def build_fault_envelope(code: str, message: str) -> str:
    root, body = _envelope()
    fault = ET.SubElement(body, f"{{{SOAP_NS}}}Fault")
    fault_code = ET.SubElement(fault, "faultcode")
    fault_code.text = "soap:Client"
    fault_string = ET.SubElement(fault, "faultstring")
    fault_string.text = str(message)
    detail = ET.SubElement(fault, "detail")
    aqua_error = ET.SubElement(detail, f"{{{AQUA_NS}}}AquaError")
    code_element = ET.SubElement(aqua_error, f"{{{AQUA_NS}}}Code")
    code_element.text = str(code)
    message_element = ET.SubElement(aqua_error, f"{{{AQUA_NS}}}Message")
    message_element.text = str(message)
    return _serialize(root)


def parse_soap_request(
    body: bytes | str,
    soap_action: str | None,
) -> SoapRequest:
    if isinstance(body, bytes):
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SoapRequestError("Malformed SOAP XML.") from exc
    else:
        text = body

    upper_text = text.upper()
    if "<!DOCTYPE" in upper_text or "<!ENTITY" in upper_text:
        raise SoapRequestError("Malformed SOAP XML.")

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise SoapRequestError("Malformed SOAP XML.") from exc

    soap_body = None
    for element in root.iter():
        if _local_name(element.tag) == "Body":
            soap_body = element
            break

    if soap_body is None:
        raise SoapRequestError("Malformed SOAP XML.")

    operation_element = next(iter(soap_body), None)
    if operation_element is None:
        raise SoapRequestError("Malformed SOAP XML.")

    body_operation = _local_name(operation_element.tag)

    operation = ""
    if soap_action is not None and soap_action.strip():
        action = soap_action.strip().strip('"').strip("'")
        if "#" in action:
            operation = action.rsplit("#", 1)[-1].strip()
        else:
            operation = action.strip()
    else:
        operation = body_operation

    if operation not in SUPPORTED_OPERATIONS:
        raise SoapRequestError(f"Unknown SOAP operation: {operation!r}.")

    fields: dict[str, str] = {}
    for child in operation_element:
        name = _local_name(child.tag)
        if name:
            fields[name] = (child.text or "").strip()

    return SoapRequest(operation=operation, fields=fields)
