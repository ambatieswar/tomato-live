# Tomato Live Test Report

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
- Latest isolated 100-rider/300-order simulator run (120-second target): **105 total orders created, 95 within the target window, 79 assignments persisted by the deadline, and 82 persisted by shutdown**. The remaining 195 requested workflows did not complete; duration-limit provisioning cancellations were reported. Total elapsed time was **129.56 seconds**. The required 300 orders/two minutes was **not achieved**. Duplicate accepted orders: 0; capacity violations: 0; peak active-plus-reserved load: 2; location, offer-poll, offer-accept, and delivery status errors: 0.
- Clean isolated API order-creation load tiers (3 requests per client): 5 clients/15 requests, **1.42 req/s**, 0% errors, p50/p95/p99 **4,215.9/4,449.4/4,471.7 ms**; 10 clients/30 requests, **1.25 req/s**, 0% errors, **8,040.1/8,303.2/8,339.8 ms**; 20 clients/60 requests, **1.27 req/s**, 0% errors, **15,531.5/16,288.3/16,402.5 ms**. The script's planning assumption is 50,000 orders/day (0.579 requests/s average; 5.79 requests/s at the stated 10x peak); the measured local throughput did not reach that peak assumption.
- The isolated API returned HTTP 200 for `/health` and `/docs`.

## Regression coverage

The tests cover authentication and role access, order lifecycle and idempotency, signed payment events, tracking, evaluation actors, Redis GEO candidate selection, PostgreSQL concurrent offer acceptance, and persisted rider capacity.

The implementation changes address idempotency conflicts, SQLite timestamp normalization, invalid lifecycle transitions, conditional assignment/capacity updates, tracking access, webhook replay validation, and pending-offer capacity reservations.

## Limitations

- This was a local integration run, not a hosted or production-scale benchmark. The 100-rider/300-order two-minute target remains unmet, and the API load tiers show high latency and throughput below the stated peak assumption.
- No live payment-provider or LLM integration was exercised; support remains deterministic and database-grounded.
- Hosting was outside the requested scope; no hosted URL or hosted-scale result is claimed.
