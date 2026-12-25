# Tomato Live Test Plan

## Scope

The suite uses an isolated SQLite test database and FastAPI `TestClient`. PostgreSQL-specific locking is implemented but requires a PostgreSQL integration run for production assurance.

| Area | Tests and acceptance |
|---|---|
| Health/docs | `/health`, `/docs`, `/openapi.json` return successfully |
| Authentication | Missing, malformed, invalid, and expired JWTs; eval actor tokens |
| Authorization | Customer ownership, restaurant ownership, rider resource ownership, admin and cross-rider checks |
| Orders | Creation, invalid restaurant/IDs, malformed JSON, idempotent replay, payload conflict, concurrent same-key replay |
| Lifecycle | `PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`, payment gate, duplicate delivery, cancellation, pickup assignment |
| Payments | HMAC raw-body signature, timestamp tolerance, malformed headers, incorrect secret/body, duplicate event ID, amount/order validation |
| Dispatch/offer | Manual rider offer acceptance, wrong rider rejection, expiration, concurrent one-winner behavior, rider active-load persisted state |
| Location/tracking | Valid/out-of-range updates, stale 61-second model state, tracking SSE format, owner authorization |
| Evaluation actors | Actor counts, tokens, invalid location, disabled mode |
| Grounded support | Real order lookup and deterministic delay classification |
| Queue dispatch | `READY` enqueues an order; polling recovery redispatches unassigned ready orders |
| Location efficiency | Redis mirror is used when configured; database transaction state remains authoritative |
| Simulator | 100 riders move while 300 orders are paid and marked ready |

## Test command

```powershell
$env:DATABASE_URL="sqlite:///./test_tomato.db"
$env:JWT_SECRET="test-secret-long-enough-for-regression"
$env:PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test"
$env:ENABLE_EVAL_ACTORS="true"
python -m pytest -q
python -m pytest --cov=app --cov-report=term-missing -q
```

Install coverage support with `pip install -r requirements.txt`.

## Not executed

- PostgreSQL integration because no PostgreSQL test service was configured for this environment.
- Real external payment provider calls; webhook behavior uses deterministic local signatures.
- Live LLM calls; support is deliberately deterministic and backed by database records.
- Peak and staging load tests outside the local machine.
