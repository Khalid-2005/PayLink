# PayLink Phase 2 — Final Report Draft

> This is a source-backed report draft. Values marked **to measure** or **team action** must be replaced with real run outputs/sign-offs before submission. The archive does not contain a benchmark run, deployment runner logs, final team approvals or an eight-minute recording.

## 1. Architecture overview

PayLink uses a layered modular monolith for core wallet/payment transactions. PostgreSQL is the durable source of truth for users, wallets, ledger entries, payment state, audit records and the transactional outbox. Biller protocols are isolated behind adapters. Notifications and Reconciliation run as independent workers connected through RabbitMQ and durable queues. See ADR-001 through ADR-003.

## 2. Pattern catalogue

Five patterns are mapped to real code: Adapter, Factory/Registry, State, Strategy and Chain of Responsibility. The catalogue includes the problem, schematic before-state, prompt/answer summaries, critique and final implementation. The team must attach original code snapshots/commit references and exact historical AI transcripts where available.

## 3. Tests and coverage

The previously reported Windows project baseline was 343 passed and one skipped before the final ElectroCo/TopUpNet changes. In this archive, the newly added integration-focused test subset was executed in the provided sandbox: 11 passed. Full-suite execution was blocked in that sandbox by the missing `pika` package and lack of network access to install it. Re-run the full suite in the project's Python 3.12 virtual environment or Docker image and record the exact output. CI enforces 70% coverage on `app/services`; the final post-change coverage percentage is **to measure**.

## 4. Hard cases

The project tests cover idempotent payment requests, biller timeout/Unknown, AquaCo rejection/refund, concurrent wallet payments, notification provider outage/retry, TopUpNet callback duplicate delivery, settlement mismatch and adding a biller. Confirm each of the eight hard cases with the test mapping before tagging final.

## 5. ElectroCo v2 change

The adapter now translates EGP Decimal to integer piasters, uses v2 request field names and signs every request with HMAC-SHA256. The mock contract is explicitly project-defined because the supplied brief does not prescribe exact field names or signature format. The change is isolated to ElectroCo integration/configuration/mock/tests.

## 6. Event-driven evolution

Payment state changes write outbox rows transactionally. The publisher sends durable RabbitMQ events with confirms. Notification and Reconciliation consumers run independently. TopUpNet sends signed asynchronous callbacks; PayLink stores callback receipts under a unique callback ID and ignores redelivery.

## 7. Pipeline and deployment

CI runs lint, Alembic migrations, tests with domain-service coverage threshold, Compose validation and image builds. Deployment on `main` requires a team-managed self-hosted runner labelled `paylink-local`, starts the complete Compose stack, checks `/health`, and attempts rollback to the previous commit if health verification fails. Register/configure the runner and capture a successful deployment log before claiming this criterion is complete.

## 8. Performance, availability and modifiability

See `architecture-quality-analysis.md`. The 100 payments/second for 60 seconds target remains **to measure**; no throughput figure is claimed in this report.

## 9. AI lessons

The prompt log contains five additional Phase 2 session summaries and five rejected/corrected suggestions. They are labelled reconstructed summaries, not verbatim transcripts. The main lesson is that generated code must be checked against contracts, transaction boundaries, durable idempotency and actual environment capabilities.

## 10. Remaining human evidence

- Attach TDD commit SHAs for three test-first features from Git history.
- Obtain A/B/C review and ratification of ADRs and cross-module contracts.
- Run and attach the 100 RPS benchmark and final domain coverage report.
- Register the self-hosted runner and attach successful deployment/rollback evidence.
- Record and submit the actual eight-minute demo video.
