# TopUpNet Mock Server

The mock exposes `POST /mock-billers/topupnet/topups`, which returns HTTP 202 and an `accepted` result. A test/operator can then trigger the delayed result with `POST /mock-billers/topupnet/transactions/{transaction_id}/callback` using `{"result":"success"}` or `{"result":"failed","failure_reason":"..."}`.

The callback endpoint currently returns a callback payload rather than posting it to PayLink. This is deliberate until B confirms the callback route, authentication/signature scheme, and event contract. The payload includes a unique `callback_id`, the original `payment_reference`, transaction ID, amount, result and timestamp. Duplicate callback triggers return HTTP 409.

Transactions are held in memory because this is a mock biller for local development/testing, not a production biller service.
