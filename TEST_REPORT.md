# Tomato Live Test Report

## Executed baseline

Command: `python -m pytest -q`

Initial result: **2 passed**. The original suite passed health/docs/OpenAPI, order idempotency, and payment duplicate smoke behavior.

## Expanded regression result

Command:

```powershell
$env:DATABASE_URL="sqlite:///./test_tomato.db"
$env:JWT_SECRET="test-secret-long-enough-for-regression"
$env:PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test"
$env:ENABLE_EVAL_ACTORS="true"
python -m pytest -q
```

Result: **22 passed**.

Coverage: **76% overall** with `app/main.py` at 72%, `app/security.py` at 94%, and `app/config.py`, `app/db.py`, and `app/models.py` at 100%. Redis and queue modules are included in the 76% total; Redis live infrastructure was not available.

## Failures found and fixed

1. The same idempotency key reused with a different restaurant or total returned the existing order instead of a `409` conflict.
2. SQLite-loaded offer timestamps were naive while application timestamps were timezone-aware, causing an acceptance `TypeError`.
3. Pickup/delivery status could be changed without an assigned rider.
4. Rider capacity increments lacked a database-side conditional update; a compare-and-set rider update was added.
5. Tracking was limited to customer access even though assigned rider and owning restaurant are legitimate tracking viewers.
6. Webhook duplicate event handling allowed an event ID to be replayed for a different order and payment amount handling could raise an unhandled exception.

## Remaining limitations

- Coverage plugin was not installed initially; `pytest-cov` was added to `requirements.txt`, so rerun after dependency installation.
- PostgreSQL-specific row locking and dispatch races are not claimed correct until integration-tested against PostgreSQL.
- The dispatch worker has an in-process queue consumer plus polling fallback, not a distributed durable queue.
- No real external worker, live Redis, payment provider, or traffic-aware ETA was tested.
- The load runner is local-only and has not established 50,000 orders/day staging capacity.

## Observed local load run

Using SQLite on the local machine:

- 10 concurrent clients, 50 order-creation requests: 1.94 requests/second; 0.00% error; p50 5106.6 ms, p95 5284.7 ms, p99 5354.7 ms.
- The 50-client phase timed out at the configured 10-second HTTP timeout, so no 50/100-client throughput result is valid.

This is a 50,000 orders/day local SQLite workload diagnostic, not evidence of production capacity. It confirms SQLite is unsuitable for this concurrent-write profile and PostgreSQL plus deployment-scale resources are required for staging.

## PostgreSQL, Redis, and container simulation

- Alembic initial migration applied successfully to PostgreSQL on the local challenge stack.
- Full suite against PostgreSQL: 25 passed.
- PostgreSQL/Redis integration subset: 3 passed, including eight-way concurrent offer acceptance.
- Redis GEO location writes and retrieval passed.
- Containerized API, PostgreSQL, Redis, and distributed worker services started and `/health` returned `{"status":"ok","service":"tomato-live"}`.
- Clean 300-order/100-rider run: 69 assignments, `double_assignments: 0`, elapsed 173.339 seconds.
- The 69 successful assignments are a serial-simulator/offer-expiration throughput result. Persisted state showed no duplicate order assignment; PostgreSQL integration proves the single-winner compare-and-set behavior.

## Publication

- Public repository: https://github.com/ambatieswar/tomato-live
- Public repository status: verified `isPrivate=false`
- No hosting provider credentials or deployment CLI were available in this environment, so no external public live URL was created.
- Local container deployment remains available with `docker compose up -d --build db redis api worker`.
