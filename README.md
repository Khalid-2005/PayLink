# PayLink — Phase 2 Final System

PayLink is a FastAPI bill-payment and digital-wallet backend. It includes PostgreSQL persistence, wallet holds and ledger accounting, biller adapters (ElectroCo v2, AquaCo SOAP-style mock, TopUpNet asynchronous REST), transactional outbox events, RabbitMQ notification/reconciliation workers, and settlement reconciliation.

## Requirements

- Docker Desktop with Docker Compose v2
- Git

## Run locally

Clone this repository using the HTTPS URL shown by GitHub's **Code** button, then enter the project directory. Copy `.env.example` to `.env` and replace all development secrets before exposing services beyond localhost.

```bash
cp .env.example .env
docker compose up --build -d
```

The Compose stack starts PostgreSQL, RabbitMQ, the API, ElectroCo v2 mock, AquaCo mock, TopUpNet mock, outbox publisher, notification consumer/retry worker, and reconciliation consumer. Migrations run before application services.

## Verify

- API docs: http://localhost:8000/docs
- API health: http://localhost:8000/health
- ElectroCo v2 mock health: http://localhost:9001/health
- AquaCo mock health: http://localhost:9002/health
- TopUpNet mock health: http://localhost:9003/health
- RabbitMQ management: http://localhost:15672

```bash
docker compose ps
docker compose logs --tail=100 api notification-consumer reconciliation-consumer
```

## Tests and quality

```bash
python -m ruff check .
python -m pytest --cov=app/services --cov-report=term-missing --cov-fail-under=70
```

For the PostgreSQL/RabbitMQ payment-notification E2E test, set `PAYLINK_E2E_DATABASE_URL` and `RABBITMQ_URL` to an isolated test database and broker before running `tests/integration/test_payment_notification_e2e.py`.

## ElectroCo API v2 contract

The assignment does not prescribe literal v2 field names or a signing algorithm. This project therefore defines and documents a mock-only v2 contract in `docs/integrations/electroco-v2.md`: `service_id`, `meter_id`, `client_reference`, `invoice_reference`, and integer `amount_piasters`. Every request is signed with HMAC-SHA256 over method, path, timestamp and exact body bytes. The signing secret is configured using `PAYLINK_ELECTROCO_SIGNING_SECRET`. This is an internally defined teaching mock contract, not an official ElectroCo production specification.

## TopUpNet asynchronous callback

TopUpNet first returns `accepted`; its mock later POSTs a signed callback to `POST /api/v1/callbacks/topupnet`. The receiver verifies the HMAC and timestamp, validates payment reference, transaction ID and amount, stores callback receipts under a unique callback ID, and applies the outcome only while the payment is `Unknown`. Redelivery is counted and ignored. See `docs/integrations/topupnet-callback.md`.

## Deployment and rollback

Every push and pull request runs lint, migrations, tests with a domain-service coverage threshold, Compose validation and image builds. Pushes to `main` deploy on a self-hosted GitHub Actions runner labelled `paylink-local`; the job checks `/health` and attempts rollback to the prior commit if health verification fails. Runner setup and rollback details are in `docs/devops.md`.

## Project evidence

- `docs/pattern-catalogue.md` — five pattern mapping and critique/evidence structure.
- `docs/adr/` — three architecture decision records; team sign-off remains a human review action.
- `docs/architecture-quality-analysis.md` — performance, availability and modifiability analysis.
- `docs/deployment-comparison.md` — local deployment compared with VM and managed containers.
- `docs/prompt-log.md` and `docs/Noor-prompt-log.md` — AI usage records. Reconstructed summaries are labelled; they are not presented as verbatim transcripts.
- `docs/demo-script.md` — timed eight-minute demonstration plan.

## Important submission checks

The source archive cannot prove Git's historical failing-test-first commit sequence, an actual 100 payments/second sustained benchmark, a live deployment on the team's self-hosted runner, final ADR approvals, or a recorded eight-minute video. These require execution or team evidence; do not report them as completed until the corresponding evidence is attached.
