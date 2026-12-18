import asyncio
import os

from fastapi import FastAPI, HTTPException, Request, Response

from mocks.aquaco.protocol import (
    SoapRequest,
    SoapRequestError,
    build_fault_envelope,
    build_response_envelope,
    parse_soap_request,
)
from mocks.aquaco.state import AquaCoFault, AquaCoState

DEFAULT_DELAY_SECONDS = 0.5
SOAP_MEDIA_TYPE = "text/xml; charset=utf-8"


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _is_down_request(request: SoapRequest) -> bool:
    return request.fields.get("MeterNo", "").strip() == AquaCoState.DOWN_METER


def _is_slow_request(request: SoapRequest) -> bool:
    meter = request.fields.get("MeterNo", "").strip()
    bill_no = request.fields.get("BillNo", "").strip()
    return meter == AquaCoState.SLOW_METER or bill_no == AquaCoState.SLOW_BILL_NO


def create_app(
    state: AquaCoState | None = None,
    delay_seconds: float | None = None,
    pending_checks: int | None = None,
    slow_seconds: float | None = None,
) -> FastAPI:
    aquaco_state = (
        state
        if state is not None
        else AquaCoState(
            pending_checks=pending_checks,
            slow_seconds=slow_seconds,
        )
    )
    configured_delay = (
        delay_seconds
        if delay_seconds is not None
        else _env_float(
            "AQUACO_MOCK_DELAY_SECONDS",
            DEFAULT_DELAY_SECONDS,
        )
    )
    response_delay = max(0.0, configured_delay)

    app = FastAPI(title="AquaCo Mock SOAP Server")
    app.state.aquaco_state = aquaco_state

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "AquaCo Mock"}

    @app.post("/_mock/reset")
    async def reset_state() -> dict[str, str]:
        aquaco_state.reset()
        return {"status": "ok"}

    @app.post("/_mock/bills")
    async def seed_bill(request: Request) -> dict[str, str]:
        try:
            payload = await request.json()
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Invalid JSON payload.",
            ) from exc

        if not isinstance(payload, dict):
            raise HTTPException(
                status_code=400,
                detail="Bill payload must be a JSON object.",
            )

        try:
            meter_number = payload["meter_number"]
            service_code = payload["service_code"]
            bill_no = payload["bill_no"]
            amount_due = payload["amount_due"]
            customer_name = payload.get("customer_name", "AquaCo Customer")
            pending_checks = payload.get("pending_checks", 0)
            aquaco_state.seed_bill(
                meter_number=meter_number,
                service_code=service_code,
                bill_no=bill_no,
                amount_due=amount_due,
                customer_name=customer_name,
                pending_checks=pending_checks,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Missing required field: {exc.args[0]}.",
            ) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {"status": "ok", "bill_no": str(bill_no).strip()}

    @app.post("/soap")
    async def soap_endpoint(request: Request) -> Response:
        body = await request.body()
        soap_action = request.headers.get("SOAPAction")

        try:
            parsed = parse_soap_request(body, soap_action)
        except SoapRequestError as exc:
            fault_xml = build_fault_envelope("AQUA-101", str(exc))
            return Response(
                content=fault_xml,
                status_code=400,
                media_type=SOAP_MEDIA_TYPE,
            )

        if _is_down_request(parsed):
            return Response(
                content="AquaCo mock service unavailable.",
                status_code=503,
                media_type="text/plain; charset=utf-8",
            )

        total_delay = response_delay
        if _is_slow_request(parsed):
            total_delay += aquaco_state.slow_seconds
        if total_delay > 0:
            await asyncio.sleep(total_delay)

        fields = parsed.fields
        try:
            if parsed.operation == "BillInquiry":
                bill = aquaco_state.inquiry(
                    service_code=fields.get("ServiceCode", ""),
                    meter_number=fields.get("MeterNo", ""),
                )
                xml_body = build_response_envelope(
                    "BillInquiryResponse",
                    [
                        ("BillNo", bill["bill_no"]),
                        ("AmountDue", bill["amount_due"]),
                        ("CustomerName", bill["customer_name"]),
                        ("DueDate", bill["due_date"]),
                    ],
                )
            elif parsed.operation == "PayBill":
                result = aquaco_state.pay(
                    payment_ref=fields.get("PaymentRef", ""),
                    bill_no=fields.get("BillNo", ""),
                    paid_amount=fields.get("PaidAmount", ""),
                    meter_no=fields.get("MeterNo", ""),
                    service_code=fields.get("ServiceCode", ""),
                )
                xml_body = build_response_envelope(
                    "PayBillResponse",
                    [
                        ("TransactionNo", result["transaction_no"]),
                        ("Status", result["status"]),
                    ],
                )
            else:
                result = aquaco_state.status(
                    fields.get("PaymentRef", ""),
                )
                xml_body = build_response_envelope(
                    "GetPaymentStatusResponse",
                    [
                        ("TransactionNo", result["transaction_no"]),
                        ("Status", result["status"]),
                    ],
                )
        except AquaCoFault as exc:
            xml_body = build_fault_envelope(exc.code, exc.message)

        return Response(
            content=xml_body,
            status_code=200,
            media_type=SOAP_MEDIA_TYPE,
        )

    return app


app = create_app()
