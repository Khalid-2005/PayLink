# ADR-002: Module Communication and Data Ownership

- **Status:** Proposed — team ratification pending
- **Date:** 2026-12-18
- **Decision owners:** A, B and C

## Context
The team needs stable interfaces between Accounts/Wallet, Payment Processing, Biller Integration, Notifications and Reconciliation without allowing one module to mutate another module's data arbitrarily.

## Options

### Shared database with direct cross-module table access
- Pros: simple queries and transactional consistency.
- Cons: schema coupling and hidden dependencies.

### Module-owned services with shared relational database
- Pros: explicit operations, transaction boundaries remain local to the core application, and integration contracts can be tested.
- Cons: requires discipline and some orchestration code.

### Separate databases and synchronous APIs
- Pros: strongest deployment and ownership isolation.
- Cons: distributed consistency and much higher operational complexity.

## Decision
Use module-owned services and public interfaces over the shared PostgreSQL database. Wallet owns ledger and holds; Payment Processing owns payment lifecycle; Biller Integration owns adapters and protocol mapping; Notifications owns delivery records and retry state; Reconciliation owns settlement files, reports and discrepancies. Cross-module changes occur through service interfaces or versioned events, not ad-hoc writes.

## Consequences
- The shared database remains the source of truth for core financial state.
- Transactional Outbox publishes committed payment-result events.
- Consumers must be idempotent because broker delivery is at-least-once.
- Owners must review the event schema and data ownership before merge.


**Approval note:** this decision is documented as the current implementation choice. A/B/C must review and ratify it; this archive does not fabricate their approval.
