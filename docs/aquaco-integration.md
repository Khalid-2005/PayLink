# AquaCo Integration

PayLink integrates AquaCo through a SOAP-style XML-over-HTTP mock server
(`mocks/aquaco/`) and the production adapter
(`app/integrations/billers/aquaco.py`). The adapter is registered under the
biller code `AQUACO` in `BillerGateway`.

## Important contract note

`GetPaymentStatus` is a **team-agreed mock contract for this project**, not a
claimed real-world AquaCo production endpoint. As noted in
[`Design/paylink_final/README_VALIDATION.md`](../Design/paylink_final/README_VALIDATION.md),
the requirements do not specify a real AquaCo status-query operation, so any
status inquiry must be supported by an agreed biller-specific mock contract.
For this project, `GetPaymentStatus` is that agreed mock operation and is used
by the existing `Unknown` payment 1/5/15-minute re-query worker.

## Mock server

Start the mock server locally from the repository root:

```bash
uvicorn mocks.aquaco.app:app --host 0.0.0.0 --port 9002
```

In Docker Compose, the `aquaco-mock` service runs on port `9002` and the API
receives `PAYLINK_AQUACO_BASE_URL=http://aquaco-mock:9002`.

Endpoints:

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Returns `{"status": "ok", "service": "AquaCo Mock"}` |
| `POST` | `/soap` | SOAP-style XML over HTTP |
| `POST` | `/_mock/reset` | Clears in-memory bills and payments back to fixtures |
| `POST` | `/_mock/bills` | Seeds/replaces a bill via JSON |

Seed bill JSON:

```json
{
  "meter_number": "AQ-SEEDED",
  "service_code": "WATER",
  "bill_no": "AQ-BILL-SEEDED",
  "amount_due": "42.50",
  "customer_name": "Seeded Customer",
  "pending_checks": 0
}
```

### Namespaces, headers, and SOAPAction

- SOAP envelope namespace:
  `http://schemas.xmlsoap.org/soap/envelope/` (prefix `soap`)
- AquaCo namespace: `urn:paylink:aquaco:v1` (prefix `aqu`)
- `Content-Type: text/xml; charset=utf-8` on requests and responses.
- `SOAPAction: urn:paylink:aquaco:v1#<Operation>` where `<Operation>` is
  `BillInquiry`, `PayBill`, or `GetPaymentStatus`.
- If `SOAPAction` is missing, the operation is resolved from the first child
  element of `<soap:Body>`.
- Business errors are returned as SOAP Faults with HTTP **200**. Malformed XML
  and unknown operations return a SOAP Fault with HTTP **400** and code
  `AQUA-101`. Infrastructure outages (for example `AQ-DOWN`) return HTTP
  **503** with a plain body and no SOAP Fault.

### BillInquiry

Request:

```xml
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:aqu="urn:paylink:aquaco:v1">
  <soap:Body>
    <aqu:BillInquiry>
      <aqu:ServiceCode>WATER</aqu:ServiceCode>
      <aqu:MeterNo>AQ-1001</aqu:MeterNo>
    </aqu:BillInquiry>
  </soap:Body>
</soap:Envelope>
```

Success response:

```xml
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:aqu="urn:paylink:aquaco:v1">
  <soap:Body>
    <aqu:BillInquiryResponse>
      <aqu:BillNo>AQ-BILL-1001</aqu:BillNo>
      <aqu:AmountDue>125.50</aqu:AmountDue>
      <aqu:CustomerName>AquaCo Customer</aqu:CustomerName>
      <aqu:DueDate>2026-12-31</aqu:DueDate>
    </aqu:BillInquiryResponse>
  </soap:Body>
</soap:Envelope>
```

### PayBill

Request fields: `PaymentRef`, `BillNo`, `PaidAmount`, `MeterNo`,
`ServiceCode`. Success response:

```xml
<aqu:PayBillResponse>
  <aqu:TransactionNo>AQ-TXN-000001</aqu:TransactionNo>
  <aqu:Status>PAID</aqu:Status>
</aqu:PayBillResponse>
```

`Status` is `PAID` or `PENDING`. Rejections are SOAP Faults. `PaidAmount` is
parsed as a finite `Decimal`; the adapter sends

```python
format(request.amount, "f")
```

so no float conversion is used. Payment references are idempotent: replaying
the same `PaymentRef`, `BillNo`, and `PaidAmount` returns the original stored
response and transaction number without changing state; reusing the reference
with a different bill or amount returns `AQUA-204`.

Example SOAP Fault:

```xml
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:aqu="urn:paylink:aquaco:v1">
  <soap:Body>
    <soap:Fault>
      <faultcode>soap:Client</faultcode>
      <faultstring>Unknown water meter.</faultstring>
      <detail>
        <aqu:AquaError>
          <aqu:Code>AQUA-100</aqu:Code>
          <aqu:Message>Unknown water meter.</aqu:Message>
        </aqu:AquaError>
      </detail>
    </soap:Fault>
  </soap:Body>
</soap:Envelope>
```

### GetPaymentStatus

Team-agreed mock contract. Request field: `PaymentRef`. Success response:

```xml
<aqu:GetPaymentStatusResponse>
  <aqu:TransactionNo>AQ-TXN-000001</aqu:TransactionNo>
  <aqu:Status>PENDING</aqu:Status>
</aqu:GetPaymentStatusResponse>
```

Unknown payment references return a SOAP Fault with code `AQUA-300`.

## Error codes

| Code | Meaning | When |
|---|---|---|
| `AQUA-100` | `UNKNOWN_METER` | Inquiry for an unregistered meter |
| `AQUA-101` | `INVALID_REQUEST` | Missing required field, malformed XML, unknown operation, empty service code |
| `AQUA-200` | `ALREADY_PAID` | Payment attempted on an already paid bill |
| `AQUA-201` | `AMOUNT_EXCEEDS_BALANCE` | `PaidAmount > AmountDue` |
| `AQUA-202` | `BILL_NOT_FOUND` | `BillNo` does not match an inquirable bill |
| `AQUA-203` | `UNDERPAYMENT` | `PaidAmount < AmountDue` |
| `AQUA-204` | `PAYMENT_REFERENCE_CONFLICT` | Same `PaymentRef` reused with a different bill or amount |
| `AQUA-300` | `PAYMENT_NOT_FOUND` | `GetPaymentStatus` for an unknown `PaymentRef` |

## Deterministic fixtures and behavior summary

| Meter | Bill | Behavior |
|---|---|---|
| `AQ-1001` | `AQ-BILL-1001`, `125.50` | Immediate `PAID` |
| `AQ-2002` | `AQ-BILL-2002`, `250.00` | Immediate `PAID` |
| `AQ-PENDING` | `AQ-BILL-PENDING`, `100.00` | `PayBill` returns `PENDING`; `GetPaymentStatus` returns `PENDING` for `pending_checks` calls, then `PAID` |
| `AQ-SLOW` | `AQ-BILL-SLOW`, `75.00` | Sleeps `AQUACO_MOCK_SLOW_SECONDS` before the normal response |
| `AQ-DOWN` | — | Immediate HTTP `503` with no SOAP Fault |
| Any other meter | — | SOAP Fault `AQUA-100` |

Integration behavior highlights:

- AquaCo responses are slower than the default mock delay; the adapter reuses
  the shared biller timeout (`PAYLINK_BILLER_TIMEOUT_SECONDS`, default 10s).
- AquaCo uses different field and error naming (`BillNo`, `AmountDue`,
  `TransactionNo`, `AQUA-*`, SOAP Faults) from the REST/JSON billers, so all
  mapping is normalized in `AquaCoAdapter`.
- Overpayments and underpayments are rejected before the bill is marked paid.
- `PENDING` payments map to the normalized `UNKNOWN` outcome, so the existing
  payment service moves the payment to `Unknown` and the 1/5/15-minute
  re-query schedule polls `GetPaymentStatus` until it returns `PAID` or fails.
- `AQUA-300` during a status query maps to a `FAILED` status result with
  `failure_code="BILLER_NOT_FOUND"`.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `PAYLINK_AQUACO_BASE_URL` | `http://localhost:9002` | Adapter base URL for AquaCo |
| `PAYLINK_BILLER_TIMEOUT_SECONDS` | `10.0` | Shared biller HTTP timeout |
| `AQUACO_MOCK_DELAY_SECONDS` | `0.5` | Base delay applied to mock SOAP responses |
| `AQUACO_MOCK_PENDING_CHECKS` | `1` | Default number of `PENDING` status replies for `AQ-PENDING` |
| `AQUACO_MOCK_SLOW_SECONDS` | `11.0` | Extra delay for `AQ-SLOW` responses |
