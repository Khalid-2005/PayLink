import hashlib
import hmac
import json
import os
import time
from fastapi import FastAPI, HTTPException, Request

SECRET = os.getenv("ELECTROCO_V2_SIGNING_SECRET", "local-electroco-v2-secret-change-me").encode()
app = FastAPI(title="ElectroCo API v2 Mock", version="2.0.0")
_invoices: dict[str, dict] = {}
_payments: dict[str, dict] = {}


def _verify(method: str, path: str, timestamp: str | None, signature: str | None, body: bytes) -> None:
    if not timestamp or not signature:
        raise HTTPException(status_code=401, detail="Missing request signature")
    try:
        if abs(int(time.time()) - int(timestamp)) > 300:
            raise HTTPException(status_code=401, detail="Expired request signature")
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Invalid request timestamp") from exc
    canonical = b"\n".join([method.upper().encode(), path.encode(), timestamp.encode(), body])
    expected = "sha256=" + hmac.new(SECRET, canonical, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=401, detail="Invalid request signature")


async def _signed_body(request: Request) -> bytes:
    body = await request.body()
    _verify(
        request.method,
        request.url.path,
        request.headers.get("X-ElectroCo-Timestamp"),
        request.headers.get("X-ElectroCo-Signature"),
        body,
    )
    if request.headers.get("X-API-Version") != "2":
        raise HTTPException(status_code=400, detail="X-API-Version must be 2")
    return body


@app.post("/v2/inquiries")
async def inquiry(request: Request):
    payload = json.loads(await _signed_body(request))
    if not payload.get("service_id") or not payload.get("meter_id"):
        raise HTTPException(status_code=422, detail="service_id and meter_id are required")
    invoice = "INV-" + hashlib.sha256(payload["meter_id"].encode()).hexdigest()[:12].upper()
    row = {"invoice_reference": invoice, "amount_piasters": 12550, "meter_id": payload["meter_id"]}
    _invoices[invoice] = row
    return row


@app.post("/v2/payments")
async def pay(request: Request):
    payload = json.loads(await _signed_body(request))
    required = ("service_id", "client_reference", "invoice_reference", "amount_piasters", "meter_id")
    if any(key not in payload for key in required):
        raise HTTPException(status_code=422, detail="Missing v2 payment fields")
    if not isinstance(payload["amount_piasters"], int) or payload["amount_piasters"] <= 0:
        raise HTTPException(status_code=422, detail="amount_piasters must be a positive integer")
    payment = {"payment_status": "PAID", "provider_reference": "ECP-" + payload["client_reference"], "amount_piasters": payload["amount_piasters"]}
    _payments[payload["client_reference"]] = payment
    return payment


@app.get("/v2/payments/{client_reference}")
async def status(client_reference: str, request: Request):
    await _signed_body(request)
    payment = _payments.get(client_reference)
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")
    return payment


@app.get("/health")
def health():
    return {"status": "ok", "service": "ElectroCo v2 Mock"}
