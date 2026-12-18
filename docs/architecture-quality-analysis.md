# Architecture Quality Analysis — PayLink

## Performance

The core payment path remains a modular monolith so wallet hold, payment state and ledger changes can share PostgreSQL transactions. Biller I/O is isolated behind adapters and bounded by timeouts; slow or ambiguous responses transition to `Unknown` rather than releasing funds prematurely. Notifications and reconciliation are moved off the request path using a transactional outbox, RabbitMQ and independent consumers. The assignment target is 100 payments/second sustained for 60 seconds against mocks. This target is a benchmark requirement, not a measured result in this source archive; record hardware, dataset, command, throughput, p95 latency and error rate after running the benchmark.

## Availability and resilience

PostgreSQL is the durable source of truth for money and outbox events. RabbitMQ uses durable exchanges/queues and publisher confirms; consumers are expected to be idempotent because delivery is at-least-once. A broker outage should delay notification/reconciliation work rather than undo a committed payment. Biller adapters isolate outages so one provider's timeout does not require changing unrelated adapters. Docker health checks and restart policies improve local recovery, but the single-host Compose deployment remains a single point of failure and is not a high-availability production topology.

## Modifiability

Biller protocol translation belongs in `app/integrations/billers/`, selected by the registry/factory. ElectroCo v2 piaster conversion and signing remain at that boundary; internal payment amounts remain Decimal EGP. TopUpNet callback transport/authentication is separated from payment state transitions, which reuse the existing payment outcome service. Notification and reconciliation workers consume events independently. New billers should require an adapter, configuration and focused tests; a contract test should prove no core payment module changes.

## Trade-offs and validation

The modular monolith minimizes distributed transaction complexity for wallet correctness but requires discipline around package boundaries. RabbitMQ improves decoupling and durability at the cost of broker operations, retry/DLQ policy and eventual consistency. Before claiming NFR compliance, run the 100 RPS test, broker outage/restart tests, callback duplicate/concurrency tests, and audit completeness queries; attach raw outputs to the final report.
