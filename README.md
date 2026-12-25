# Tomato Live — order dispatch & live tracking backend

A FastAPI backend for the Tomato Live Round 2 brief. It prioritizes the tested API contract, server-side validation, signed/idempotent payment events, durable database state, and a separate polling dispatch worker. API docs are generated at `/docs`.

## Stack and design
- **FastAPI + Pydantic**: request validation and OpenAPI.
- **SQLAlchemy 2**: persistent orders, users, riders, offers, payment events and bounded location history.
- **JWT**: customer / restaurant / rider / admin roles.
- **Dispatch worker**: a separate async background task polls READY orders; HTTP handlers never dispatch inline. Offers expire and the next poll tries the next closest rider.
- **Concurrency**: conditional `UPDATE orders ... WHERE rider_id IS NULL AND status='READY'` is the final compare-and-set guard; a database unique key protects idempotency and offer uniqueness. Use PostgreSQL in deployment. SQLite is intended for local smoke tests only; it does not provide production-grade concurrent row locking.
- **SSE**: `GET /api/orders/{id}/track` sends changed tracking snapshots and an ETA estimate.
- **Payment**: HMAC-SHA256 signature over `<timestamp>.<raw request body>`, 5-minute timestamp tolerance, constant-time comparison, amount check and event-ID deduplication.
- **AI support**: deliberately grounded rule/tool-call style support over live order/rider records. It never fabricates an order status; delay classification is persisted for ops. No external LLM is needed for reliable evaluation.

## Run locally
Python 3.11+ recommended.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Set ENABLE_EVAL_ACTORS=true and a unique JWT_SECRET in .env for local evaluation
uvicorn app.main:app --reload
```

Copy `.env.example` as `.env` and keep `ENABLE_EVAL_ACTORS=false` outside local/evaluation use.

Open `http://127.0.0.1:8000/docs`. For PostgreSQL, set `DATABASE_URL=postgresql+psycopg://user:password@host:5432/dbname`. `docker compose up --build` starts API and PostgreSQL.

## Environment variables
| Variable | Purpose | Default |
|---|---|---|
| `DATABASE_URL` | SQLAlchemy URL | `sqlite:///./tomato.db` |
| `JWT_SECRET` | JWT signing secret | dev-only; replace it |
| `JWT_EXPIRE_MINUTES` | Token lifetime | `1440` |
| `PAYMENT_WEBHOOK_SECRET` | HMAC secret | `whsec_aiopen_r2_test` |
| `ENABLE_EVAL_ACTORS` | Exposes evaluator actor factory | `false` |
| `DISPATCH_RADIUS_KM` | Rider search radius | `5` |
| `OFFER_TIMEOUT_SECONDS` | Offer lifetime | `30` |
| `RIDER_SILENCE_SECONDS` | Offline threshold | `60` |
| `REDIS_URL` | Optional Redis location GEO and last-seen store | unset |

## Database setup

SQLite is supported for local smoke/regression tests:

```powershell
$env:DATABASE_URL="sqlite:///./tomato.db"
uvicorn app.main:app --reload
```

PostgreSQL is the deployment database. There is no migration framework; startup calls `Base.metadata.create_all`, which creates missing tables but does not alter existing schemas. Production schema changes require an explicit migration process before deployment.

Docker:

```powershell
docker compose up --build
```

## Dispatch and location scaling

A status transition to `READY` enqueues the order for a separate in-process queue consumer. The polling worker remains as a restart/recovery fallback; HTTP handlers do not perform rider selection. Offer expiration is re-polled and the next eligible rider receives an offer.

Set `REDIS_URL=redis://host:6379/0` to mirror rider coordinates and ping timestamps into Redis GEO plus Redis keys. The database remains the transactional source of truth for assignment and capacity. PostgreSQL is required for deployment-grade locking.

## Main API contract
- `POST /api/auth/register`, `POST /api/auth/login`
- `POST /api/orders` with `Idempotency-Key`
- `POST /api/orders/{id}/status`
- `POST /api/riders/{id}/location`
- `POST /api/riders/{id}/offers/{offerId}/accept`
- `GET /api/riders/{id}/offers` → `{"offers":[{"offer_id":"...","order_id":"..."}]}`
- `GET /api/orders/{id}` → includes `id`, `status`, `total`
- `GET /api/orders/{id}/track` → SSE
- `POST /api/payments/webhook`
- `POST /api/support/ask`
- `POST /api/eval/actors` (only when enabled)

All errors use FastAPI's `detail` object with a stable `code` and `message` for application errors. Request validation errors retain FastAPI's standard 422 format.

## Payment webhook signing
The signature is `X-Signature: t=<unix seconds>,v1=<hex>`, where `hex = HMAC_SHA256(secret, f"{t}." + raw_body)`. Sign the exact bytes sent; changing whitespace after signing invalidates the signature. Webhook `id` is the idempotency key and `data.amount` must exactly match the order total (2 decimal places).

## Dispatch and state rules
`PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`; cancellation is permitted before pickup. Payment must succeed before the restaurant can accept. When READY, the worker offers to the closest online rider in radius with remaining capacity. A pending offer blocks another offer for that order until it expires or is accepted. Accept requests use a row lock where supported plus a conditional order update; only the first successful compare-and-set can claim the order. A successful assignment marks competing pending offers lost.

## Deployment checklist
1. Use managed PostgreSQL and configure a long random `JWT_SECRET`.
2. Set `ENABLE_EVAL_ACTORS=true` only for the evaluator window; otherwise keep it false.
3. Set `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test` exactly for this challenge.
4. Keep the API live through the evaluation period and verify `/health` and `/docs` from an incognito browser.
5. Never commit `.env`, credentials, real customer data, or webhook secrets beyond the required evaluator secret. Rotate secrets after evaluation.
6. For multi-instance production, run the dispatch worker as a separately deployed worker process and add Redis GEO/Streams or a managed queue. The current single-process worker is suitable for the one-deployable challenge shape, but do not run multiple polling workers without a lease/claim protocol.

## Known engineering trade-offs
- Location ingestion stores latest coordinates on the rider row for fast reads and keeps only a bounded diagnostic ping history. For very high write rates, use Redis GEO for current positions and partition/TTL location history.
- ETA is a transparent distance/speed estimate, not a traffic-aware navigation ETA.
- The support endpoint uses deterministic tool-backed logic rather than an LLM to guarantee grounded answers under automated tests. It can later be wrapped by an LLM whose tools are restricted to the same database functions.
- For full multi-process worker reliability, use a durable queue (Redis Streams/SQS) and atomic job leases. This project intentionally avoids claiming exactly-once queue delivery; database compare-and-set protects assignment correctness.

## Before submission
- Create a new **public** GitHub repository after the challenge unlock time, commit all source and tests, and verify no secrets are tracked.
- Deploy API + PostgreSQL, then test every endpoint against the live URL.
- Add a 2–3 minute screen recording or screenshots if the platform allows it; be ready to explain the race guard, timeout recovery, webhook signature, and location write path.

## Tests

Use an isolated database; do not point the suite at development or production databases.

```powershell
$env:DATABASE_URL="sqlite:///./test_tomato.db"
$env:JWT_SECRET="test-secret-long-enough-for-regression"
$env:PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test"
$env:ENABLE_EVAL_ACTORS="true"
python -m pytest -q
python -m pytest --cov=app --cov-report=term-missing -q
```

See `TEST_PLAN.md`, `TEST_REPORT.md`, and `scripts/README.md`. The suite currently reports 22 passing local tests. PostgreSQL, real payment-provider, and distributed-worker integration remain deployment prerequisites rather than verified behavior.

## Dispatch simulator

The simulator creates 300 ready orders and moves 100 riders by default:

```powershell
$env:ENABLE_EVAL_ACTORS="true"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
python scripts/simulator.py --base-url http://127.0.0.1:8000 --riders 100 --orders 300 --duration 120
```

Run it only against local or explicitly authorized staging services.

## Alembic migrations

```powershell
$env:DATABASE_URL="postgresql+psycopg://tomato:tomato@127.0.0.1:15432/tomato"
alembic upgrade head
alembic current
```

The Docker API command applies migrations before startup. Docker Compose also separates the API and Redis Streams worker containers.
