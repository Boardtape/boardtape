# ADR-0002: Job backend and the SQLite connection policy

- **Status:** accepted (2026-12-04). The leasing and SSE spike passed (2026-12-05).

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

**Outcome (2026-12-05): passed. No lock errors, every job completed exactly once (each ran once, except the killed one, which ran twice), no lease was lost, and every killed lease was reclaimed, never before it ran out.**

*Harness.* `scripts/spikes/sqlite_leasing.py` runs everything in separate processes on one SQLite file, through `boardtape.db.engine.create_engine` and its policy:

- **Workers** lease on an `immediate()` connection: `SELECT` the first queued or expired job, `UPDATE` it to running with a 3 s lease, and log a `leased` event, all in one `BEGIN IMMEDIATE`. A job runs for 10–500 ms (5 % run 1.5–3 s, so heartbeats happen). It writes a `progress` event every 100 ms and heartbeats every second. It heartbeats and completes with an `UPDATE … WHERE lease_owner = me AND status = 'running' AND lease_expires >= now`, so a worker whose lease ran out can neither extend it nor finish the job, and it records a row in `completions` only if that update hit the job. An idle worker polls every 25–75 ms. Each worker saves its counters when it starts and after every lease, job and lock error, so a killed worker loses only the progress-write and heartbeat timings of the job it was running.
- **The API process** (FastAPI with `EventSourceResponse`, under uvicorn) has one task that reads new `job_events` every 50 ms and fans them out to every SSE stream. So streams never hold a database connection (ADR-0006, "SSE and the pool"). It also serves `GET /summary`, a `GROUP BY` over `jobs`, and counts any error in the poll task or in `/summary`.
- **Clients** (httpx, in their own process) keep M SSE streams open and call `/summary` every 200 ms, with a 5 s read timeout. The workers start once every stream is open.
- **Every run** queues an 8-second job first and SIGKILLs the worker that leases it 1.5 s into it, after its first heartbeat, so its lease runs out about 4 s after it was taken. A replacement worker starts at once, so N workers compete for the whole run.
- **A run passes** only if: no transaction failed with `database is locked`; every job completed exactly once, every job but the killed one ran exactly once (`attempts = 1`) and the killed one exactly twice, finished by another worker; no worker lost a lease; the killed job was not leased again before its lease ran out; every worker but the killed one exited cleanly and saved its counters; every client received every event; the API counted no errors; and the clients' `/summary` reads all succeeded, at least half as many as the run's length allows.

*Results* (Apple M5, macOS, APFS, 301 jobs per run, about 2,000 events per run, latencies in ms):

| Workers | SSE clients | Run | Lock errors | Ran once / lost leases | Lease p50 / p99 / max | Complete p99 / max | Heartbeat p99 / max | Progress write p99 / max | SSE delivery p50 / p99 / max | `/summary` p99 | Killed job reclaimed: after its lease ran out (after the kill) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 10 | 65 s | 0 | 300 / 0 | 1.7 / 5.6 / 8.4 | 4.8 / 7.3 | 4.5 / 4.5 | 4.0 / 6.3 | 32 / 57 / 60 | 7.4 | 2.21 s (4.7 s) |
| 2 | 50 | 65 s | 0 | 300 / 0 | 1.5 / 3.8 / 5.4 | 4.5 / 14.8 | 4.5 / 4.5 | 3.8 / 14.5 | 34 / 60 / 65 | 15.2 | 2.23 s (4.7 s) |
| 4 | 10 | 33 s | 0 | 300 / 0 | 1.6 / 7.4 / 13.7 | 4.5 / 18.8 | 5.0 / 5.0 | 5.4 / 18.1 | 29 / 57 / 70 | 6.3 | 0.12 s (2.6 s) |
| 4 | 50 | 33 s | 0 | 300 / 0 | 1.4 / 6.2 / 32.2 | 5.8 / 11.2 | 3.3 / 3.3 | 3.6 / 17.8 | 36 / 62 / 79 | 22.1 | 0.01 s (2.5 s) |
| 8 | 10 | 17 s | 0 | 300 / 0 | 1.6 / 7.3 / 50.3 | 7.6 / 26.5 | 5.8 / 5.8 | 11.2 / 20.0 | 30 / 57 / 65 | 15.3 | 0.02 s (2.5 s) |
| 8 | 50 | 17 s | 0 | 300 / 0 | 1.1 / 12.7 / 15.7 | 9.6 / 18.4 | 5.6 / 5.6 | 5.6 / 25.7 | 32 / 59 / 81 | 15.6 | 0.01 s (2.5 s) |

"Lease" counts only polls that claimed a job (302 per run: 301 jobs plus the killed job's second lease). Polls that found nothing are timed apart (p99 at most 18.6 ms). Heartbeats are few (38 per run), so their p99 is their max.

- **No lock errors.** No transaction waited anywhere near the 5 s busy timeout: the slowest write of any kind took 50 ms.
- **Exactly once.** Every job completed once. Every job but the killed one ran once, the killed one twice, and no worker lost a lease. Every client received every event.
- **Reclaimed.** In each run the killed worker's job was leased again by another worker, never before its lease ran out, and finished on its second attempt. It goes to the first worker free once the lease has run out: with 4 or 8 workers that was within 0.12 s, with 2 it was 2.2 s, because both live workers were busy with other jobs until then.
- **SSE latency is mostly the poll interval.** Delivery is 29–36 ms at the median: the 50 ms poll accounts for about 25 ms of that. In Phase 1 the worker runs in the server's process (one process on SQLite, with concurrent tasks; see Consequences) and publishes events in memory, so the poll goes away on SQLite.

*Review of the harness.* A first version of these results (same day) counted polls that found no job as leases, dropped the killed worker's counters (SIGKILL skipped its final write), and could not fail on a job run twice. The harness was fixed and re-measured. A second review made a heartbeat or completion after the lease ran out fail, kills the worker after its first heartbeat, times the reclaim from the lease's expiry, and fails a run on any API error or too few `/summary` reads; the table above is from that version. The conclusions did not change.

*Limits.* The spike ran several worker processes, so it contended harder than a Phase 1 SQLite deployment, which runs one. This was macOS on a fast SSD, where SQLite's `fsync` is cheaper than on a Raspberry Pi's SD card or USB disk, and the jobs table had 301 rows. Expect higher write latencies on a Pi. The slowest transaction was still about 100 times shorter than the 5 s busy timeout, so there is plenty of room.
