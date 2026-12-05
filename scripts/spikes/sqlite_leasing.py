# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Phase 0 spike: SQLite job leasing with concurrent SSE readers (ADR-0002).

Runs N worker processes against one SQLite file, through boardtape's engine and
its connection policy (WAL, busy_timeout=5000, foreign keys, BEGIN IMMEDIATE for
leases), while an API process streams job events over SSE to M clients and
serves reads. Every run injects two faults into two long jobs, queued first:

- the *victim*: its worker is SIGKILLed after its first heartbeat, to check
  that the lease expires and another worker finishes the job; a replacement
  worker starts at once, so N workers compete for (nearly) the whole run;
- the *stalled* job: its worker freezes (a blocking sleep between two
  transactions, as a blocked event loop would) for longer than the lease, then
  carries on: its next write must find the lease gone. Whether another worker
  reclaimed the job before the stall ended depends on how busy the others
  are; either way the stalled worker must lose.

Every worker write runs in ``BEGIN IMMEDIATE`` and reads the clock once it
holds the write lock, so a wait for the lock can neither extend an expired
lease nor shorten a new one, and event times are taken under the lock. Every
write for a job (heartbeat, progress, completion) is an ``UPDATE ... WHERE
FENCE``: it lands only while the writer holds an unexpired lease.

A live run reaches only some of those guards, so ``fence_check`` first tests
each one directly: for each fenced write, a row where exactly one condition
fails (and one where none does), and a lease that runs out while the write
waits for the lock. After each run, ``audit_fencing`` replays every job's
events: each fenced write must come from the lease holder, within its lease,
and no lease may be taken before the last one ran out.

A run passes when no transaction failed with "database is locked" (workers
and API alike), every job completed exactly once and ran once, except the two
fault jobs (twice each), only the stalled worker lost a lease (once), the
audit found nothing, neither fault job was reclaimed before its lease expired,
every worker but the victim exited cleanly, every SSE client got every event
(the same ids, in order), and every API read answered within 5 s. A job
leased a third time aborts the run at once. Workers save their counters and
samples after every lease, job and lock error, so a killed worker loses only
the progress and heartbeat timings of the job it was killed on. Needs at least two workers.

    .venv/bin/python scripts/spikes/sqlite_leasing.py --workers 2,4,8 --clients 10,50

Prints the fence check, then one JSON object per run, and writes them all to
--out; exits non-zero if any check or run failed. This is a spike
harness, not product code: the jobs table here is a prototype, not schema 0001.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import multiprocessing as mp
import os
import random
import signal
import socket
import sqlite3
import sys
import tempfile
import time
from collections.abc import AsyncIterable, AsyncIterator
from pathlib import Path
from typing import Any

LEASE_S = 3.0
HEARTBEAT_S = 1.0
IDLE_POLL_S = 0.05
PROGRESS_EVERY_S = 0.1
SSE_POLL_S = 0.05
VICTIM_JOB_MS = 8000
#: How long after the victim's first heartbeat its worker is killed (between beats).
KILL_AFTER_BEAT_S = 0.5
#: How long the stalled worker freezes: longer than its lease.
STALL_S = LEASE_S + 2.0
#: An API read slower than this counts as failed.
READ_TIMEOUT_S = 5.0
#: Upper bound for each orchestrator wait, so a broken run fails instead of hanging.
WAIT_S = 60.0


class RunFailed(Exception):
    """The harness could not complete a run; it is recorded as aborted."""


SCHEMA = """
CREATE TABLE jobs (
  id INTEGER PRIMARY KEY,
  status TEXT NOT NULL DEFAULT 'queued',      -- queued | running | done
  duration_ms INTEGER NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  lease_owner TEXT,
  lease_expires REAL,
  heartbeat_at REAL,
  progress_at REAL
);
CREATE INDEX jobs_claim ON jobs (status, lease_expires);
CREATE TABLE job_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER NOT NULL REFERENCES jobs (id),
  kind TEXT NOT NULL,                          -- leased | progress | heartbeat | done
  worker TEXT NOT NULL,
  at REAL NOT NULL
);
CREATE TABLE completions (
  job_id INTEGER NOT NULL REFERENCES jobs (id),
  worker TEXT NOT NULL,
  attempt INTEGER NOT NULL
);
"""


def url(path: Path) -> str:
    return f"sqlite+aiosqlite:///{path}"


def pct(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile, in ms (with fewer than 100 samples p99 is the max)."""
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(q * len(ordered)) - 1)] * 1000, 1)


def summary_ms(values: list[float]) -> dict[str, Any]:
    return {
        "n": len(values),
        "p50_ms": pct(values, 0.50),
        "p99_ms": pct(values, 0.99),
        "max_ms": round(max(values) * 1000, 1) if values else None,
    }


def setup(path: Path, jobs: int, seed: int) -> tuple[int, int]:
    """Create the database and queue the jobs. Returns the victim's and the stalled job's ids."""
    rng = random.Random(seed)
    con = sqlite3.connect(path)
    con.executescript("PRAGMA journal_mode=WAL;" + SCHEMA)
    # The victim goes first: it is leased at once, so the worker killed on it
    # has run nothing else, and its expired lease is reclaimed under full load.
    victim = con.execute("INSERT INTO jobs (duration_ms) VALUES (?)", (VICTIM_JOB_MS,)).lastrowid
    stalled = con.execute("INSERT INTO jobs (duration_ms) VALUES (?)", (VICTIM_JOB_MS,)).lastrowid
    rows = []
    for _ in range(jobs):
        # 5 % long jobs (1.5-3 s) so heartbeats happen; the rest 10-500 ms.
        long_job = rng.random() < 0.05
        rows.append((rng.randint(1500, 3000) if long_job else rng.randint(10, 500),))
    con.executemany("INSERT INTO jobs (duration_ms) VALUES (?)", rows)
    con.commit()
    con.close()
    assert victim is not None and stalled is not None
    return victim, stalled


# ---- worker process --------------------------------------------------------------


def save(stats: dict[str, Any], out: str) -> None:
    """Write the worker's stats atomically: a SIGKILL may come at any moment."""
    tmp = Path(out + ".tmp")
    tmp.write_text(json.dumps(stats))
    tmp.replace(out)


def new_stats() -> dict[str, Any]:
    samples = ("lease", "lease_empty", "complete", "heartbeat", "event")
    counters = {"lock_errors": 0, "lost_leases": 0, "completed": 0, "stalled": 0}
    return {k: [] for k in samples} | counters | {"lost_at": []}


def exit_with_parent() -> None:
    """Exit if the orchestrator dies (SIGKILLed: no cleanup reached this process)."""
    import threading

    parent = os.getppid()

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(1.0)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


#: Set by SIGUSR1: freeze before the next write (see STALL_S).
_stall = False


def _request_stall(*_: object) -> None:
    global _stall
    _stall = True


def worker_main(db: str, name: str, out: str) -> None:
    exit_with_parent()
    signal.signal(signal.SIGUSR1, _request_stall)
    stats = new_stats()
    try:
        asyncio.run(_worker(Path(db), name, stats, out))
    finally:
        save(stats, out)


# ---- lease statements (each runs in one BEGIN IMMEDIATE transaction: run_write) ----

#: A write for a job lands only while the writer holds an unexpired lease on it.
FENCE = "id = :id AND lease_owner = :w AND status = 'running' AND lease_expires >= :now"


async def run_write(engine: Any, stmt: Any, params: dict[str, Any]) -> Any:
    """Run ``stmt`` in one ``BEGIN IMMEDIATE`` transaction.

    ``stmt`` reads the clock itself: by then the write lock is held, so a wait
    for the lock can neither extend an expired lease nor shorten a new one.
    """
    from boardtape.db.engine import immediate

    async with engine.connect() as conn:
        conn = await immediate(conn)
        async with conn.begin():
            return await stmt(conn, params)


async def event(conn: Any, p: dict[str, Any]) -> None:
    """Log an event, at ``p["t"]`` (the statement's clock) or now."""
    from sqlalchemy import text

    await conn.execute(
        text("INSERT INTO job_events (job_id, kind, worker, at) VALUES (:id, :k, :w, :t)"),
        {**p, "t": p.get("t", time.time())},
    )


async def claim(conn: Any, p: dict[str, Any]) -> tuple[int, int, int] | None:
    from sqlalchemy import text

    p = {**p, "now": time.time()}  # the write lock is held: see run_write()
    row = (
        await conn.execute(
            text(
                "SELECT id, duration_ms, attempts FROM jobs WHERE status = 'queued'"
                " OR (status = 'running' AND lease_expires < :now) ORDER BY id LIMIT 1"
            ),
            p,
        )
    ).first()
    if row is None:
        return None
    await conn.execute(
        text(
            "UPDATE jobs SET status = 'running', lease_owner = :w,"
            " lease_expires = :now + :lease, heartbeat_at = :now, attempts = attempts + 1"
            " WHERE id = :id"
        ),
        {**p, "id": row[0]},
    )
    await event(conn, {"id": row[0], "k": "leased", "w": p["w"], "t": p["now"]})
    return row[0], row[1], row[2] + 1


async def beat(conn: Any, p: dict[str, Any]) -> int:
    from sqlalchemy import text

    now = time.time()
    result = await conn.execute(
        text(f"UPDATE jobs SET lease_expires = :now + :lease, heartbeat_at = :now WHERE {FENCE}"),
        {**p, "now": now},
    )
    if result.rowcount == 1:  # no event for a lease it no longer holds
        await event(conn, {**p, "k": "heartbeat", "t": now})
    return result.rowcount


async def progress(conn: Any, p: dict[str, Any]) -> int:
    """Progress is a column of the job (ADR-0002): fenced like every other job write."""
    from sqlalchemy import text

    now = time.time()
    result = await conn.execute(
        text(f"UPDATE jobs SET progress_at = :now WHERE {FENCE}"), {**p, "now": now}
    )
    if result.rowcount == 1:
        await event(conn, {**p, "k": "progress", "t": now})
    return result.rowcount


async def finish(conn: Any, p: dict[str, Any]) -> bool:
    from sqlalchemy import text

    now = time.time()
    result = await conn.execute(
        text(f"UPDATE jobs SET status = 'done', lease_owner = NULL WHERE {FENCE}"),
        {**p, "now": now},
    )
    if result.rowcount != 1:
        return False
    await conn.execute(
        text("INSERT INTO completions (job_id, worker, attempt) VALUES (:id, :w, :a)"), p
    )
    await event(conn, {**p, "k": "done", "t": now})
    return True


#: The fenced writes a worker makes while it holds a lease.
FENCED = {"heartbeat": beat, "progress": progress, "complete": finish}


async def _worker(db: Path, name: str, stats: dict[str, Any], out: str) -> None:
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    from boardtape.db.engine import create_engine, immediate

    engine = create_engine(url(db))
    save(stats, out)

    async def write(kind: str, stmt: Any, params: dict[str, Any]) -> Any:
        """Run one write (``run_write``); time it; count lock errors (and retry)."""
        global _stall
        if _stall and "id" in params:  # in a job, between transactions: no lock held
            _stall = False
            stats["stalled"] += 1
            async with engine.connect() as conn:
                conn = await immediate(conn)
                async with conn.begin():
                    await event(conn, {**params, "k": "stalled"})
            save(stats, out)
            time.sleep(STALL_S)  # noqa: ASYNC251 -- blocks the loop, as a stuck worker would
        while True:
            start = time.monotonic()
            try:
                result = await run_write(engine, stmt, params)
                if kind == "lease" and result is None:
                    kind = "lease_empty"  # a poll that found no job: not a lease
                stats[kind].append(time.monotonic() - start)
                return result
            except OperationalError as exc:
                if "locked" not in str(exc):
                    raise
                stats["lock_errors"] += 1
                save(stats, out)

    async def remaining() -> int:
        async with engine.connect() as conn:
            query = text("SELECT count(*) FROM jobs WHERE status != 'done'")
            return (await conn.execute(query)).one()[0]

    try:
        while True:
            claimed = await write("lease", claim, {"w": name, "lease": LEASE_S})
            if claimed is None:
                if await remaining() == 0:
                    break
                await asyncio.sleep(IDLE_POLL_S * (0.5 + random.random()))
                continue
            job_id, duration_ms, attempt = claimed
            save(stats, out)  # the lease sample survives a kill during the job
            p = {"id": job_id, "w": name, "lease": LEASE_S}
            deadline = time.monotonic() + duration_ms / 1000
            next_beat = time.monotonic() + HEARTBEAT_S
            lost_at = None
            while (now := time.monotonic()) < deadline:
                if now >= next_beat:
                    if await write("heartbeat", beat, p) != 1:
                        lost_at = "heartbeat"
                        break
                    next_beat = time.monotonic() + HEARTBEAT_S
                if await write("event", progress, p) != 1:
                    lost_at = "progress"
                    break
                await asyncio.sleep(min(PROGRESS_EVERY_S, max(0.0, deadline - time.monotonic())))
            if lost_at is None and not await write("complete", finish, {**p, "a": attempt}):
                lost_at = "complete"
            if lost_at is None:
                stats["completed"] += 1
            else:
                stats["lost_leases"] += 1
                stats["lost_at"].append(lost_at)
            save(stats, out)
    finally:
        await engine.dispose()


# ---- API process (SSE + reads) -----------------------------------------------------


def server_main(db: str, port: int) -> None:
    import uvicorn
    from fastapi import FastAPI
    from fastapi.sse import EventSourceResponse, ServerSentEvent
    from sqlalchemy import text

    from boardtape.db.engine import create_engine

    exit_with_parent()
    engine = create_engine(url(Path(db)))
    subscribers: set[asyncio.Queue[tuple[int, str]]] = set()
    errors = {"poll": 0, "summary": 0}

    async def poll() -> None:
        """One reader polls job_events and fans new rows out to every SSE client."""
        last = 0
        while True:
            try:
                async with engine.connect() as conn:
                    rows = (
                        await conn.execute(
                            text(
                                "SELECT id, job_id, kind, worker, at FROM job_events"
                                " WHERE id > :last ORDER BY id"
                            ),
                            {"last": last},
                        )
                    ).all()
            except Exception as exc:  # counted (the verdict needs none), never fatal
                errors["poll"] += 1
                print(f"poll failed: {exc!r}", file=sys.stderr)
                await asyncio.sleep(SSE_POLL_S)
                continue
            for row in rows:
                last = row[0]
                payload = json.dumps(
                    {"id": row[0], "job": row[1], "kind": row[2], "worker": row[3], "at": row[4]}
                )
                for queue in subscribers:
                    queue.put_nowait((row[0], payload))
            await asyncio.sleep(SSE_POLL_S)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        poller = asyncio.create_task(poll())
        yield
        poller.cancel()

    app = FastAPI(lifespan=lifespan)

    @app.get("/events", response_class=EventSourceResponse)
    async def events() -> AsyncIterable[ServerSentEvent]:
        queue: asyncio.Queue[tuple[int, str]] = asyncio.Queue()
        subscribers.add(queue)
        try:
            while True:
                event_id, payload = await queue.get()
                yield ServerSentEvent(raw_data=payload, id=str(event_id))
        finally:
            subscribers.discard(queue)

    @app.get("/subscribers")
    async def subscriber_count() -> int:
        return len(subscribers)

    @app.get("/errors")
    async def error_counts() -> dict[str, int]:
        return errors

    @app.get("/summary")
    async def summary() -> dict[str, int]:
        try:
            async with engine.connect() as conn:
                rows = (
                    await conn.execute(text("SELECT status, count(*) FROM jobs GROUP BY status"))
                ).all()
        except Exception:
            errors["summary"] += 1
            raise
        return {row[0]: row[1] for row in rows}

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


# ---- clients process ---------------------------------------------------------------


def clients_main(port: int, clients: int, out: str, stop: Any) -> None:
    Path(out).write_text(json.dumps(asyncio.run(_clients(port, clients, stop))))


async def _clients(port: int, clients: int, stop: Any) -> dict[str, Any]:
    import httpx

    base = f"http://127.0.0.1:{port}"
    delivery: list[float] = []
    reads: list[tuple[float, float]] = []  # (wall-clock start, seconds)
    received: list[list[int]] = [[] for _ in range(clients)]
    read_errors = 0
    last_arrival = time.monotonic()

    async def stream(index: int, http: httpx.AsyncClient) -> None:
        nonlocal last_arrival
        async with http.stream("GET", f"{base}/events") as response:
            async for line in response.aiter_lines():
                if line.startswith("data: "):
                    last_arrival = time.monotonic()
                    now = time.time()
                    event = json.loads(line[6:])
                    delivery.append(now - event["at"])
                    received[index].append(event["id"])

    async def reader(http: httpx.AsyncClient) -> None:
        nonlocal read_errors
        while True:
            wall, start = time.time(), time.monotonic()
            try:
                # The whole request, not each phase as httpx's timeout does.
                async with asyncio.timeout(READ_TIMEOUT_S):
                    response = await http.get(f"{base}/summary")
            except (httpx.HTTPError, TimeoutError):
                read_errors += 1
            else:
                if response.status_code != 200:
                    read_errors += 1
                reads.append((wall, time.monotonic() - start))
            await asyncio.sleep(0.2)

    limits = httpx.Limits(max_connections=clients + 4)
    async with httpx.AsyncClient(timeout=None, limits=limits) as http:
        tasks = [asyncio.create_task(stream(i, http)) for i in range(clients)]
        tasks.append(asyncio.create_task(reader(http)))
        parent = os.getppid()

        def wait_for_stop() -> None:
            # A multiprocessing Event set by the orchestrator; give up if it died.
            while not stop.wait(1.0) and os.getppid() == parent:
                pass

        await asyncio.to_thread(wait_for_stop)
        # The workers are done: let the last events arrive (idle for 1 s, at most 30 s).
        drain_deadline = time.monotonic() + 30
        while time.monotonic() < drain_deadline:
            await asyncio.sleep(0.1)
            if time.monotonic() - last_arrival >= 1.0:
                break
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return {
        "delivery": delivery,
        "reads": reads,
        "read_errors": read_errors,
        "per_client": received,
    }


# ---- fencing checks ----------------------------------------------------------------


def fence_check(tmp: Path) -> dict[str, bool]:
    """Each guard of each fenced write, in isolation; True where the write did as it should.

    Rows are set up so exactly one condition of ``FENCE`` fails: removing that
    condition from a statement turns its case False. The holder case shows the
    writes do land when the lease is held. The last case holds the write lock
    across a lease's expiry while the writes wait for it: a write that read
    the clock before it got the lock, or did not take the lock up front
    (deferred ``BEGIN``), would still see the lease as valid.
    """
    db = Path(tempfile.mkdtemp(prefix="fence-", dir=tmp)) / "jobs.sqlite"
    con = sqlite3.connect(db, isolation_level=None)
    con.executescript("PRAGMA journal_mode=WAL;" + SCHEMA)

    def job(status: str, owner: str, expires_in: float) -> int:
        row = con.execute(
            "INSERT INTO jobs (status, duration_ms, attempts, lease_owner, lease_expires)"
            " VALUES (?, 1000, 1, ?, ?)",
            (status, owner, time.time() + expires_in),
        ).lastrowid
        assert row is not None
        return row

    cases = {  # (status, lease owner, lease expires in s) -> should the write land?
        "holder": (("running", "A", 10.0), True),
        "lease_expired": (("running", "A", -1.0), False),  # lease_expires >= :now
        "other_owner": (("running", "B", 10.0), False),  # lease_owner = :w
        "not_running": (("done", "A", 10.0), False),  # status = 'running'
    }

    async def check() -> dict[str, bool]:
        from boardtape.db.engine import create_engine

        engine = create_engine(url(db))
        results: dict[str, bool] = {}
        base = {"w": "A", "lease": LEASE_S, "a": 1}
        try:
            for kind, stmt in FENCED.items():
                for case, (row, should_land) in cases.items():
                    landed = bool(await run_write(engine, stmt, {**base, "id": job(*row)}))
                    results[f"{kind}/{case}"] = landed == should_land
            # The lease runs out while each write waits for the lock.
            expires_in, hold = 0.5, 1.5
            jobs = {kind: job("running", "A", expires_in) for kind in FENCED}
            expires = time.time() + expires_in
            con.execute("BEGIN IMMEDIATE")
            try:
                tasks = {
                    kind: asyncio.create_task(run_write(engine, stmt, {**base, "id": jobs[kind]}))
                    for kind, stmt in FENCED.items()
                }
                await asyncio.sleep(0.1)
                # Each is waiting for the lock, its lease still valid.
                waiting = time.time() < expires and not any(t.done() for t in tasks.values())
                await asyncio.sleep(hold - 0.1)
            finally:
                con.execute("COMMIT")
            for kind, task in tasks.items():
                results[f"{kind}/lock_wait_past_expiry"] = waiting and not await task
        finally:
            await engine.dispose()
        return results

    try:
        return asyncio.run(check())
    finally:
        con.close()


def audit_fencing(con: sqlite3.Connection) -> list[str]:
    """Replay each job's events: every fenced write by the lease holder, within its lease.

    A lease runs from its ``leased`` event to that time plus LEASE_S, extended
    by each heartbeat. Event times are the clock the statement read under the
    lock, the same value its guard compared. Returns the violations (at most 20).
    """
    problems: list[str] = []
    holder: dict[int, tuple[str, float, bool]] = {}  # job -> (worker, expires, done)
    for event_id, job_id, kind, worker, at in con.execute(
        "SELECT id, job_id, kind, worker, at FROM job_events ORDER BY id"
    ):
        current = holder.get(job_id)
        if kind == "leased":
            if current is not None and not current[2] and at <= current[1]:
                problems.append(
                    f"event {event_id}: job {job_id} leased by {worker} before"
                    f" {current[0]}'s lease ran out"
                )
            holder[job_id] = (worker, at + LEASE_S, False)
        elif kind in ("heartbeat", "progress", "done"):
            if current is None or current[2] or worker != current[0] or at > current[1]:
                problems.append(
                    f"event {event_id}: {kind} on job {job_id} by {worker}"
                    f" without its lease ({current})"
                )
            elif kind == "heartbeat":
                holder[job_id] = (worker, at + LEASE_S, False)
            elif kind == "done":
                holder[job_id] = (worker, current[1], True)
    return problems[:20]


# ---- orchestration -----------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(port: int, server: Any, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and server.is_alive():
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise RunFailed(f"API did not start on port {port}")


def wait_until(what: str, check: Any, alive: Any) -> Any:
    """Poll ``check()`` until it returns a value; give up after WAIT_S or once ``alive()`` fails."""
    deadline = time.monotonic() + WAIT_S
    while (value := check()) is None:
        if time.monotonic() > deadline or not alive():
            raise RunFailed(f"gave up waiting for {what}")
        time.sleep(0.02)
    return value


def wait_for_subscribers(port: int, clients: int, client_proc: Any) -> None:
    import httpx

    def check() -> bool | None:
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(f"http://127.0.0.1:{port}/subscribers").json() >= clients:
                return True
        return None

    wait_until("the SSE streams to open", check, client_proc.is_alive)


def _get_json(address: str) -> Any:
    import httpx

    return httpx.get(address, timeout=READ_TIMEOUT_S).json()


def run(workers: int, clients: int, jobs: int, seed: int, tmp: Path) -> dict[str, Any]:
    ctx = mp.get_context("spawn")
    work = Path(tempfile.mkdtemp(prefix=f"w{workers}c{clients}-", dir=tmp))
    db = work / "jobs.sqlite"
    victim, stalled_job = setup(db, jobs, seed)
    port = free_port()
    stop = ctx.Event()
    client_out = work / "clients.json"
    names = [f"w{i}" for i in range(workers)]
    server = ctx.Process(target=server_main, args=(str(db), port), daemon=True)
    client_proc = ctx.Process(
        target=clients_main, args=(port, clients, str(client_out), stop), daemon=True
    )
    procs = {
        n: ctx.Process(target=worker_main, args=(str(db), n, str(work / f"{n}.json")), daemon=True)
        for n in names
    }
    con: sqlite3.Connection | None = None
    try:
        server.start()
        wait_for(port, server)
        client_proc.start()
        wait_for_subscribers(port, clients, client_proc)
        started, started_wall = time.monotonic(), time.time()
        for proc in procs.values():
            proc.start()

        def any_alive() -> bool:
            return any(proc.is_alive() for proc in procs.values())

        con = sqlite3.connect(db, timeout=5)
        db_con = con

        def first_event(
            job: int, kind: str, *, by: str | None = None, nth: int = 1
        ) -> tuple[str, float] | None:
            """The job's ``nth`` event of ``kind`` (by ``by``, if given): (worker, at)."""
            row = db_con.execute(
                "SELECT worker, at FROM job_events WHERE job_id = ? AND kind = ?"
                " AND (? IS NULL OR worker = ?) ORDER BY id LIMIT 1 OFFSET ?",
                (job, kind, by, by, nth - 1),
            ).fetchone()
            return (row[0], row[1]) if row else None

        def lease_expires(job: int) -> float:
            return db_con.execute("SELECT lease_expires FROM jobs WHERE id = ?", (job,)).fetchone()[
                0
            ]

        # Fault 1: kill the victim's worker after its first heartbeat.
        killed, leased_at = wait_until(
            "a worker to lease the victim job", lambda: first_event(victim, "leased"), any_alive
        )
        wait_until(
            "the victim's first heartbeat",
            lambda: first_event(victim, "heartbeat", by=killed),
            any_alive,
        )
        time.sleep(KILL_AFTER_BEAT_S)
        procs[killed].kill()  # SIGKILL: no cleanup, no lease release
        killed_at = time.time()
        procs[killed].join(timeout=10)
        # The lease as the dead worker left it: nobody may reclaim it earlier.
        victim_expires = lease_expires(victim)
        # A fresh worker takes its place, so N workers compete for the whole run.
        replacement = f"{killed}r"
        names.append(replacement)
        procs[replacement] = ctx.Process(
            target=worker_main,
            args=(str(db), replacement, str(work / f"{replacement}.json")),
            daemon=True,
        )
        procs[replacement].start()

        # Fault 2: freeze the stalled job's worker for longer than its lease.
        paused, _ = wait_until(
            "a worker to lease the stalled job",
            lambda: first_event(stalled_job, "leased"),
            any_alive,
        )
        pid = procs[paused].pid
        assert pid is not None
        os.kill(pid, signal.SIGUSR1)  # stalls before its next write (worker_main)
        _, stalled_at = wait_until(
            "the worker to stall", lambda: first_event(stalled_job, "stalled"), any_alive
        )
        stalled_expires = lease_expires(stalled_job)

        victim_reclaim = wait_until(
            "another worker to reclaim the victim",
            lambda: first_event(victim, "leased", nth=2),
            any_alive,
        )
        stalled_reclaim = wait_until(
            "another worker to reclaim the stalled job",
            # Any worker: the stalled one may lease it again itself, as a new attempt.
            lambda: first_event(stalled_job, "leased", nth=2),
            any_alive,
        )

        # Wait for the rest, but fail fast if a job is leased a third time (a broken
        # reclaim rule would re-lease it until the deadline) or the run overruns.
        total_s = db_con.execute("SELECT sum(duration_ms) FROM jobs").fetchone()[0] / 1000
        deadline = time.monotonic() + 2 * total_s / workers + 60
        while any_alive():
            if db_con.execute("SELECT count(*) FROM jobs WHERE attempts > 2").fetchone()[0]:
                raise RunFailed("a job was leased more than twice")
            if time.monotonic() > deadline:
                raise RunFailed("workers still running past the deadline")
            time.sleep(0.2)
        elapsed = time.monotonic() - started
        ended_wall = time.time()
        api_errors = _get_json(f"http://127.0.0.1:{port}/errors")
        stop.set()
        client_proc.join(timeout=60)
        if client_proc.exitcode != 0:
            raise RunFailed(f"client process failed ({client_proc.exitcode})")
    finally:
        if con is not None:
            con.close()
        stop.set()
        for proc in [*procs.values(), client_proc, server]:
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=10)

    exits = {name: proc.exitcode for name, proc in procs.items()}
    per_worker = {}
    for name in names:
        path = work / f"{name}.json"
        if path.exists():
            per_worker[name] = json.loads(path.read_text())
    merged: dict[str, list[float]] = {
        k: [] for k in ("lease", "lease_empty", "complete", "heartbeat", "event")
    }
    for stats in per_worker.values():
        for key in merged:
            merged[key] += stats.get(key, [])
    client = json.loads(client_out.read_text())

    con = sqlite3.connect(db)
    reruns = con.execute(
        "SELECT count(*) FROM jobs WHERE attempts != 1 AND id NOT IN (?, ?)", (victim, stalled_job)
    ).fetchone()[0]
    not_done = con.execute("SELECT count(*) FROM jobs WHERE status != 'done'").fetchone()[0]
    total_jobs = con.execute("SELECT count(*) FROM jobs").fetchone()[0]
    completions = con.execute("SELECT count(*) FROM completions").fetchone()[0]
    event_ids = [row[0] for row in con.execute("SELECT id FROM job_events ORDER BY id")]

    def fault_row(job: int) -> tuple[int, str | None]:
        return con.execute(
            "SELECT attempts, (SELECT worker FROM completions WHERE job_id = ?) FROM jobs"
            " WHERE id = ?",
            (job, job),
        ).fetchone()

    victim_row, stalled_row = fault_row(victim), fault_row(stalled_job)
    fencing_violations = audit_fencing(con)
    done_events = con.execute("SELECT count(*) FROM job_events WHERE kind = 'done'").fetchone()[0]
    con.close()

    received = client["per_client"]
    reads = [seconds for wall, seconds in client["reads"] if started_wall <= wall <= ended_wall]
    return {
        "workers": workers,
        "sse_clients": clients,
        "jobs": total_jobs,
        "elapsed_s": round(elapsed, 1),
        "worker_stats_missing": sorted(set(names) - set(per_worker)),
        "worker_exits": exits,
        "lock_errors": sum(s["lock_errors"] for s in per_worker.values()),
        "api_errors": api_errors,
        "jobs_not_done": not_done,
        "jobs_run_more_than_once": reruns,
        "completions": completions,
        "completed_by_workers": sum(s["completed"] for s in per_worker.values()),
        "lost_leases": {n: s["lost_leases"] for n, s in per_worker.items() if s["lost_leases"]},
        # The write that found the lease gone: heartbeat, progress or complete.
        "lost_at": {n: s["lost_at"] for n, s in per_worker.items() if s["lost_at"]},
        # Every heartbeat, progress and done event by the lease holder, within its
        # lease, and every lease taken after the last one ran out (audit_fencing).
        "fencing_violations": fencing_violations,
        "done_events": done_events,
        "lease": summary_ms(merged["lease"]),
        "lease_empty_poll": summary_ms(merged["lease_empty"]),
        "complete": summary_ms(merged["complete"]),
        "heartbeat": summary_ms(merged["heartbeat"]),
        "progress_event_write": summary_ms(merged["event"]),
        "events_written": len(event_ids),
        "sse_delivery": summary_ms(client["delivery"]),
        # Each client got exactly the database's events, in order: none lost, none twice.
        "sse_every_client_got_every_event": all(ids == event_ids for ids in received),
        "sse_min_received": min((len(ids) for ids in received), default=0),
        # Only reads made while the workers ran; the reader calls /summary every 0.2 s,
        # and at least half that many must answer.
        "api_read": summary_ms(reads),
        "api_read_errors": client["read_errors"],
        "api_reads_expected_min": int(elapsed / 0.2 / 2),
        "kill": {
            "killed_worker": killed,
            "killed_after_s": round(killed_at - leased_at, 2),
            "reclaimed_after_s": round(victim_reclaim[1] - killed_at, 2),
            "reclaimed_after_lease_expired_s": round(victim_reclaim[1] - victim_expires, 3),
            "reclaimed_after_expiry": victim_reclaim[1] > victim_expires,  # not rounded
            "victim_attempts": victim_row[0],
            "victim_completed_by": victim_row[1],
        },
        "stall": {
            "stalled_worker": paused,
            "stalled_for_s": STALL_S,
            "reclaimed_after_lease_expired_s": round(stalled_reclaim[1] - stalled_expires, 3),
            "reclaimed_after_expiry": stalled_reclaim[1] > stalled_expires,
            # Before: the worker meets another's lease. After: its own, expired and unclaimed.
            "reclaimed_before_stall_ended": stalled_reclaim[1] < stalled_at + STALL_S,
            "job_attempts": stalled_row[0],
            "job_leased_again_by": stalled_reclaim[0],
            "job_completed_by": stalled_row[1],
        },
    }


def passed(r: dict[str, Any]) -> bool:
    if "aborted" in r:
        return False
    killed = r["kill"]["killed_worker"]
    paused = r["stall"]["stalled_worker"]
    return (
        not r["worker_stats_missing"]
        and all(code == (-9 if name == killed else 0) for name, code in r["worker_exits"].items())
        and r["lock_errors"] == 0
        and not any(r["api_errors"].values())
        and r["jobs_not_done"] == 0
        and r["jobs_run_more_than_once"] == 0
        and r["completions"] == r["jobs"] == r["completed_by_workers"] == r["done_events"]
        and not r["fencing_violations"]
        # Only the stalled worker lost a lease, once; the killed one never noticed.
        and r["lost_leases"] == {paused: 1}
        and r["sse_every_client_got_every_event"]
        and r["api_read_errors"] == 0
        and r["api_read"]["n"] >= r["api_reads_expected_min"]
        and r["kill"]["reclaimed_after_expiry"]
        and r["kill"]["victim_attempts"] == 2
        and r["kill"]["victim_completed_by"] not in (None, killed)
        and r["stall"]["reclaimed_after_expiry"]
        and r["stall"]["job_attempts"] == 2
        and r["stall"]["job_completed_by"] is not None
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--workers", default="2,4,8", help="comma-separated worker counts")
    parser.add_argument("--clients", default="10,50", help="comma-separated SSE client counts")
    parser.add_argument("--jobs", type=int, default=300)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--out", type=Path, default=Path("sqlite-leasing-results.json"))
    args = parser.parse_args()
    worker_counts = [int(n) for n in args.workers.split(",")]
    client_counts = [int(n) for n in args.clients.split(",")]
    if min(worker_counts) < 2 or min(client_counts) < 1 or args.jobs < 1:
        # One worker can't reclaim its own stalled job.
        parser.error("--workers must be at least 2, --clients and --jobs at least 1")
    # SIGTERM runs the cleanup (children killed, temp dir removed) as Ctrl-C does.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="boardtape-leasing-") as tmp:
        fences = fence_check(Path(tmp))
        print(json.dumps({"fence_check": fences}), flush=True)
        report: dict[str, Any] = {"fence_check": fences, "runs": results}
        args.out.write_text(json.dumps(report, indent=1) + "\n")
        for workers in worker_counts:
            for clients in client_counts:
                try:
                    result = run(workers, clients, args.jobs, args.seed, Path(tmp))
                except Exception as exc:  # recorded, and the matrix goes on
                    aborted = f"{type(exc).__name__}: {exc}"
                    result = {"workers": workers, "sse_clients": clients, "aborted": aborted}
                result["passed"] = passed(result)
                print(json.dumps(result), flush=True)
                results.append(result)
                args.out.write_text(json.dumps(report, indent=1) + "\n")  # after every run
    ok = all(fences.values()) and all(r["passed"] for r in results)
    print("PASS" if ok else "FAIL", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
