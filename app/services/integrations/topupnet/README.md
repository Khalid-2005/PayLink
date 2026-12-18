# TopUpNet Mock and Callback Flow

The mock is exposed by the `topupnet-mock` Compose service on port `9003`:

- `POST /mock-billers/topupnet/inquiries` validates phone/amount and returns an invoice reference.
- `POST /mock-billers/topupnet/topups` returns HTTP 202 with `accepted` and a transaction ID.
- `POST /mock-billers/topupnet/transactions/{transaction_id}/callback` sends a signed callback to PayLink's `POST /api/v1/callbacks/topupnet` endpoint.
- `GET /mock-billers/topupnet/transactions/{transaction_id}` returns the current mock transaction state for re-query.

The callback contains a stable `callback_id`, transaction ID, PayLink payment reference, phone, amount, result and timestamp. The mock reuses the same callback ID on repeated delivery so the receiver's idempotency behavior can be tested.

Authentication uses HMAC-SHA256 over `timestamp + "." + exact_raw_body`, with `X-TopUpNet-Timestamp` and `X-TopUpNet-Signature` headers. The same `PAYLINK_TOPUPNET_CALLBACK_SECRET` value must be configured for the API receiver and the mock service. The receiver rejects stale signatures, mismatched payment amount or transaction ID, and unknown payment references.

The receiver stores callback receipts in `topupnet_callback` with a unique callback ID and duplicate counter. Only an `Unknown` payment can be transitioned by the existing payment outcome service. A repeated delivery is acknowledged as `duplicate_ignored` and cannot create a second charge or release.

Transactions are held in memory because this is a local mock biller. A real provider would own transaction persistence and callback retry guarantees.
