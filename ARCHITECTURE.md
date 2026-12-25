# Architecture and walkthrough notes

```mermaid
flowchart LR
  C[Customer / Restaurant / Rider] --> API[FastAPI REST API + JWT]
  API --> DB[(PostgreSQL: orders, offers, users, payments)]
  API --> LOC[Latest rider coordinates + bounded ping history]
  WORK[Independent dispatch polling worker] --> DB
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
The hot path updates only the rider's latest coordinates and `last_seen`, while history is bounded. This avoids scanning a growing ping table for every nearest-rider lookup. For larger throughput, move current positions to Redis GEO and append pings to a TTL/partitioned store; use GEO radius queries to shortlist candidates and retain the database assignment compare-and-set.

### 4. Why is dispatch outside the HTTP request?
A status update only persists READY. The worker independently discovers READY/unassigned orders and creates expiring offers. Restaurant status requests therefore return quickly and can recover after a worker restart by polling durable database state.

### 5. Why deterministic support instead of an LLM?
The requirement says status must never be invented. This endpoint reads the order and rider records directly and labels the answer as grounded. An LLM can later phrase the result, but should receive only tool results and must not be allowed to make up status or location.

## Important limitation to disclose honestly
This challenge implementation uses a single-process polling worker and database-backed coordinate lookup. For multi-replica production, deploy the worker separately with a durable queue/lease protocol and Redis GEO. Never claim the current in-process worker is a distributed queue. Assignment correctness is guarded by the database claim, but production scale and fault tolerance still require load tests and deployment validation.

## Implemented concurrency controls
- Order creation uses a `(customer_id, idempotency_key)` unique constraint and verifies reused keys against the original restaurant and total.
- Payment events use a primary-key event ID and a row lock on the order. Duplicate event IDs are replay success only when they refer to the same order and amount.
- Offer acceptance locks the rider and offer, conditionally claims the order with `rider_id IS NULL AND status='READY'`, and conditionally increments rider load.
- Cancellation/delivery decrements persisted rider load and recalculates availability.
- SQLite is sufficient for isolated tests but has weaker concurrency semantics than PostgreSQL.

## Verification status
The repository has 22 local pytest cases covering authentication, lifecycle, idempotency, signed webhooks, manual offers, locations, tracking, evaluation actors, and grounded support. PostgreSQL integration, real payment-provider behavior, and distributed-worker lease behavior are not executed locally.

## Queue and location flow
- `READY` status commits the order first, then places `order_id` on the asyncio dispatch queue.
- A queue consumer and a recovery polling loop both call the same dispatch transaction.
- Restart recovery discovers `READY` orders that still have no active assignment.
- Expired offers are marked expired; the next nearest rider not previously offered receives a 30-second offer.
- Location pings update PostgreSQL/SQLite coordinates and ping history. When `REDIS_URL` is set, coordinates and freshness are mirrored in Redis GEO and Redis keys.
- Assignment remains protected by offer/rider locks and conditional order/rider updates in the database.
 - Alembic owns PostgreSQL schema migrations; startup may apply the current migration head.
