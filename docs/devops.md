# PayLink DevOps and Local Deployment

## Local stack

`docker compose up --build -d` starts PostgreSQL, RabbitMQ, API, three mock billers (ElectroCo v2, AquaCo, TopUpNet), outbox publisher, notification consumer/retry worker and reconciliation consumer. The `migrate` service runs Alembic before application/worker services. API and mock services expose health checks.

## CI on every push and pull request

`.github/workflows/ci.yml` installs Python 3.12 dependencies, runs Ruff, applies Alembic migrations against PostgreSQL, runs all tests with `app/services` coverage threshold of 70%, validates Compose and builds the full stack images.

## Deployment on main

The deploy job intentionally targets a team-managed self-hosted GitHub Actions runner labelled `self-hosted,paylink-local`. This runner must have Docker Engine/Compose, Git and access to the repository. Register it in GitHub repository Settings → Actions → Runners and add label `paylink-local`. Configure the required production-like environment secrets in the runner environment; never commit `.env`.

On a push to `main`, the job runs `docker compose up -d --build`, polls `http://localhost:8000/health`, and only succeeds after the health check responds successfully.

## Rollback

If the deployment health check fails, the workflow checks out the previous commit SHA (`github.event.before`), rebuilds and starts the Compose stack from that revision, and repeats the health check. The job still reports failure so maintainers investigate. For manual rollback, run `git checkout <known-good-commit>` followed by `docker compose up -d --build`; verify `/health` and `docker compose ps`, then return to the intended branch and redeploy after fixing the issue. Database migrations must be backward-compatible; do not automatically downgrade production data migrations unless the migration explicitly supports a safe downgrade and a backup exists.

## Operational verification

```bash
docker compose config -q
docker compose ps
curl --fail http://localhost:8000/health
docker compose logs --tail=100 api outbox-publisher notification-consumer reconciliation-consumer
```

The self-hosted deployment job cannot run on GitHub-hosted runners; it requires a registered team runner. The repository archive alone cannot prove that runner has been registered or that a deployment has occurred.
