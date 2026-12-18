# ADR-003: Evolving Notifications and Reconciliation

- **Status:** Proposed for team review (implementation in progress)
- **Date:** 2026-12-18
- **Owners:** C (draft); A and B review

## Context
Notifications must not run on the payment request path. A provider outage must not roll back a successful payment. Settlement reconciliation is a separate workflow that consumes settlement files and produces support-facing discrepancy reports.

## Options considered

### Option 1 — In-process observer/event bus
- Advantages: minimal infrastructure and simple tests.
- Disadvantages: in-memory events can be lost on process failure; workers share the API lifecycle.

### Option 2 — RabbitMQ with a transactional outbox
- Advantages: durable broker queues, independent workers, publisher confirms, retry/dead-letter handling and transport decoupling.
- Disadvantages: extra infrastructure; delivery is at-least-once and consumers must be idempotent.

### Option 3 — Database-backed polling without a broker
- Advantages: durable work records and fewer infrastructure components.
- Disadvantages: polling latency and database contention; less flexible fan-out.

## Decision
Use a PostgreSQL transactional outbox for payment-result events and RabbitMQ as the transport. Payment state changes and outbox rows are committed in the same database transaction. A separate publisher sends persistent messages with publisher confirms. Notifications run in a separate consumer process and use a stable source-event key to avoid duplicate notification records on redelivery. Reconciliation remains an independently callable settlement-processing service; a future settlement-file queue can be added if asynchronous file ingestion is required.

## Consequences
- Payment success/failure is not coupled to RabbitMQ availability.
- Publisher delivery is at-least-once; notification creation is idempotent per event and channel.
- Provider delivery failures are handled by the existing notification retry service.
- RabbitMQ and workers are represented in Docker Compose.
- The team must review the event schema, confirm the ADR, and run the PostgreSQL/RabbitMQ integration tests before final merge.

## Review checklist
- [ ] A confirms database/outbox and migration implications.
- [ ] B approves event names, payload and publication timing.
- [ ] C validates consumer idempotency, retry and DLQ behaviour.
- [ ] Team verifies worker startup, restart and broker outage recovery in Docker Compose.
