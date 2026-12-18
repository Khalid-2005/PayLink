# Eight-Minute PayLink Demo Script

This is a rehearsal plan. Record the actual screen capture after running the stack; this document is not a video recording.

| Time | Demonstration | Evidence to show |
|---|---|---|
| 0:00–0:40 | Introduce PayLink architecture and stack | Swagger, Compose services, PostgreSQL/RabbitMQ |
| 0:40–2:20 | Successful bill inquiry and payment through ElectroCo v2 | signed request headers, piaster wire amount, EGP Decimal result, Completed payment |
| 2:20–3:35 | Failed payment and wallet refund/release | Failed/Refunded state, hold release and ledger entries |
| 3:35–4:55 | TopUpNet asynchronous flow | accepted response, Unknown state with hold, signed callback, Completed state |
| 4:55–5:35 | Duplicate TopUpNet callback | second delivery returns duplicate_ignored; duplicate_count increments; no second ledger charge |
| 5:35–6:25 | Notifications and reconciliation workers | outbox event, queue/consumer, reconciliation report |
| 6:25–7:25 | GitHub Actions pipeline | lint, migration, tests, coverage, image build, main deployment health check |
| 7:25–8:00 | Close with trade-offs and evidence | NFR results, limitations and architecture decisions |

Before recording, seed an isolated demo database and use non-sensitive test accounts. Do not expose development credentials in the recording.
