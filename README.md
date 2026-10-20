# Mini Exchange (Educational Project)

A separate Python/FastAPI project implementing a small **limit-order exchange** based on the Excalidraw design: order submission, price-time-priority matching, account fund reservation, trade settlement, order cancellation, market depth, recent trades, and a ledger.

> **Safety and scope:** this is a learning/interview project. Do not use it for real money, real users, or production trading. Authentication is simulated by `X-User-ID`; balances are seeded demo funds. The matching book is in memory and this version intentionally runs with one API worker.

## Included

- FastAPI + Pydantic request/response validation
- SQLAlchemy persistence for users, markets, accounts, orders, trades, and ledger entries
- Decimal quantities/prices (not binary floating-point arithmetic)
- Price-time-priority matching and maker-price execution
- Partial/full fills, cancellation, balance reservation and settlement
- Startup order-book rebuild from open orders
- PostgreSQL, Redis, RabbitMQ in Docker Compose
- Unit and API tests

Redis and RabbitMQ are infrastructure for the next iteration; this MVP does not yet publish messages or depend on Redis. PostgreSQL is the durable store. SQLite is the default for local quick-start if `DATABASE_URL` is not set.

## Quick start: local Python

Requires Python 3.11+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
uvicorn app.main:app --reload --workers 1
```

Open http://127.0.0.1:8000/docs.

## Quick start: Docker

```bash
cp .env.example .env
docker compose up --build
```

- API docs: http://localhost:8000/docs
- PostgreSQL: `localhost:5432` (user/password/database: `exchange`)
- Redis: `localhost:6379`
- RabbitMQ management: http://localhost:15672 (`exchange` / `exchange`)

The API container uses PostgreSQL. Keep one API worker; multiple independent in-memory books are unsafe.

## Demo data

Two simulated users are seeded:
- User 1: Harrie, 10 BTC and 10,000,000 INR
- User 2: Bonnie, 10 BTC and 10,000,000 INR

Pass identity using `X-User-ID: 1` or `X-User-ID: 2`. This is intentionally **not authentication**.

## API

### Place a limit order
```bash
curl -X POST http://localhost:8000/markets/1/orders \
  -H 'Content-Type: application/json' -H 'X-User-ID: 1' \
  -d '{"side":"BUY","qty":"0.1","price":"100000"}'
```

### Place an ask as user 2
```bash
curl -X POST http://localhost:8000/markets/1/orders \
  -H 'Content-Type: application/json' -H 'X-User-ID: 2' \
  -d '{"side":"SELL","qty":"0.05","price":"99000"}'
```

### Other endpoints
- `GET /health`
- `GET /markets`
- `GET /markets/1/depth`
- `GET /markets/1/trades?limit=50`
- `GET /orders` (user-specific via `X-User-ID`)
- `DELETE /orders/{order_id}` (owner only)
- `GET /accounts` (user-specific)
- `GET /ledger` (user-specific)

## Run tests

```bash
pytest
```

## Project layout

```text
app/
  api/          HTTP routes and request dependencies
  core/         configuration
  db/           SQLAlchemy engine/session
  domain/       database models and API schemas
  services/     order orchestration and matching engine
tests/
  conftest.py
  test_api.py
  test_matching_engine.py
```

## Design notes and known limitations

1. **Single writer:** a process-local lock serializes order placement/cancellation. Use one worker only. This is not a distributed lock.
2. **Recovery:** open orders are loaded into the in-memory book on startup. This is a basic recovery path, not a durable matching-event log.
3. **Transaction boundary:** order reservation is committed before matching, then trade settlement is committed. A crash between these steps can leave an order reserved without its final match state; this project is not crash-safe enough for production. We will address this in a review phase using a durable command/event/outbox approach and explicit transaction boundaries.
4. **Balances:** this is a simplified ledger and accounting model. It needs stronger invariants, reconciliation, idempotency, and database-level concurrency controls before real use.
5. **Market depth:** derived from the live in-memory book, not a cross-process cache.
6. **Messaging:** RabbitMQ is provisioned for a later phase; trade events are not published yet.
7. **Redis:** provisioned for later market-data caching/rate limiting; not required by the MVP code.
8. **Auth:** `X-User-ID` is a demo identity header only, not JWT. Never expose this as a real public exchange API.

## Suggested implementation/review sequence

1. Matching-engine tests and price-time-priority rules.
2. Account reservation, partial fill, settlement, and cancellation invariants.
3. API validation and error handling.
4. Recovery/idempotency and transaction redesign.
5. Redis market snapshots and RabbitMQ outbox/event publishing.
6. Rate limiting, metrics, load tests, security review.

## Infrastructure integrations

Docker Compose starts PostgreSQL, Redis, RabbitMQ, and the API. The API uses PostgreSQL via SQLAlchemy as its persistent store. Redis is used as a short-lived cache for default market-depth and recent-trade reads; writes/cancellations invalidate those keys. RabbitMQ publishes durable topic events (`OrderPlaced`, `OrderCancelled`, `TradeExecuted`, `MarketUpdated`) to the `exchange.events` exchange and a durable `exchange.events` queue. Open RabbitMQ management at http://localhost:15672 (credentials `exchange` / `exchange`).

Broker publishing is best-effort after the database commit: if RabbitMQ is temporarily unavailable, the order operation remains committed and a warning is logged. This is intentional for this learning stage, but it is **not lossless event delivery**. A production implementation should use a transactional outbox and a separate retrying publisher. Redis cache failures fall back to database/in-memory reads.

### Run all services

```bash
docker compose up --build
```

Then open http://localhost:8000/docs. Demo identities are `X-User-ID: 1` (Alice) and `X-User-ID: 2` (Bob). This header is only a simulated identity, not authentication. Keep one API worker because the matching book is process-local.

### Two-user smoke test

1. Bob (`X-User-ID: 2`) places a SELL order: `POST /markets/1/orders`, body `{"side":"SELL","qty":"0.5","price":"100"}`.
2. Alice (`X-User-ID: 1`) places a BUY order: body `{"side":"BUY","qty":"0.2","price":"100"}`.
3. Inspect `GET /markets/1/trades`, `GET /markets/1/depth`, `GET /accounts` with each user's header, and `GET /ledger`.
4. Bob cancels his remaining sell order with `DELETE /orders/{order_id}`. Check Bob's BTC locked balance returns to zero.

Use the automated suite with `pip install -e '.[dev]'` then `python -m pytest`.




# design decisions and limitations
Why do we need a matching engine instead of simply storing orders in PostgreSQL?
How do you implement price-time priority?
What data structure would you use for an order book, and what are the trade-offs?
Why do we lock funds before matching?
How do partial fills and cancellations work?
How do you prevent duplicate orders when a client retries a request?
How would you make the system safe when two requests modify the same account concurrently?
What happens if the database succeeds but publishing an event to RabbitMQ fails?
How would you scale the matching engine across multiple markets or application instances?
What are the current design's limitations?
Find the first non-repeating character in a string.
Implement an LRU cache.
Merge overlapping intervals.
Find the top K most frequent elements.
- Process a stream of timestamped readings efficiently.
FastAPI and asynchronous programming
- What happens when an async def endpoint calls a blocking function?
- When should you use async def versus def in FastAPI?
- How would you process a long-running calculation without making an HTTP request wait indefinitely?
- How would you implement request validation, exception handling, dependency injection and authentication?
- How would you limit concurrent requests to an external service?
Database and caching
- How do indexes improve queries, and when can they hurt?
- How would you store billions of timestamped readings?
- When would you partition a PostgreSQL table?
- How would you prevent stale cached data?
- How would you handle a cache failure or a database connection pool becoming exhausted?
Testing and engineering practices
- How do you mock an external API or database dependency?
- How would you test an asynchronous endpoint?
- Explain TDD and how you would use it for a new feature.
- How would you test retries, timeouts and duplicate events?
- What would you include in a CI pipeline before deployment?