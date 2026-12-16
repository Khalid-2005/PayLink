# TopUpNet Callback Contract — Draft for A/B/C Agreement

This is a coordination draft, not a final contract. B must approve the PayLink callback endpoint, authentication, and payment-state ownership before delivery is wired.

Example callback payload:

```json
{
  "callback_id": "unique-event-id",
  "transaction_id": "topupnet-transaction-id",
  "payment_reference": "PAYLINK-REFERENCE",
  "phone_number": "+201000000000",
  "amount": "50.00",
  "status": "success",
  "failure_reason": null,
  "occurred_at": "2026-12-16T12:00:00+00:00"
}
```

C owns the mock biller and callback payload generation. B owns the authenticated callback receiver and payment lifecycle transition. Duplicate callback detection must be idempotent and must not repeat wallet/ledger operations.
