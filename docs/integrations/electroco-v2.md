# ElectroCo API v2 — Mock Contract and Change Boundary

## Scope

The assignment states only that v2 renames fields, expresses money in piasters and signs every request. It does not supply literal field names or a signature algorithm. This repository defines the following **mock contract** to make the change testable and deterministic. It must not be represented as an official vendor specification.

## Request contract

All endpoints use JSON and `X-API-Version: 2`. Every request, including GET status queries, carries:

- `X-ElectroCo-Timestamp`: Unix seconds, accepted within a five-minute window.
- `X-ElectroCo-Signature`: `sha256=<hex HMAC>`.

The HMAC-SHA256 key is `PAYLINK_ELECTROCO_SIGNING_SECRET`. The signed canonical bytes are UTF-8 method, path, timestamp and exact request body, joined by newline bytes. GET requests sign an empty body.

| Operation | Endpoint | v2 fields |
|---|---|---|
| Inquiry | `POST /v2/inquiries` | `service_id`, `meter_id` |
| Payment | `POST /v2/payments` | `service_id`, `client_reference`, `invoice_reference`, `amount_piasters` (integer), `meter_id` |
| Status | `GET /v2/payments/{client_reference}` | signed path; no body |

Inquiry response contains `invoice_reference` and `amount_piasters`. Payment/status response uses `payment_status` and `provider_reference`.

## Money conversion

PayLink stores EGP as `Decimal`. The adapter multiplies by 100 and requires an exact integer number of piasters. It never uses float. Responses are converted from integer piasters to a two-decimal `Decimal`.

## Change boundary

The v2 mapping and signing are implemented in `app/integrations/billers/electroco.py`; URL/secret configuration is in `app/integrations/billers/config.py`; the v2 mock is `mocks/electroco_v2.py`; adapter/mock tests are `tests/test_biller_adapter.py` and `tests/test_electroco_v2.py`. Core payment, wallet, fee and ledger models continue to use EGP Decimal and do not know the piaster wire representation.

## Local run

Compose starts `electroco-v2-mock` on port 9001 and configures the API adapter to use it. Change the development secret in `.env` consistently for both API and mock.
