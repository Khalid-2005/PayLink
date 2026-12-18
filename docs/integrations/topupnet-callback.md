# TopUpNet Asynchronous Callback Contract

## Flow

1. The adapter submits a top-up to the mock; the mock responds `202 accepted` with a transaction ID.
2. PayLink stores the transaction ID as the biller reference and moves the payment to `Unknown`, retaining the wallet hold.
3. An operator/test triggers the mock callback. The mock POSTs a JSON result to `/api/v1/callbacks/topupnet`.
4. The receiver validates timestamp and HMAC-SHA256, resolves the payment by PayLink payment reference, and checks the amount and transaction ID.
5. Success captures the hold; failure releases it through the existing payment outcome service.
6. A durable `topupnet_callback` receipt has a unique callback ID. Re-delivery increments `duplicate_count` and does not execute a second wallet operation.

## Callback payload

`callback_id`, `transaction_id`, `payment_reference`, `phone_number`, `amount`, `status` (`success` or `failed`), `failure_reason`, and `occurred_at`.

## Authentication

Headers: `X-TopUpNet-Timestamp` and `X-TopUpNet-Signature`. Signature is HMAC-SHA256 over `timestamp + "." + raw_body`, prefixed with `sha256=`. Timestamps older than five minutes are rejected. Secret: `PAYLINK_TOPUPNET_CALLBACK_SECRET`.

## Idempotency and audit

The callback ID is protected by a database unique constraint. A repeated delivery is returned as `duplicate_ignored`; the receipt's `duplicate_count` records repeated attempts. The payment outcome service itself only transitions an `Unknown` payment, providing a second guard against double capture/release.

## Local test flow

Create a TopUpNet service with `phone_number` and `amount` input fields, submit a payment, then call `POST http://localhost:9003/mock-billers/topupnet/transactions/{transaction_id}/callback` with `{"result":"success"}`. Call it again to simulate duplicate delivery. The mock reuses the same callback ID on redelivery.
