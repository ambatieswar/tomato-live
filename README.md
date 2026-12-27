# Tomato Live — food delivery dispatch & live tracking

A FastAPI backend and beginner-friendly demo dashboard for the Tomato Live Round 2 brief. The dashboard at `/` walks through a sample order, rider dispatch and tracking, and grounded support. The API prioritizes server-side validation, signed/idempotent payment events, durable database state, and a separate dispatch worker. API docs are generated at `/docs`.

## Stack and design
- **FastAPI + Pydantic**: request validation and OpenAPI.
- **SQLAlchemy 2**: persistent orders, users, riders, offers, payment events and bounded location history.
- **JWT**: customer / restaurant / rider / admin roles.
- **Dispatch worker**: a separate Redis Streams consumer group processes READY order events; database polling recovers missed events and expired offers. HTTP handlers only persist state and enqueue.
- **Concurrency**: conditional order claims, per-offer rider-capacity reservations, a partial unique index for one pending offer per order, and idempotency uniqueness prevent overbooking and double assignment. PostgreSQL is required for deployment-grade locking.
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

Open `http://127.0.0.1:8000/` for the responsive live operations dashboard or `http://127.0.0.1:8000/docs` for the API reference. The dashboard's **Run live demo** button exercises generated demo actors, order creation, a simulated payment, restaurant transitions, rider dispatch, authenticated SSE tracking, rider location updates, and grounded support. It requires `ENABLE_EVAL_ACTORS=true`. A standalone `uvicorn` run uses SQLite and its in-process dispatcher; use Docker Compose to showcase the PostgreSQL, Redis, and separate-worker path. Demo actors and orders persist in the configured database; bearer tokens remain in the browser tab's memory only. The simulated-payment endpoint is available only while evaluator actors are enabled and never charges money; keep evaluator endpoints disabled on public production deployments.

`docker compose up --build -d` starts API, PostgreSQL, Redis, and the separate dispatch worker. For external PostgreSQL, set `DATABASE_URL=postgresql+psycopg://user:password@host:5432/dbname`.

## Environment variables
| Variable | Purpose | Default |
|---|---|---|
| `DATABASE_URL` | SQLAlchemy URL | `sqlite:///./tomato.db` |
| `DATABASE_POOL_SIZE` | Persistent SQLAlchemy connections per process (PostgreSQL) | `20` |
| `DATABASE_MAX_OVERFLOW` | Temporary PostgreSQL connections above the pool size | `20` |
| `JWT_SECRET` | JWT signing secret | dev-only; replace it |
| `JWT_EXPIRE_MINUTES` | Token lifetime | `1440` |
| `PAYMENT_WEBHOOK_SECRET` | HMAC secret | `whsec_aiopen_r2_test` |
| `ENABLE_EVAL_ACTORS` | Exposes evaluator actor factory | `false` |
| `DISPATCH_RADIUS_KM` | Rider search radius | `5` |
| `OFFER_TIMEOUT_SECONDS` | Offer lifetime | `30` |
| `RIDER_SILENCE_SECONDS` | Offline threshold | `60` |
| `REDIS_URL` | Optional Redis location GEO and last-seen store | unset |
| `TRACKING_POLL_SECONDS` | SSE change-detection interval | `2` |

## Database setup

SQLite is supported for local smoke/regression tests:

```powershell
$env:DATABASE_URL="sqlite:///./tomato.db"
uvicorn app.main:app --reload
```

PostgreSQL is the deployment database. Alembic migrations run before the API starts. Apply schema changes with `alembic upgrade head`; do not rely on `create_all` to evolve production tables.

Docker:

```powershell
docker compose up --build
```

## Dispatch and location scaling

A status transition to `READY` appends the order ID to Redis Streams. A separate worker consumer group performs rider selection; unacknowledged messages can be reclaimed, and database polling recovers READY orders after restarts. Offer expiration releases its reserved capacity and redispatches to the next eligible rider.

Set `REDIS_URL=redis://host:6379/0` to store rider positions in Redis GEO. Dispatch uses GEO radius search to shortlist candidates, then checks freshness and PostgreSQL availability/capacity. PostgreSQL remains the transactional source of truth for assignment and capacity. Riders must send location pings regularly; positions older than 60 seconds are excluded.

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
- `POST /api/eval/orders/{id}/pay` (simulated payment, only when evaluator actors are enabled)

Application and request-validation errors use `detail.code` and `detail.message`; field errors are included in `detail.errors`.

## Evaluator test actors

For an evaluation deployment only, set `ENABLE_EVAL_ACTORS=true`. Call `POST /api/eval/actors` with rider, restaurant, customer counts and `near` coordinates. Its response creates test users and returns role-scoped bearer tokens; use those tokens as the evaluation login credentials. The generated users and orders remain in the configured database until it is cleaned; the API does not automatically remove them. The dashboard keeps bearer tokens in the current browser tab's memory. Keep evaluator endpoints disabled outside the evaluation window.

Example request:

```json
{
  "riders": 2,
  "restaurants": 1,
  "customers": 1,
  "near": {"lat": 17.385, "lng": 78.4867},
  "rider_capacity": 2
}
```

Use each returned actor's `token` as a `Bearer` token for that role. There are no shared or hard-coded evaluator passwords; generated test records persist until the configured database is cleaned.

## Payment webhook signing
The signature is `X-Signature: t=<unix seconds>,v1=<hex>`, where `hex = HMAC_SHA256(secret, f"{t}." + raw_body)`. Sign the exact bytes sent; changing whitespace after signing invalidates the signature. Webhook `id` is the idempotency key and `data.amount` must exactly match the order total (2 decimal places).

## Dispatch and state rules
`PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`; cancellation is permitted before pickup. Payment must succeed before the restaurant can accept. When READY, the worker offers to the closest online rider in radius with remaining capacity. A pending offer blocks another offer for that order until it expires or is accepted. Accept requests use a row lock where supported plus a conditional order update; only the first successful compare-and-set can claim the order. A successful assignment marks competing pending offers lost.

## Deployment checklist
1. The public source repository is [ambatieswar/tomato-live](https://github.com/ambatieswar/tomato-live).
2. Use managed PostgreSQL and configure a long random `JWT_SECRET`.
3. Set `ENABLE_EVAL_ACTORS=true` only for the evaluator window; otherwise keep it false.
4. Set `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test` exactly for this challenge.
5. Verify `/health`, `/docs`, and a complete order journey from outside the deployment environment before sharing a live-demo URL.
6. Never commit `.env`, credentials, or real customer data. Keep only the required challenge webhook secret and rotate secrets after evaluation.
7. Configure a persistent Redis service and run at least one independent worker process. Consumer groups reclaim pending messages; database uniqueness and conditional updates remain the correctness boundary.

## Vercel deployment

The verified Vercel Production dashboard is [tomato-live-xi.vercel.app](https://tomato-live-xi.vercel.app), with API docs at `/docs`. The API health endpoint, documentation, and dashboard have returned HTTP 200. Vercel supports FastAPI on its Python runtime and Redis-polling workers through Vercel Daemons (currently public beta). This repository configures the API service and a single 1-GiB dispatch-worker Daemon in `vercel.json`; the worker image is built from `Dockerfile.worker`. The deployed project uses managed Neon PostgreSQL and Upstash Redis in the `iad1` region. Do not use the default SQLite database for a hosted deployment.

The Production environment uses `DATABASE_URL`, `REDIS_URL`, a generated `JWT_SECRET`, and `PAYMENT_WEBHOOK_SECRET`. `DATABASE_POOL_SIZE=2` and `DATABASE_MAX_OVERFLOW=1` limit connections per API/worker process. Alembic migrations have been applied to the hosted PostgreSQL database. Set `ENABLE_EVAL_ACTORS=true` only for the evaluation window: it exposes unauthenticated test-actor creation and stores generated records in the database; disable it after evaluation. The worker blocks on Redis reads for 10 seconds and reclaims pending messages every 30 seconds to reduce idle command use.

These are free-tier demo resources, not a production SLA: Neon Free includes 100 CU-hours and 1 GB storage per project per month; Upstash Redis Free includes 500,000 commands and 250 MB per month; Vercel Hobby Daemons include 5 active CPU-hours and 420 GB-hours of provisioned memory per month. When limits are reached, the database, Redis requests, or worker can suspend or stop; no paid plan or Upstash auto-upgrade is configured. See [Neon plans](https://neon.com/docs/introduction/plans), [Upstash Redis billing](https://upstash.com/docs/redis/overall/billing), [Vercel FastAPI deployment](https://vercel.com/docs/frameworks/backend/fastapi), [Vercel Daemons](https://vercel.com/docs/daemons), and [Daemon limits and pricing](https://vercel.com/docs/daemons/limits).

## Known engineering trade-offs
- Location ingestion mirrors latest positions to Redis GEO for radius queries and keeps current coordinates plus bounded diagnostic history in PostgreSQL.
- ETA is a transparent distance/speed estimate, not a traffic-aware navigation ETA.
- The support endpoint uses deterministic tool-backed logic rather than an LLM to guarantee grounded answers under automated tests. It can later be wrapped by an LLM whose tools are restricted to the same database functions.
- Redis Streams delivery is at-least-once; a worker failure can lead to redelivery. Database conditional claims, capacity reservations, and unique constraints make reprocessing safe.

## Before submission

- Confirm the public repository contains the final source and tests, and verify no credentials or real customer data are tracked.
- Verify `/health`, `/docs`, and the complete order journey against the public URL; disable evaluator actors after the evaluation window.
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

See `TEST_PLAN.md`, `TEST_REPORT.md`, and `scripts/README.md`. The suite includes SQLite unit/API cases and isolated PostgreSQL/Redis integration cases.

## Dispatch simulator

The simulator creates 300 paid, ready orders and moves 100 riders by default. For benchmark runs, use the dedicated `tomato_test` database and Redis DB 1, not the Compose application database (`tomato`) or Redis DB 0. Create `tomato_test` once and apply migrations:

```powershell
$env:DATABASE_URL="postgresql+psycopg://tomato:tomato@127.0.0.1:15432/tomato_test"
docker compose up -d db redis
docker compose exec -T db psql -U tomato -d postgres -c "CREATE DATABASE tomato_test;"
alembic upgrade head
```

Before each benchmark, run the guarded cleanup test. It only clears `tomato_test` and Redis DB 1:

```powershell
$env:DATABASE_URL="postgresql+psycopg://tomato:tomato@127.0.0.1:15432/tomato_test"
$env:REDIS_URL="redis://127.0.0.1:6379/1"
$env:JWT_SECRET="test-secret-long-enough-for-regression-only"
$env:PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test"
$env:ENABLE_EVAL_ACTORS="true"
$env:TOMATO_TEST_ALLOW_TRUNCATE="true"
python -m pytest tests/test_integration.py::test_guarded_fixture_cleans_only_isolated_services -q
```

Start the API and worker in separate terminals. Set `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET`, `PAYMENT_WEBHOOK_SECRET`, and `ENABLE_EVAL_ACTORS=true` in each terminal:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

```powershell
python -m app.worker
```

Run the simulator from another terminal:

```powershell
$env:DATABASE_URL="postgresql+psycopg://tomato:tomato@127.0.0.1:15432/tomato_test"
python scripts/simulator.py --base-url http://127.0.0.1:8001 --database-url $env:DATABASE_URL --riders 100 --orders 300 --duration 120
```

The script moves riders every ten seconds, provisions orders concurrently, polls rider offers in bounded groups, completes accepted deliveries to release capacity, and reports in-window versus final persisted assignments, errors, duplicates, and capacity. It refuses non-local base URLs; run against staging only after explicitly changing that guard and authorizing the service.

## Alembic migrations

```powershell
$env:DATABASE_URL="postgresql+psycopg://tomato:tomato@127.0.0.1:15432/tomato"
alembic upgrade head
alembic current
```

The Docker API command applies migrations before startup. Docker Compose separates the API and Redis Streams worker containers.

## Feature status

- API, JWT role checks, order state machine, idempotency, signed payments, SSE, deterministic grounded support, and the same-origin showcase dashboard: implemented and covered by local tests.
- PostgreSQL assignment/capacity concurrency, Redis GEO candidate search, Redis Streams worker, Alembic: integration-tested locally.
- Public hosting: deployed at [tomato-live-xi.vercel.app](https://tomato-live-xi.vercel.app); `/health`, `/docs`, and the dashboard return HTTP 200. The public demo flow was verified end to end, including test payment, restaurant progression, rider assignment/location, delivery, and grounded support.

## AI usage

GitHub Copilot was used to assist with implementation, test authoring, debugging, and documentation. The support endpoint itself is deterministic and database-grounded; it does not call a paid or live language model. The project owner must review and understand the submitted code.
