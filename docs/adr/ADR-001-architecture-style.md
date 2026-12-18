# ADR-001: Architecture Style

- **Status:** Proposed — team ratification pending
- **Date:** 2026-12-18
- **Decision owners:** A, B and C

## Context
PayLink contains wallet, payment, biller integration, notification and reconciliation capabilities. Money correctness and the ability to add billers without changing payment orchestration are primary constraints.

## Options

### Layered modular monolith
- Pros: one deployable API, simple local development and transactions, clear module boundaries can be enforced through packages and public services.
- Cons: modules share a process and deployment lifecycle; careless imports can create coupling.

### Microservices from the start
- Pros: independent deployment and scaling.
- Cons: distributed transactions, service discovery and operational overhead are disproportionate for the project and complicate wallet correctness.

## Decision
Use a layered modular monolith for the core API, with explicit service and integration interfaces. Evolve asynchronous Notifications and background processing through independently runnable workers and RabbitMQ. Keep wallet ledger and payment state changes in the same relational database transaction.

## Consequences
- Core money operations retain ACID transactions.
- Biller protocols remain behind adapters.
- Workers can scale independently.
- Module boundaries require tests and review; this ADR must be confirmed by all three owners.


**Approval note:** this decision is documented as the current implementation choice. A/B/C must review and ratify it; this archive does not fabricate their approval.
