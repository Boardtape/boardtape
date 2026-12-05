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

Lease acquisition always uses `immediate()`, so it takes the write lock *before* reading candidate jobs. Two workers can then never select the same job and then collide when they upgrade to a write lock. The mark belongs to the connection, not to one transaction: every transaction that connection begins afterwards is `IMMEDIATE` too, until it is closed (or reset with `sqlite_begin="DEFERRED"`). Leasing therefore uses its own short-lived connection. Heartbeats and completions use `immediate()` too, and every lease write reads the clock only once the write lock is held: a heartbeat that waited for the lock could otherwise extend a lease that ran out while it waited. Each is an `UPDATE … WHERE lease_owner = me AND status = 'running' AND lease_expires >= now`, so a worker that outlived its lease can neither extend it nor finish the job (checked by the spike below).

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

**Outcome (2026-12-05): passed. No lock errors; every job completed exactly once (each ran once, except the two fault jobs, which ran twice); a worker that outlived its lease could neither extend it nor finish the job; and every lost lease was reclaimed, never before it ran out.**

*Harness.* `scripts/spikes/sqlite_leasing.py` runs everything in separate processes on one SQLite file, through `boardtape.db.engine.create_engine` and its policy:

- **Workers** run every write in `BEGIN IMMEDIATE` (an `immediate()` connection) and read the clock only once they hold the write lock, so a wait for the lock can neither extend an expired lease nor shorten a new one. A lease is one such transaction: `SELECT` the first queued or expired job, `UPDATE` it to running with a 3 s lease, and log a `leased` event. A job runs for 10–500 ms (5 % run 1.5–3 s, so heartbeats happen). It writes a `progress` event every 100 ms and heartbeats every second. It heartbeats and completes with an `UPDATE … WHERE lease_owner = me AND status = 'running' AND lease_expires >= now`, and logs the heartbeat or records a row in `completions` only if that update hit the job. An idle worker polls every 25–75 ms. Each worker saves its counters when it starts and after every lease, job and lock error, so a killed worker loses only the progress-write and heartbeat timings of the job it was running.
- **The API process** (FastAPI with `EventSourceResponse`, under uvicorn) has one task that reads new `job_events` every 50 ms and fans them out to every SSE stream. So streams never hold a database connection (ADR-0006, "SSE and the pool"). It also serves `GET /summary`, a `GROUP BY` over `jobs`, and counts any error in the poll task or in `/summary`.
- **Clients** (httpx, in one process with one event loop) keep M SSE streams open and call `/summary` every 200 ms; a read that takes over 5 s in all fails. The workers start once every stream is open. SSE delivery is timed from the event's timestamp, taken by the worker under the write lock just before it commits, to the client parsing it, so it includes the commit, the 50 ms poll and the client's event-loop lag.
- **Every run** queues two 8-second fault jobs first:
  - **Killed.** The worker that leases the first is SIGKILLed 0.5 s after its first heartbeat, so its lease runs out about 4 s after it was taken. A replacement worker starts at once, so N workers compete for the whole run.
  - **Stalled.** The worker that leases the second freezes for 5 s between two transactions (a blocking sleep, as a stuck event loop would), longer than its lease, then carries on. With 2 workers nobody is free to reclaim the job while it is frozen, so it meets its own expired, unclaimed lease; with more, another worker has already taken it. Either way it must lose the lease. It may then lease the job again itself, as a new attempt.
  - A job leased a third time aborts the run at once, as does a run that overruns; an aborted run is recorded as failed. The harness needs at least 2 workers.
- **A run passes** only if: no transaction failed with `database is locked`; every job completed exactly once (completion rows, `done` jobs and the workers' own counts agree), every job but the fault jobs ran exactly once (`attempts = 1`) and each fault job exactly twice; the killed job was finished by another worker; only the stalled worker lost a lease, exactly once; neither fault job was leased again before its lease ran out; every worker but the killed one exited cleanly and saved its counters; every client received exactly the database's events, by id and in order; the API counted no errors; and the clients' `/summary` reads made while the workers ran all succeeded, at least half as many as the run's length allows.

*Results* (Apple M5, macOS, APFS, 302 jobs per run, about 2,150 events per run, latencies in ms):

| Workers | SSE clients | Run | Lock errors | Ran once / lost leases | Lease p50 / p99 / max | Complete p99 / max | Heartbeat p99 / max | Progress write p99 / max | SSE delivery p50 / p99 / max | `/summary` p99 | Killed job leased again, after its lease ran out | Stalled job leased again, after its lease ran out (by) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2 | 10 | 73 s | 0 | 300 / 1 | 1.7 / 3.8 / 17.6 | 4.4 / 5.3 | 5.7 / 5.7 | 5.0 / 11.5 | 31 / 56 / 63 | 6.8 | 1.68 s | 2.63 s (itself) |
| 2 | 50 | 73 s | 0 | 300 / 1 | 1.6 / 4.3 / 22.5 | 6.8 / 9.1 | 10.8 / 10.8 | 5.8 / 41.6 | 34 / 61 / 128 | 14.3 | 1.67 s | 2.73 s (itself) |
| 4 | 10 | 37 s | 0 | 300 / 1 | 1.7 / 4.9 / 6.1 | 6.9 / 12.4 | 3.2 / 3.2 | 4.8 / 14.6 | 32 / 56 / 58 | 6.7 | 0.18 s | 0.64 s (another) |
| 4 | 50 | 37 s | 0 | 300 / 1 | 1.4 / 3.4 / 8.1 | 3.5 / 6.3 | 3.5 / 3.5 | 3.6 / 11.6 | 35 / 59 / 65 | 15.8 | 0.19 s | 0.64 s (another) |
| 8 | 10 | 19 s | 0 | 300 / 1 | 1.7 / 8.0 / 28.3 | 6.8 / 25.1 | 17.8 / 17.8 | 7.5 / 27.3 | 33 / 56 / 63 | 7.8 | 0.01 s | 0.03 s (another) |
| 8 | 50 | 19 s | 0 | 300 / 1 | 1.1 / 7.7 / 28.6 | 4.8 / 5.1 | 17.3 / 17.3 | 4.5 / 26.8 | 33 / 56 / 62 | 14.1 | 0.05 s | 0.13 s (another) |

"Lease" counts only polls that claimed a job (304 per run: 302 jobs plus each fault job's second lease). Polls that found nothing are timed apart (p99 at most 5.3 ms). Heartbeats are few (47 per run), so their p99 is their max. The one lost lease per run is the stalled worker's.

- **No lock errors.** No transaction waited anywhere near the 5 s busy timeout: the slowest write of any kind took 42 ms.
- **Exactly once.** Every job completed once. Every job but the two fault jobs ran once, each fault job twice. Every client received every event, in order.
- **Fenced.** In every run the stalled worker woke up to a lease it no longer held and lost it, writing nothing more for that attempt. With 2 workers nobody had been free to take the job, so its own expired lease stopped it; it then leased the job again itself. With 4 and 8, another worker had already taken it.
- **Reclaimed.** Neither fault job was leased again before its lease ran out, and both finished on their second attempt. A lost lease goes to the first worker free once it has run out: with 4 or 8 workers that was within 0.2 s for the killed job; with 2 it took 1.7 s, because the only other worker was busy.
- **SSE latency is mostly the poll interval.** Delivery is 31–35 ms at the median: the 50 ms poll accounts for about 25 ms of that. In Phase 1 the worker runs in the server's process (one process on SQLite, with concurrent tasks; see Consequences) and publishes events in memory, so the poll goes away on SQLite.

*Review of the harness.* A first version of these results (same day) counted polls that found no job as leases, dropped the killed worker's counters (SIGKILL skipped its final write), and could not fail on a job run twice. The harness was fixed and re-measured. A second review made a heartbeat or completion after the lease ran out fail, timed the reclaim from the lease's expiry, and failed a run on any API error or too few `/summary` reads. A third found that no worker ever outlived its lease, so the fencing above was untested (removing it still passed), and that heartbeats and completions read the clock before waiting for the write lock. That review added the stalled job, moved every write into `BEGIN IMMEDIATE` with the clock read under the lock, and made the SSE check compare event ids. With each guard removed in turn, the harness now fails in the run that exercises it. The table above is from that version. The conclusions did not change.

*Limits.* The spike ran several worker processes, so it contended harder than a Phase 1 SQLite deployment, which runs one. This was macOS on a fast SSD, where SQLite's `fsync` is cheaper than on a Raspberry Pi's SD card or USB disk, and the jobs table had 302 rows. Expect higher write latencies on a Pi. The slowest transaction was still more than 100 times shorter than the 5 s busy timeout, so there is plenty of room.
