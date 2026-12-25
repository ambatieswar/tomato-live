# Architecture and walkthrough notes

```mermaid
flowchart LR
  C[Customer / Restaurant / Rider] --> API[FastAPI REST API + JWT]
  API --> DB[(PostgreSQL: orders, offers, users, payments)]
  API --> LOC[Redis GEO + bounded PostgreSQL ping history]
  API --> STREAM[Redis Streams dispatch queue]
  STREAM --> WORK[Independent consumer-group worker]
  WORK --> DB
  WORK --> OFFER[Offer lifecycle: pending / accepted / expired / lost]
  OFFER --> RIDER[Rider accepts offer]
  RIDER --> DB
  API --> SSE[SSE tracking endpoint]
  SSE --> DB
  WEBHOOK[Payment provider webhook] --> VERIFY[HMAC + timestamp + amount + event id]
  VERIFY --> DB
  SUPPORT[Support ask] --> TOOLS[Order and rider data lookups]
  TOOLS --> DB
```

## Walkthrough answers

### 1. How do you prevent double assignment?
The API does not trust an in-memory check. It makes the order claim a conditional database update that succeeds only when `rider_id IS NULL` and `status='READY'`. Exactly one concurrent update can affect the row. The losing request gets `409 order_already_assigned`. PostgreSQL is the deployment database because it supports row-level locks and reliable concurrent transactions. The order claim is the correctness boundary; offers are only invitations, not assignments.

### 2. What if a rider accepts after 30 seconds?
The accept handler checks both the offer state and `expires_at`. If expired, it marks the offer EXPIRED and returns HTTP 409. The dispatch worker sees the expired offer and chooses the next closest eligible rider. Even if two requests race, the conditional order claim still prevents two assignments.

### 3. How do location writes scale?
The hot path writes latest coordinates to Redis GEO and freshness to Redis keys, while current coordinates and bounded diagnostic pings remain in PostgreSQL. Dispatch uses GEO radius queries to shortlist nearby riders, filters stale locations, then checks capacity in PostgreSQL. Redis and PostgreSQL were tested locally; deployment-scale throughput still requires a hosted benchmark.

### 4. Why is dispatch outside the HTTP request?
A status update only persists READY. The worker independently discovers READY/unassigned orders and creates expiring offers. Restaurant status requests therefore return quickly and can recover after a worker restart by polling durable database state.

### 5. Why deterministic support instead of an LLM?
The requirement says status must never be invented. This endpoint reads the order and rider records directly and labels the answer as grounded. An LLM can later phrase the result, but should receive only tool results and must not be allowed to make up status or location.

## Important limitation to disclose honestly
This challenge implementation has a Redis Streams worker consumer group and a database polling recovery loop. Redis delivery is at-least-once, not exactly-once; database uniqueness and compare-and-set operations protect assignment correctness. Production scale and fault tolerance still require hosted deployment validation.

## Implemented concurrency controls
- Order creation uses a `(customer_id, idempotency_key)` unique constraint and verifies reused keys against the original restaurant and total.
- Payment events use a primary-key event ID and a row lock on the order. Duplicate event IDs are replay success only when they refer to the same order and amount.
- Offer acceptance locks the rider and offer, conditionally claims the order with `rider_id IS NULL AND status='READY'`, and conditionally increments rider load.
- Cancellation/delivery decrements persisted rider load and recalculates availability.
- SQLite is sufficient for isolated tests but has weaker concurrency semantics than PostgreSQL.

## Data model
- `users` stores customer, restaurant, rider, and admin identities; `restaurants` and `riders` associate operational records with users.
- `orders` reference a customer, restaurant, and optional assigned rider; `(customer_id, idempotency_key)` is unique.
- `offers` reference an order and rider; a partial unique index allows at most one `PENDING` offer per order.
- `riders.active_load` tracks assigned deliveries and `riders.reserved_load` tracks pending offers, so available capacity is `capacity - active_load - reserved_load`.
- `payment_events` deduplicates verified webhook event IDs. `location_pings` keeps bounded diagnostic history while current coordinates are stored on `riders` and mirrored to Redis GEO. `support_logs` records grounded delay classifications.

## Verification status
The repository has 32 tests covering authentication, lifecycle, idempotency, signed webhooks, dispatch, locations, tracking, evaluation actors, and grounded support. PostgreSQL integration and Redis GEO are tested locally; the worker module is not exercised by pytest. The local 100-rider/300-order two-minute target was not met, and real payment-provider behavior and hosted deployment are not tested.

## Queue and location flow
- `READY` status commits the order first, then appends `order_id` to the Redis Streams dispatch queue.
- A separate consumer-group worker and recovery polling loop call the same dispatch transaction.
- Restart recovery discovers `READY` orders that still have no active assignment.
- Expired offers are marked expired; the next nearest rider not previously offered receives a 30-second offer.
- Location pings update PostgreSQL coordinates/history and Redis GEO/freshness keys. Dispatch uses the Redis GEO radius result to shortlist candidates.
- Assignment remains protected by offer/rider locks and conditional order/rider updates in the database.
- A reservation is created when an offer is issued and released on expiry/loss; available capacity accounts for both active deliveries and pending offers.
- Alembic owns PostgreSQL schema migrations and the API container applies the current head before serving traffic.
