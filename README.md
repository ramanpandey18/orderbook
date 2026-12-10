# Mini Exchange (Educational Project)

A small **limit-order exchange** built with FastAPI, PostgreSQL, SQLAlchemy,
Redis, and RabbitMQ. It covers order submission, price-time-priority matching,
fund reservation, trade settlement, cancellation, market depth, recent trades,
and an append-only ledger.

> **Safety and scope:** this is a learning/interview project. Do not use it for
> real money or production trading. Authentication uses JWT access tokens and
> rotating refresh tokens; balances come from self-service demo deposits. The
> matching book is in memory and runs with exactly one API worker. The old
> `X-User-ID` identity header is available only when
> `ALLOW_DEMO_IDENTITY=true`.

## Trading philosophy (personal notes)

> Personal trading notes, moved here from the `dsa-practice` README. They are
> context for why this exchange project exists — **not financial advice**, and
> not a strategy implemented by this codebase (this project is the matching
> engine, ledger, and APIs described below).

### Core Strategy

- Trade counter-trend rallies only
  - Short rallies in bear markets
  - Buy pullbacks in bull markets
- Buy heavily during bear markets (accumulation)
- Sell aggressively during bull markets (distribution)

### Market Cycle Awareness

- Bull markets typically follow Bitcoin halving years
- Bear markets usually begin after the bull year (mid-cycle)
- Use this cycle timing for both accumulation and distribution decisions

### Portfolio Rules

- Treat BTC & ETH as core savings — never sell all
- Everything else is for trading

### Life & Markets Philosophy

Treat altcoins as opportunities only. Buy low, sell high. Perhaps.

### My Strategy: "Cycle-Aligned Swing Trade"

The core idea is simple — the cycle tells you the bias, the chart tells you the entry.

#### Layer 2 — The Only Setup You Need to Learn

"Support Retest Long" / "Resistance Retest Short"

This is the most reliable, beginner-friendly swing setup that works beautifully on BTC and ETH.

For a Long (in bull cycle):

1. BTC/ETH makes a move up, then pulls back
2. Price comes back to a known support level (previous high, round number, demand zone)
3. RSI cools down to 40–50 range (not oversold, just reset)
4. Price shows a rejection candle at support (hammer, engulfing, pin bar)
5. Enter. Stop loss just below support. Target: previous high or next resistance.

For a Short (in bear cycle): Mirror image — price bounces to resistance, RSI hits 55–65, rejection candle, enter short.

#### Layer 3 — Your 3 Confirmation Checklist

Before entering ANY trade, all 3 must be true:

1. Cycle agrees — bias matches your trade direction
2. Price is at a level — support for long, resistance for short. Not in the middle of nowhere
3. RSI confirms — not overbought on a long entry, not oversold on a short entry

If even one is missing, you skip the trade. This is your filter against impulse trades.

## What this version guarantees

- **One transaction per command:** reservation, matching, settlement, order
  state, ledger rows, and outbox events commit together. Any failure rolls
  back and rebuilds the in-memory book from the database.
- **Atomic idempotency:** `Idempotency-Key` plus a request hash and a unique
  constraint. Retries with the same payload return the original order; the
  same key with a different payload returns `409`.
- **Idempotent deposits:** `POST /accounts/{asset}/deposits` requires an
  `Idempotency-Key`, validates the amount and supported asset, locks the
  account row, updates the balance and ledger in one transaction, and emits a
  `DepositCompleted` outbox event.
- **Authentication:** Argon2id password hashes, short-lived JWT access tokens,
  rotating refresh tokens with reuse detection, and `token_version`-based
  revocation (`/auth/logout-all`).
- **Admission control:** per-user and per-IP token buckets. Redis provides a
  shared limiter across instances with an in-process fallback when Redis is
  unavailable. Denials return `429` with `Retry-After` and `RateLimit-*`.
- **Observability:** structured JSON logs with request IDs, plus Prometheus
  metrics for HTTP latency, auth outcomes, rate-limit decisions, orders,
  trades, and outbox delivery.
- **Database-enforced invariants:** non-negative balances, `locked <= balance`,
  valid order/trade sides and statuses, `0 <= remaining_qty <= quantity`, and
  ledger dimensions.
- **Transactional outbox:** events are written in the business transaction and
  published by a separate worker with retries and backoff. Event types are
  `OrderPlaced`, `OrderUpdated` (a resting order changed after a trade),
  `TradeExecuted`, `MarketUpdated`, `OrderCancelled`, and `DepositCompleted`.
  Delivery is at-least-once; consumers deduplicate on `event_id`.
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

## Bootstrap data and funding

The API seeds only the `BTC-INR` market. It does not create users or balances.

### Register

```bash
curl -X POST http://localhost:8000/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"name":"Alice","email":"alice@example.com","password":"strong-pass-123"}'
```

### Authenticate

```bash
TOKEN=$(curl -s -X POST http://localhost:8000/auth/token \
  -H 'Content-Type: application/json' \
  -d '{"email":"alice@example.com","password":"strong-pass-123"}' \
  | python -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')
```

Use `Authorization: Bearer $TOKEN` on protected endpoints. Access tokens expire
after 15 minutes; rotate the refresh token at `/auth/refresh`.

### Deposit demo funds

Deposits are self-service and require an `Idempotency-Key`:

```bash
curl -X POST http://localhost:8000/accounts/INR/deposits \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Idempotency-Key: deposit-inr-001' \
  -d '{"amount":"10000000"}'

curl -X POST http://localhost:8000/accounts/BTC/deposits \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Idempotency-Key: deposit-btc-001' \
  -d '{"amount":"10"}'
```

Deposits are demo-only and do not represent real funds. They are recorded as
`DEPOSIT` ledger entries and published as `DepositCompleted` events.

## API

### Place a limit order

```bash
curl -X POST http://localhost:8000/markets/1/orders \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Idempotency-Key: buy-btc-001' \
  -d '{"side":"BUY","qty":"0.1","price":"100000"}'
```

### Place an ask as a second user

Register, fund, and log in a second user:

```bash
curl -X POST http://localhost:8000/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"name":"Bob","email":"bob@example.com","password":"strong-pass-123"}'

BOB_TOKEN=$(curl -s -X POST http://localhost:8000/auth/token \
  -H 'Content-Type: application/json' \
  -d '{"email":"bob@example.com","password":"strong-pass-123"}' \
  | python -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')

curl -X POST http://localhost:8000/accounts/BTC/deposits \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $BOB_TOKEN" \
  -H 'Idempotency-Key: bob-btc-001' \
  -d '{"amount":"1"}'

curl -X POST http://localhost:8000/markets/1/orders \
  -H 'Content-Type: application/json' -H "Authorization: Bearer $BOB_TOKEN" \
  -d '{"side":"SELL","qty":"0.05","price":"99000"}'
```

### Other endpoints

- `GET /health/live` — process liveness
- `GET /health/ready` — database/readiness
- `GET /health` — overall dependency status
- `GET /metrics` — Prometheus exposition format
- `POST /auth/register`, `POST /auth/token`, `POST /auth/refresh`
- `POST /auth/logout`, `POST /auth/logout-all`, `GET /auth/me`
- `GET /markets` (public)
- `GET /markets/1/depth` (public)
- `GET /markets/1/trades?limit=50` (public)
- `GET /orders` (user-specific)
- `DELETE /orders/{order_id}` (owner only)
- `GET /accounts` (user-specific)
- `POST /accounts/{asset}/deposits` (user-specific, requires `Idempotency-Key`)
- `GET /ledger` (user-specific, includes `dimension`)

## Authentication and rate limiting

Authentication:

- Passwords are hashed with Argon2id. Unknown emails still perform a dummy
  verification to reduce user-enumeration timing signals.
- Access tokens are HS256 JWTs containing `sub`, `role`, `token_version`, `jti`,
  `iss`, `aud`, and `exp`. Set `JWT_SECRET` outside local development.
- Refresh tokens are stored as SHA-256 hashes. Rotation is atomic under a row
  lock. Reusing a rotated token revokes the whole token family.
- `/auth/logout-all` bumps `users.token_version`, invalidating every access
  token immediately.
- `X-User-ID` is accepted only when `ALLOW_DEMO_IDENTITY=true` (the test suite
  uses this for legacy cases). It is disabled by default.

Rate limiting uses token buckets:

- Order and deposit writes: per-user, default 10/s with burst 20.
- Authenticated reads: per-user, default 100/s with burst 200.
- Public reads and auth endpoints: per-IP; auth also keys by email.
- `RATE_LIMIT_BACKEND=auto` uses a Redis Lua script for atomic refill/consume
  with Redis server time, then falls back to a per-process limiter if Redis is
  unavailable. Set `memory` to force the fallback.
- Limiter keys are separate from cache keys; a dedicated Redis instance or
  non-evicting policy is recommended in production.

## Logging and metrics

- Every HTTP response includes `X-Request-ID`. An inbound `X-Request-ID` is
  echoed; otherwise one is generated. The same id is attached to every log
  record produced while handling the request.
- Logging uses Python's standard `logging` module with `logging.basicConfig`.
  Logs are plain text by default with the custom format
  `%(asctime)s | %(levelname)-8s | %(name)s | request_id=%(request_id)s | %(message)s`.
  Set `LOG_FORMAT` to override it, `LOG_LEVEL` to control verbosity
  (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`), and `LOG_JSON=true` for
  structured JSON output.
- All logs are written to stdout, so inside Docker they are visible with
  `docker compose logs -f api` and `docker compose logs -f worker`.
  Health and metrics endpoints are excluded from request logs to avoid scrape
  noise.
- `GET /metrics` exposes:
  - `exchange_http_requests_total` and
    `exchange_http_request_duration_seconds` by method and route template
  - `exchange_http_in_flight_requests`
  - `exchange_auth_attempts_total` by action and result
  - `exchange_rate_limit_decisions_total` by scope, decision, and backend
  - `exchange_order_placements_total` (status at placement time),
    `exchange_order_fills_total`, `exchange_order_cancellations_total`
  - `exchange_trades_total`, `exchange_deposits_total`
  - `exchange_outbox_events_total`, `exchange_outbox_pending_events`
- The API computes outbox pending depth from PostgreSQL at scrape time, so it is
  accurate even though the publisher runs in a separate process.
- The outbox worker exposes its own metrics on `WORKER_METRICS_PORT` (default
  `9101`) for publish/retry/failure counters.
- HTTP and business metrics are process-local. The API runs one worker, so this
  is exact for the current deployment. Scale-out requires Prometheus
  multiprocess mode or scraping each instance separately.
- The metrics endpoint is unauthenticated for local use; keep it on an internal
  listener or protect it at the gateway in production.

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
5. **Idempotency.** Orders use `(user_id, idempotency_key)` with a request hash.
   Deposits use a dedicated `deposits` table with a unique
   `(user_id, idempotency_key)` constraint, so retries return the original
   deposit and a different payload returns `409`.
6. **Concurrency.** Account rows are locked with `SELECT ... FOR UPDATE` in a
   deterministic `(user_id, asset)` order. The process lock remains the primary
   serializer for the single-writer design.
7. **Ledger.** Append-only audit trail with `BALANCE`/`LOCKED` dimensions.
   Self-service demo deposits are included; real payment integration,
   withdrawals, fees, and reversal workflows are out of scope.
8. **Market depth.** Derived from the live in-memory book, with short-lived
   Redis caching for default reads.
9. **Messaging.** RabbitMQ is used through the outbox worker. Redis and broker
   outages degrade gracefully; the database stays authoritative.
10. **Auth.** Access tokens are stateless; revocation relies on `token_version`.
    Refresh rotation uses row locks, but a crashed request between revoke and
    insert could force a re-login. Add asymmetric signing and JWKS if other
    services need to verify tokens without sharing `JWT_SECRET`.
11. **Rate limiting.** Token buckets are approximate admission control, not a
    fairness guarantee. The single matching writer still needs bounded queues
    and backpressure. If Redis evicts limiter keys, limits under-count, so keep
    them on a non-evicting instance in production.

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
- How do you revoke a JWT before it expires?
- How do you make a rate limiter correct across multiple API instances?
