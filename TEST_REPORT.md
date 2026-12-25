# Tomato Live Test Report

## Frontend follow-up

- `python -m pytest -q` against an isolated SQLite database: **27 passed**, **6 PostgreSQL integration tests skipped**. `node --check app\static\app.js` passed.
- The FastAPI-served dashboard and static assets returned HTTP 200. A browser smoke run completed the full simulated order journey against an isolated SQLite database and local dispatch loop, including generated demo actors, rider assignment, authenticated tracking, location updates, delivery, and a grounded support response.
- PostgreSQL/Redis-specific integration tests were not part of this follow-up run; the historical isolated PostgreSQL/Redis results below remain the latest integration benchmark.

## Latest local verification

The PostgreSQL/Redis checks used the dedicated `tomato_test` database and Redis DB 1. The PostgreSQL cleanup fixture was enabled explicitly with `TOMATO_TEST_ALLOW_TRUNCATE=true`; the application database and Redis DB 0 were not used.

Migration command:

```powershell
docker compose exec -T -e DATABASE_URL=postgresql+psycopg://tomato:tomato@db:5432/tomato_test api alembic upgrade head
```

Test environment:

```powershell
$env:DATABASE_URL="postgresql+psycopg://tomato:tomato@127.0.0.1:15432/tomato_test"
$env:REDIS_URL="redis://127.0.0.1:6379/1"
$env:JWT_SECRET="test-secret-long-enough-for-regression-only"
$env:PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test"
$env:ENABLE_EVAL_ACTORS="true"
$env:TOMATO_TEST_ALLOW_TRUNCATE="true"
```

- `python -m pytest --cov=app --cov-report=term-missing -q`: **32 passed**, **78% total coverage** (`app/main.py` 81%, `app/security.py` 94%; configuration, database, and models 100%). The worker module is not exercised by pytest. Four FastAPI lifecycle deprecation warnings remain.
- Isolated 8-rider/12-order simulator smoke run: **12 orders created and persisted as assigned within 27.30 seconds**; 0 duplicate accepted orders, 0 capacity violations, peak active-plus-reserved load 2, and no location, offer-poll, offer-accept, delivery, or provisioning errors.
- Latest isolated 100-rider/300-order simulator run used four API workers, each with a pool size of 5 and overflow of 5, plus the separate dispatch worker. It created **165 total orders (155 within 120 seconds)**; **147 assignments were persisted by the deadline and 149 by shutdown**. The remaining 135 requested workflows did not complete; duration-limit provisioning cancellations were reported. Total elapsed time was **129.45 seconds**, so the 300-order/two-minute target was **not achieved**. Duplicate accepted orders: 0; capacity violations: 0; peak active-plus-reserved load: 2; location, offer-poll, offer-accept, and delivery status errors: 0.
- Clean isolated API order-creation load tiers (3 requests per client) measured **1.25–1.42 req/s with one API worker**, **4.01–4.40 req/s with four workers**, and **2.82–4.22 req/s with eight workers**. Eight workers had **3.33% errors at 20 clients**. The script's planning assumption is 50,000 orders/day (0.579 requests/s average; 5.79 requests/s at the stated 10x peak); no tested configuration reached that peak assumption.
- The isolated API returned HTTP 200 for `/health` and `/docs`.

## Regression coverage

The tests cover authentication and role access, order lifecycle and idempotency, signed payment events, tracking, evaluation actors, Redis GEO candidate selection, PostgreSQL concurrent offer acceptance, and persisted rider capacity.

The implementation changes address idempotency conflicts, SQLite timestamp normalization, invalid lifecycle transitions, conditional assignment/capacity updates, tracking access, webhook replay validation, and pending-offer capacity reservations.

## Limitations

- This was a local integration run, not a hosted or production-scale benchmark. The 100-rider/300-order two-minute target remains unmet, and the API load tiers show high latency and throughput below the stated peak assumption.
- No live payment-provider or LLM integration was exercised; support remains deterministic and database-grounded.
- Hosting was outside the requested scope; no hosted URL or hosted-scale result is claimed.
