# Tomato Live Test Plan

## Scope

The suite supports an isolated SQLite database for API regression tests and PostgreSQL/Redis for integration tests. PostgreSQL cleanup is guarded by `TOMATO_TEST_ALLOW_TRUNCATE=true`; only use it with the dedicated `tomato_test` database and Redis DB 1, never the Compose application database or Redis DB 0.

| Area | Tests and acceptance |
|---|---|
| Health/docs | `/health`, `/docs`, `/openapi.json` return successfully |
| Authentication | Missing, malformed, invalid, and expired JWTs; eval actor tokens |
| Authorization | Customer ownership, restaurant ownership, rider resource ownership, admin and cross-rider checks |
| Orders | Creation, invalid restaurant/IDs, malformed JSON, idempotent replay, payload conflict, concurrent same-key replay |
| Lifecycle | `PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`, payment gate, duplicate delivery, cancellation, pickup assignment |
| Payments | HMAC raw-body signature, timestamp tolerance, malformed headers, incorrect secret/body, duplicate event ID, amount/order validation |
| Dispatch/offer | Manual rider offer acceptance, wrong rider rejection, expiration, concurrent one-winner behavior, persisted active and reserved capacity |
| Location/tracking | Valid/out-of-range updates, stale 61-second model state, tracking SSE format, owner authorization |
| Evaluation actors | Actor counts, tokens, invalid location, disabled mode |
| Grounded support | Real order lookup and deterministic delay classification |
| Queue dispatch | `READY` enqueues an order; polling recovery redispatches unassigned ready orders |
| Location efficiency | Redis mirror is used when configured; database transaction state remains authoritative |
| Simulator | 100 riders move while 300 orders are paid and marked ready |

## SQLite API tests

```powershell
$env:DATABASE_URL="sqlite:///./test_tomato.db"
$env:JWT_SECRET="test-secret-long-enough-for-regression"
$env:PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test"
$env:ENABLE_EVAL_ACTORS="true"
python -m pytest -q
python -m pytest --cov=app --cov-report=term-missing -q
```

## PostgreSQL/Redis integration tests

Start the local Compose database and Redis services, then explicitly target the dedicated test database and Redis DB 1:

```powershell
$env:DATABASE_URL="postgresql+psycopg://tomato:tomato@127.0.0.1:15432/tomato_test"
$env:REDIS_URL="redis://127.0.0.1:6379/1"
$env:JWT_SECRET="test-secret-long-enough-for-regression-only"
$env:PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test"
$env:ENABLE_EVAL_ACTORS="true"
$env:TOMATO_TEST_ALLOW_TRUNCATE="true"
docker compose exec -T -e DATABASE_URL=postgresql+psycopg://tomato:tomato@db:5432/tomato_test api alembic upgrade head
python -m pytest -q
```

The test fixture truncates PostgreSQL tables and flushes the configured Redis database only when the explicit guard is enabled. Do not set that guard for any non-test database or Redis DB 0.

## Latest local verification

- PostgreSQL/Redis suite: 32 passed; 78% total coverage, including the isolated PostgreSQL concurrency and Redis integration tests. Four FastAPI lifecycle deprecation warnings remain.
- Isolated simulator smoke run: 8 riders and 12 orders; all 12 orders were created within 60 seconds and assigned in PostgreSQL, with zero duplicate accepted orders, capacity violations, location ping errors, offer poll/accept errors, or delivery status errors. Peak active-plus-reserved load was 2; elapsed time was 27.30 seconds.
- Latest isolated scale run: 100 riders and 300 requested orders. The simulator created 105 total orders, 95 within the 120-second window; 79 assignments were persisted by the deadline and 82 by shutdown. The other 195 requested order workflows did not complete, with provisioning cancellations reported at the time limit. It completed in 129.56 seconds, so the 300-order/two-minute target was not met. There were zero duplicate accepted orders, capacity violations, location ping errors, offer polling/acceptance errors, or delivery status errors; peak active-plus-reserved load was 2.
- Clean isolated API load tiers (order creation only; 3 requests per client): 5 clients/15 requests reached 1.42 requests/s with 0% errors (p50 4,215.9 ms, p95 4,449.4 ms, p99 4,471.7 ms); 10 clients/30 requests reached 1.25 requests/s with 0% errors (p50 8,040.1 ms, p95 8,303.2 ms, p99 8,339.8 ms); 20 clients/60 requests reached 1.27 requests/s with 0% errors (p50 15,531.5 ms, p95 16,288.3 ms, p99 16,402.5 ms).
- Real external payment-provider calls, live LLM calls, and hosted/staging scale tests were not run. The local scale target remains unmet; do not present these measurements as hosted or production capacity.
