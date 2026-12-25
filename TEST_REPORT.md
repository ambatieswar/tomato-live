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

- `python -m pytest -q`: **28 passed**, including PostgreSQL and Redis integration coverage; 4 FastAPI lifecycle deprecation warnings.
- `python -m pytest --cov=app --cov-report=term-missing -q`: **28 passed**, **77% total coverage** (`app/main.py` 80%, `app/security.py` 94%; configuration, database, and models 100%). The worker module was not exercised by pytest.
- Local dispatch simulation on an isolated API/worker using `tomato_test` and Redis DB 1: 8 riders, 12 requested/created orders, 12 persisted assignments, 0 duplicate accepted orders, 0 capacity violations, peak active-plus-reserved load 2, 0 provisioning errors, 1 location-ping error, completed in 24.56 seconds within the 60-second limit.
- The isolated API returned HTTP 200 for `/health` and `/docs`.

## Regression coverage

The tests cover authentication and role access, order lifecycle and idempotency, signed payment events, tracking, evaluation actors, Redis GEO candidate selection, PostgreSQL concurrent offer acceptance, and persisted rider capacity.

The implementation changes address idempotency conflicts, SQLite timestamp normalization, invalid lifecycle transitions, conditional assignment/capacity updates, tracking access, webhook replay validation, and pending-offer capacity reservations.

## Limitations

- This was a local integration run, not a hosted or production-scale benchmark.
- No live payment-provider or LLM integration was exercised; support remains deterministic and database-grounded.
- No Vercel deployment was created: the Vercel CLI is not installed and no Vercel token/account connection or authorized hosted PostgreSQL, Redis, and persistent worker services are configured. The Vercel connector has been offered for in-app connection. No public live URL is available to verify.
