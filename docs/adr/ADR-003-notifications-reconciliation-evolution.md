# ADR-003: Evolving Notifications and Reconciliation

- **Status:** Proposed — implementation present; team ratification pending
- **Date:** 2026-12-18
- **Owners:** C (draft); A and B review

## Context
Notifications must not run on the payment request path. A provider outage must not roll back a successful payment. Settlement reconciliation is a separate workflow that consumes settlement files and produces support-facing discrepancy reports. Both capabilities need durable work delivery and independent execution.

## Options considered

### Option 1 — In-process observer/event bus
- Advantages: minimal infrastructure, simple unit tests and no broker operations.
- Disadvantages: in-memory events can be lost on process failure; workers share the API lifecycle and cannot be independently scaled.

### Option 2 — RabbitMQ with a transactional outbox
- Advantages: durable broker queues, independent workers, publisher confirms, retry/dead-letter handling and transport decoupling. Outbox records commit atomically with payment state changes.
- Disadvantages: extra infrastructure and operational configuration; delivery is at-least-once, so consumers must be idempotent.

### Option 3 — Database-backed polling without a broker
- Advantages: durable work records and fewer infrastructure components.
- Disadvantages: polling latency and database contention; less flexible fan-out and consumer isolation.

## Decision
Use a PostgreSQL transactional outbox for payment-result events and RabbitMQ as the transport. Payment state changes and outbox rows are committed in the same database transaction. A separate publisher sends persistent messages with publisher confirms. Notifications run in a separate consumer process and use a stable source-event key to avoid duplicate notification records on redelivery. Reconciliation settlement-file submissions are also published through the outbox and handled by a dedicated reconciliation consumer.

## Consequences
- Payment success/failure is not coupled to RabbitMQ availability.
- Publisher delivery is at-least-once; notification creation and reconciliation submission must be idempotent.
- Provider delivery failures are handled by the existing notification retry service.
- Reconciliation retries and dead-letter handling are isolated from the payment API.
- RabbitMQ and workers are represented in Docker Compose.

## Review checklist — implementation evidence
- [x] Outbox event persistence and publisher worker exist.
- [x] Notification consumer and retry worker exist.
- [x] Reconciliation consumer and retry/DLQ topology exist.
- [x] Docker Compose defines the broker and independent workers.
- [x] Unit/integration tests exist for outbox, notification consumer and reconciliation service.
- [ ] A confirms database/outbox and migration implications.
- [ ] B approves event names, payload and publication timing.
- [ ] C confirms consumer idempotency, retry and DLQ behavior with the team.
- [ ] Team verifies restart and broker-outage recovery in the actual Docker environment.

**Approval note:** implementation checkboxes describe repository evidence. Owner approval and live Compose recovery verification remain team actions; this ADR must not be marked Accepted until those reviews occur.
