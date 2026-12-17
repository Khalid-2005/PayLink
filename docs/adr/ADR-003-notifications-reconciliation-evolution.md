# ADR-003: Evolving Notifications and Reconciliation

- **Status:** Proposed for team review
- **Date:** 2026-12-16
- **Owners:** C (draft); A and B review

## Context

Notifications and Reconciliation must be decoupled from the payment request path. A notification-provider outage must not roll back a successful payment. Reconciliation consumes settlement files and should run independently of payment processing. The final Phase 2 architecture must run the evolved components in Docker Compose.

## Options considered

### Option 1 — In-process observer/event bus

- Advantages: minimal infrastructure, simple local tests, low operational overhead.
- Disadvantages: process failure can lose in-memory events; workers share application lifecycle; limited isolation and horizontal scaling.

### Option 2 — Message broker (RabbitMQ)

- Advantages: durable queues, independent consumers, retry/dead-letter support, clear service boundaries, Docker Compose support.
- Disadvantages: additional service and operational configuration; message delivery is at-least-once and consumers must be idempotent.

### Option 3 — Separate services with database-backed polling

- Advantages: independent deployment and durable work records without a separate broker.
- Disadvantages: polling latency, database contention, more complex lease/locking behavior.

## Proposed decision

Use RabbitMQ as the transport for payment-result events consumed by Notifications and Reconciliation workers. Keep event contracts independent of the transport so local unit tests can use an in-process test publisher. Consumers must be idempotent. This proposal requires A/B agreement on the payment event schema before production wiring.

## Consequences

- Payment Processing publishes a versioned payment-result event after its database transaction commits.
- Notifications consumes the event and creates channel-specific delivery records.
- Reconciliation remains a separate workflow triggered by settlement-file arrival/schedule; it may publish discrepancy/report events later.
- Provider failure must not affect the payment status.
- RabbitMQ and the worker processes must be added to Docker Compose before the architecture-evolution requirement is considered complete.

## Review checklist

- [ ] A confirms database/outbox and migration implications.
- [ ] B approves event names, payload, and publication timing.
- [ ] C implements consumers and retry/idempotency behavior.
- [ ] Team verifies worker startup, health checks, and restart behavior in Docker Compose.
