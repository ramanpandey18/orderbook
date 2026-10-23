# Mini Exchange (Educational Project)

A small **limit-order exchange** built with FastAPI, PostgreSQL, SQLAlchemy,
Redis, and RabbitMQ. It covers order submission, price-time-priority matching,
fund reservation, trade settlement, cancellation, market depth, recent trades,
and an append-only ledger.

> **Safety and scope:** this is a learning/interview project. Do not use it for
> real money or production trading. Authentication is simulated with
> `X-User-ID`; balances are seeded demo funds. The matching book is in memory
> and runs with exactly one API worker.

## What this version guarantees

- **One transaction per command:** reservation, matching, settlement, order
  state, ledger rows, and outbox events commit together. Any failure rolls
  back and rebuilds the in-memory book from the database.
- **Atomic idempotency:** `Idempotency-Key` plus a request hash and a unique
  constraint. Retries with the same payload return the original order; the
  same key with a different payload returns `409`.
- **Database-enforced invariants:** non-negative balances, `locked <= balance`,
  valid order/trade sides and statuses, `0 <= remaining_qty <= quantity`, and
  ledger dimensions.
- **Transactional outbox:** events are written in the business transaction and
  published by a separate worker with retries and backoff. Delivery is
  at-least-once; consumers deduplicate on `event_id`.
- **Single-writer lease:** a PostgreSQL advisory lock prevents a second API
  instance from owning a different in-memory book.
- **Reconciliation:** the book, open orders, account balances, and ledger can be
  cross-checked (`app/services/reconciliation.py`).
- **Migrations:** schema is owned by Alembic, not `create_all`.

## Order flow

```text
POST /markets/{id}/orders
        │
        ▼
┌─────────────────────────────────────────────────────────────┐
│ OrderService.place (one transaction, process-wide lock)      │
│  1. idempotency lookup / request hash                       │
│  2. validate market, qty, price                             │
│  3. SELECT ... FOR UPDATE account, reserve funds            │
│  4. insert Order + RESERVE ledger row                       │
│  5. MatchingEngine.submit (price-time priority, maker price)│
│  6. apply fills: orders, trades, accounts, ledger rows      │
│  7. insert outbox events                                    │
│  8. COMMIT                                                  │
└─────────────────────────────────────────────────────────────┘
        │                                   │
        ▼                                   ▼
  in-memory book                     outbox_events table
                                            │
                                            ▼
                              app.workers.outbox_publisher
                                            │
                                            ▼
                                  RabbitMQ exchange.events
```

On exception the transaction rolls back, and `OrderService.rebuild()` reloads
all `OPEN`/`PARTIAL` orders from PostgreSQL so the derived book matches the
database. Cancellation follows the same pattern and unlocks the remaining
reserve atomically.

### Ledger dimensions

Each ledger row has `dimension`:

- `BALANCE` changes `account.balance` (`DEPOSIT`, `TRADE_DEBIT`,
  `TRADE_CREDIT`).
- `LOCKED` changes `account.locked` (`RESERVE`, `LOCK_RELEASE`, `UNRESERVE`).

This makes reconciliation possible:

- `balance == sum(BALANCE rows)` per user/asset
- `locked == sum(LOCKED rows)` per user/asset
- `locked <= balance`

## Quick start: Docker

```bash
cp .env.example .env
docker compose up --build
```

If `registry-1.docker.io` is unreachable from your network, set
`BASE_IMAGE=public.ecr.aws/docker/library/python:3.12-slim` in `.env` and
rebuild. The Compose project name is pinned to `mini-exchange`, so it reuses the
same containers and volumes regardless of the checkout directory name.

- API docs: http://localhost:8000/docs
- PostgreSQL: `localhost:5432` (user/password/database: `exchange`)
- Redis: `localhost:6379`
- RabbitMQ management: http://localhost:15672 (`exchange` / `exchange`)
- The `api` container runs `alembic upgrade head` before starting uvicorn.
- The `worker` container runs the outbox publisher.

One API worker only; the matching book is process-local and single-writer.

## Quick start: local Python

Requires Python 3.11+ and a PostgreSQL database.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
alembic upgrade head
uvicorn app.main:app --reload --workers 1
```

Run the outbox publisher in a second terminal:

```bash
source .venv/bin/activate
python -m app.workers.outbox_publisher
```

PostgreSQL is the only supported database. The schema is owned by Alembic, so
run `alembic upgrade head` before starting the API.

## Demo data

Two simulated users are seeded:

- User 1: Harrie, 10 BTC and 10,000,000 INR
- User 2: Bonnie, 10 BTC and 10,000,000 INR

Pass identity with `X-User-ID: 1` or `X-User-ID: 2`. This is **not**
authentication. Opening balances are written as `DEPOSIT` ledger entries.

## API

### Place a limit order

```bash
curl -X POST http://localhost:8000/markets/1/orders \
  -H 'Content-Type: application/json' \
  -H 'X-User-ID: 1' \
  -H 'Idempotency-Key: buy-btc-001' \
  -d '{"side":"BUY","qty":"0.1","price":"100000"}'
```

### Place an ask as user 2

```bash
curl -X POST http://localhost:8000/markets/1/orders \
  -H 'Content-Type: application/json' -H 'X-User-ID: 2' \
  -d '{"side":"SELL","qty":"0.05","price":"99000"}'
```

### Other endpoints

- `GET /health/live` — process liveness
- `GET /health/ready` — database/readiness
- `GET /health` — overall dependency status
- `GET /markets`
- `GET /markets/1/depth`
- `GET /markets/1/trades?limit=50`
- `GET /orders` (user-specific via `X-User-ID`)
- `DELETE /orders/{order_id}` (owner only)
- `GET /accounts` (user-specific)
- `GET /ledger` (user-specific, includes `dimension`)

## Run tests

```bash
python -m pytest
python -m ruff check .
```

Tests require a dedicated PostgreSQL database via `TEST_DATABASE_URL` and
refuse to run against the demo `exchange` database. The suite covers:

- price-time priority and maker-price execution
- reservation, partial fills, cancel, and ledger entries
- idempotency replay and a concurrent same-key race
- database check constraints and overspend prevention
- transactional rollback + book rebuild after a simulated failure
- outbox enqueue, publish, retry, and max-attempt handling
- reconciliation of book, balances, and ledger
- property-based book invariants with Hypothesis

## Project layout

```text
app/
  api/          HTTP routes and dependencies
  core/         configuration
  db/           SQLAlchemy engine/session and pool settings
  domain/       models and API schemas
  services/     order orchestration, matching engine, outbox, lease,
                reconciliation, integrations
  workers/      standalone outbox publisher
migrations/     Alembic environment and revisions
tests/          unit, API, concurrency, outbox, geometry, reconciliation
```

## Design notes and limits

1. **Single writer.** A process-wide lock serializes mutations; the PostgreSQL
   advisory lease enforces one API instance per database. This is a cooperative
   lease, not a fencing token. Scale-out requires partitioning markets and
   assigning one matcher owner per partition.
2. **Derived order book.** The database is authoritative; the book is rebuilt on
   startup and after failures. It is not a durable event-sourced log.
3. **Transaction boundary.** Reservation, matching, settlement, ledger, and
   outbox commit together. A crash before commit leaves no partial state; a
   crash after commit leaves the outbox row for the worker to publish.
4. **Delivery semantics.** Outbox publishing is at-least-once. `event_id` is the
   deduplication key. A production system should add a consumer-side inbox table
   and dead-letter handling.
5. **Idempotency.** Scoped to `(user_id, idempotency_key)` with a request hash.
   A separate idempotency table would be needed to store full responses and
   handle requests still in progress.
6. **Concurrency.** Account rows are locked with `SELECT ... FOR UPDATE` in a
   deterministic `(user_id, asset)` order. The process lock remains the primary
   serializer for the single-writer design.
7. **Ledger.** Append-only audit trail with `BALANCE`/`LOCKED` dimensions.
   Fees, deposits/withdrawals, and reversal workflows are out of scope.
8. **Market depth.** Derived from the live in-memory book, with short-lived
   Redis caching for default reads.
9. **Messaging.** RabbitMQ is used through the outbox worker. Redis and broker
   outages degrade gracefully; the database stays authoritative.
10. **Auth.** `X-User-ID` is a demo identity header only. Never expose this as a
    real exchange API.

## Suggested scale-out path

1. Partition by `market_id` and assign one matching owner per market/partition.
2. Replace the process lock with a durable command queue keyed by market.
3. Persist a command/event log or snapshots for deterministic replay.
4. Add fencing tokens to reject writes from a stale leader.
5. Make consumers idempotent with an inbox table.
6. Add metrics (orders/sec, match latency, book depth, outbox lag) and
   load-test with one worker per partition.

## Interview questions this project answers

- Why a matching engine instead of querying orders in PostgreSQL?
- How is price-time priority implemented?
- Why lock funds before matching, and how are partial fills settled?
- How do you prevent duplicate orders on client retries?
- How do two concurrent requests avoid spending the same balance?
- What happens if the database commits but RabbitMQ is unavailable?
- How do you recover the in-memory book after a crash?
- How would you scale the matcher across markets or instances?
- Why is a process-wide `RLock` not enough, and what replaces it?
- How do you prove balances and the book are correct after failures?
