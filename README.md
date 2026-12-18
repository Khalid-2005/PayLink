

\# PayLink



PayLink is a bill payment and digital wallet backend system.



\## Technology Stack



\- Python 3.12

\- FastAPI

\- PostgreSQL 16

\- SQLAlchemy

\- Docker \& Docker Compose

\- Pytest

\- Ruff



\## Requirements



\- Docker Desktop

\- Docker Compose



\## Run the Project



Clone the repository:



```bash

git clone YOUR\_REPOSITORY\_URL

cd PayLink

```



Start the application:



```bash

docker compose up --build -d

```



\## API Documentation



http://localhost:8000/docs



\## Health Check



http://localhost:8000/health



\## Run Tests



```bash

pytest

```



\## Run Linter



```bash

ruff check .

```

## Fees, Promotions & Agent Payments

### Seed Default Fee & Commission Rules

After creating billers and services, seed default service fee rules and the default 40% agent commission rule (idempotent across runs and dates):

```bash
python -m app.scripts.seed_fees
```

Optional: configure a zero-fee promotion for a biller/service during an inclusive date range (Egypt `Africa/Cairo` calendar dates):

```bash
python -m app.scripts.seed_fees \
  --promotion-biller-code ELECTROCO \
  --promotion-service-code ELEC \
  --promotion-start 2026-12-17 \
  --promotion-end 2026-12-31
```

### Agent-Assisted Inquiries & Payments

Authorized `AGENT` accounts must include `customer_id` in the request body when calling `POST /api/v1/bill-inquiries` and `POST /api/v1/payments` on behalf of a customer. Customer funds are debited from the target customer's wallet, and upon payment completion the agent's wallet is credited with 40% of the service fee (`0.00` during zero-fee promotions).

## AquaCo Mock Integration

AquaCo uses a SOAP-style XML-over-HTTP mock server. Run it locally with:

```bash
uvicorn mocks.aquaco.app:app --host 0.0.0.0 --port 9002
```

Docker Compose starts it as `aquaco-mock` on port `9002` and configures the API with `PAYLINK_AQUACO_BASE_URL=http://aquaco-mock:9002`. See [docs/aquaco-integration.md](docs/aquaco-integration.md) for the SOAP contract, fixtures, error codes, and environment variables.






## Event-driven notifications

Docker Compose starts PostgreSQL, the AquaCo mock, RabbitMQ, the API, and the outbox publisher/notification consumer workers. Payment completion and failure events are written to the transactional outbox in the same database transaction as the payment state transition. The publisher uses durable RabbitMQ messages and publisher confirms; consumers use a stable per-event/channel key to avoid creating duplicate notification records on redelivery. Delivery failures remain in the existing notification retry workflow.

Start the full stack:

```bash
docker compose up --build -d
```

RabbitMQ management UI: http://localhost:15672 (local development credentials are `paylink` / `paylink_dev`). Change these credentials and provide secrets through environment variables outside local development.

Apply migrations manually if needed:

```bash
docker compose run --rm migrate
```

Run tests with domain-service coverage:

```bash
python -m pytest --cov=app/services --cov-report=term-missing --cov-fail-under=70
```
