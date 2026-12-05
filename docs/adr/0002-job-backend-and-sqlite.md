# ADR-0002: Job backend and the SQLite connection policy

- **Status:** accepted (2026-12-04). The leasing and SSE spike is pending.

## Context

Downloads, probes, renditions and player notifications are long-running jobs, and there aren't many of them. They must:

- survive restarts;
- be visible and retryable in the UI;
- depend on each other: a setlist import waits on its recording's download.

The prototype used the filesystem as its queue (`incoming/.pending|.processed|.failed`) and serialised work with `flock`.

We looked at three options and rejected them:

- **Procrastinate** is PostgreSQL-only.
- **APScheduler 4** is still a pre-release that warns against production use.
- **Broker-based queues** (Redis/RQ, Celery) would add containers to a homelab install that otherwise needs exactly one.

## Decision

**Our own durable `jobs` table behind a `JobBackend` protocol.**

- **Columns:** status, attempts, `run_after`, priority, `dedupe_key`, `depends_on`, progress, heartbeat, `lease_owner`, and a structured `error{code, message, hint, retryable}`.
- **Phase 1** ships only the database implementation. HTTP leasing for remote workers comes in Phase 2.
- **Scheduler:** an in-app tick loop over a `schedules` table, with cron expressions parsed by `cronsim`.
- **Events:** in-process pub/sub on SQLite, PostgreSQL `LISTEN/NOTIFY` in the cloud. The live Activity view uses FastAPI's native SSE.

**Leasing:**

- **PostgreSQL:** `SELECT … FOR UPDATE SKIP LOCKED`.
- **SQLite:** one process, with leases taken under `BEGIN IMMEDIATE`.

**SQLite connection policy.** `boardtape.db.engine` applies these settings to every SQLite connection, from a `connect` hook on `engine.sync_engine` (required for aiosqlite):

| Setting | Effect |
|---|---|
| `PRAGMA busy_timeout=5000` | A writer waits up to 5 s instead of failing at once with `database is locked`. Set first, so the other connect-time pragmas wait too. They are also retried for up to 5 s: two processes switching a new file to WAL at once deadlock, and SQLite reports that immediately. |
| `PRAGMA journal_mode=WAL` | Readers (API, SSE) never block the writer. |
| `PRAGMA foreign_keys=ON` | SQLite only enforces foreign keys when asked. Set at connect time: SQLite ignores it inside a transaction. |
| `dbapi_connection.isolation_level = None` | Stops the driver emitting its own implicit `BEGIN`, so SQLAlchemy controls it. Applied again on every pool checkout: after a connection has used a per-connection `execution_options(isolation_level=...)` (such as `AUTOCOMMIT`), returning it to the pool resets the DBAPI isolation level to the dialect default (`""` for pysqlite/aiosqlite), which would bring the implicit `BEGIN` back. |

A `begin` hook then sends the transaction's `BEGIN`:

- deferred by default;
- `BEGIN IMMEDIATE` on connections marked with `execution_options(sqlite_begin="IMMEDIATE")`. The `boardtape.db.engine.immediate()` helper marks them;
- nothing at all on connections with `execution_options(isolation_level="AUTOCOMMIT")` (or an engine created with it), so statements that refuse to run in a transaction, such as `VACUUM`, work there.

Lease acquisition always uses `immediate()`, so it takes the write lock *before* reading candidate jobs. Two workers can then never select the same job and then collide when they upgrade to a write lock. The mark belongs to the connection, not to one transaction: every transaction that connection begins afterwards is `IMMEDIATE` too, until it is closed (or reset with `sqlite_begin="DEFERRED"`). Leasing therefore uses its own short-lived connection.

**Migrations run with foreign keys off.** Alembic's batch mode (`render_as_batch`, needed for most `ALTER`s on SQLite) rebuilds a table by copying it and dropping the original. With foreign keys on, that `DROP` fires `ON DELETE CASCADE` on every child row (or fails the migration). So `boardtape.db.migrate`:

- opens its own engine with `create_engine(url, foreign_keys=False)`; given the app's engine or a connection instead, it switches the pragma off on the raw DBAPI connection before any transaction starts, and back on afterwards (that connection returns to a shared pool);
- runs the whole command in one transaction, handing the connection to `env.py` through `config.attributes["connection"]` (Alembic's connection-sharing recipe; `upgrade_async()` and friends make this usable from inside a running event loop);
- runs `PRAGMA foreign_key_check` before committing, and rolls everything back if it reports any row;
- serialises concurrent runs instead of failing the second: on SQLite the migration transaction starts with `BEGIN IMMEDIATE` (it waits up to the 5 s busy timeout, so a run that waits on a longer migration fails with `database is locked` and can be retried); on PostgreSQL it takes a transaction-scoped advisory lock (`boardtape.db.migrate.MIGRATION_LOCK_ID`), released at commit or rollback. It polls for the lock (`pg_try_advisory_xact_lock`) rather than blocking the event loop, prints "waiting for another migration to finish (pid N)" once, and waits with no time limit, because a long data migration is legitimate;
- refuses a database at a revision it doesn't know, which a newer Boardtape wrote, with a one-line message instead of Alembic's "Can't locate revision". `serve` refuses it too, and warns when the database is behind.

Upgrades, backups, downgrades and the rules for writing migration revisions are in [Database](../database.md).

## Consequences

- **SQLite deployments run one worker process.** It can run concurrent tasks. Several workers need PostgreSQL, or the Phase 2 HTTP leasing.
- **Jobs and their history live in the database.** The prototype's filesystem queue states map onto job statuses, and "pending" becomes a job waiting on a dependency.

**Already covered by tests** (`packages/server/tests/test_engine.py`):

- the pragmas are applied, and foreign keys are enforced;
- a `BEGIN IMMEDIATE` lease blocks a second leaser, which fails cleanly with `database is locked` once its busy timeout expires, while a deferred reader is not blocked;
- four concurrent async workers claim 40 jobs with no job claimed twice;
- `immediate()` sticks for every later transaction on its connection;
- `VACUUM` works under `AUTOCOMMIT`, and the DBAPI isolation level is `None` again after a connection has been returned to the pool and checked out;
- an engine created with `isolation_level="AUTOCOMMIT"` sends no `BEGIN`, so `VACUUM` works there;
- `immediate()` is a no-op on PostgreSQL (checked against Postgres 17 in CI).

`packages/server/tests/test_migrations.py` covers the migration side: a batch rebuild of a parent table keeps its `ON DELETE CASCADE` children, a migration that leaves a dangling foreign key is rolled back, and `upgrade_async()` runs from inside an event loop with a URL, the app's engine (whose foreign keys are back on afterwards) or a connection. Two `upgrade head` processes started at once both succeed and end at head, on SQLite (a fresh file and an existing database) and on PostgreSQL.

## Phase 0 spike: SQLite leasing and SSE

**Question.** Does the policy hold up in realistic conditions?

- Several workers, in separate processes, contend on one SQLite file.
- SSE readers poll or stream job events at the same time.
- The API serves reads throughout.

We want zero `database is locked` errors, no double-claimed jobs, and bounded latency.

**Method.**

1. Write a prototype `jobs` table with a lease, heartbeat and expiry.
2. Run N worker processes (2, 4, 8), each leasing, heartbeating every second and completing jobs that last 10–500 ms.
3. Have M SSE clients (10, 50) stream `job_events` from FastAPI's `EventSourceResponse`.
4. Kill a worker mid-job, to check that its lease expires and the job is reclaimed.

**Pass criteria:**

- no lock errors under the 5 s busy timeout;
- every job completes exactly once;
- p99 lease latency and SSE delivery latency are recorded;
- expired leases are reclaimed.

**Outcome:** _pending._
