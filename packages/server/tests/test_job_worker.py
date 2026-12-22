# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The worker (work package 3.2): REL-2, REL-3 and PERF-2, over the real backend.

Time comes from a fake clock that the tests move by hand: the worker's waits
(its poll, its ticks, the grace period) and the backend's leases all read it,
so no test sleeps for a lease to run out or a backoff to pass. Tests wait in
real time only for the database to answer (``eventually``).

The killed-worker test runs a worker in a child process, kills it with
SIGKILL in the middle of a job, and checks that another worker reclaims that
job exactly once once its lease has run out (REL-1).

Every test runs on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import inspect
import io
import json
import logging
import os
import signal
import stat
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from pipeline_harness import clear, holding_the_write_lock, shorten_busy_timeout
from sqlalchemy import Table, select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import Job, JobLog, JobStatus
from boardtape.jobs import (
    Backoff,
    DatabaseJobBackend,
    JobHandler,
    JobRecord,
    JobSpec,
    Lease,
    Worker,
    WorkerState,
    job_log_writer,
)
from boardtape.jobs.redact import REDACTED, REDACTOR
from boardtape.logging import JsonFormatter, TextFormatter
from boardtape_sdk import (
    JobContext,
    MediaUnavailableError,
    PluginError,
    RateLimitedError,
    ServiceUnavailableError,
)

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
START = dt.datetime(2026, 3, 1, 12, 0, tzinfo=dt.UTC)
LEASE = dt.timedelta(seconds=30)
#: The worker's tick with the default ``progress_every``: how often it writes progress and logs.
TICK = 1.0
jobs = cast(Table, Job.__table__)
job_logs = cast(Table, JobLog.__table__)


class FakeClock:
    """A clock that moves only when ``advance`` is called; ``sleep`` waits for it."""

    def __init__(self, start: dt.datetime = START) -> None:
        self.now = start
        self._sleepers: list[tuple[dt.datetime, asyncio.Future[None]]] = []

    def __call__(self) -> dt.datetime:
        return self.now

    async def sleep(self, seconds: float) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        entry = (self.now + dt.timedelta(seconds=seconds), future)
        if seconds <= 0:
            future.set_result(None)
        self._sleepers.append(entry)
        try:
            await future
        finally:
            self._sleepers.remove(entry)

    def waits_for(self, seconds: float) -> bool:
        """True once something sleeps until exactly ``seconds`` from now."""
        deadline = self.now + dt.timedelta(seconds=seconds)
        return any(entry[0] == deadline for entry in self._sleepers)

    def advance(self, seconds: float) -> None:
        self.now += dt.timedelta(seconds=seconds)
        for deadline, future in self._sleepers:
            if deadline <= self.now and not future.done():
                future.set_result(None)


async def eventually(check: Callable[[], Any], *, within: float = 15.0) -> Any:
    """Wait, in real time, until ``check()`` (sync or async) returns something true."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + within
    while True:
        result = check()
        if inspect.isawaitable(result):
            result = await result
        if result:
            return result
        if loop.time() > deadline:
            raise AssertionError(f"timed out waiting for {check}")
        await asyncio.sleep(0.01)


async def settle(clock: FakeClock, seconds: float, steps: int) -> None:
    """Advance ``seconds`` in ``steps`` steps, letting the worker run after each."""
    for _ in range(steps):
        clock.advance(seconds / steps)
        await asyncio.sleep(0.05)


@pytest.fixture(params=["sqlite", "postgresql"])
async def engine(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "sqlite":
        url = f"sqlite+aiosqlite:///{tmp_path / 'jobs.db'}"
    elif PG_URL.startswith("postgresql"):
        url = PG_URL
    else:
        pytest.skip("no Postgres test database")
    engine = create_engine(url)
    try:
        await migrate.upgrade_async(engine)
        await clear(engine)
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


class CountingBackend(DatabaseJobBackend):
    """The real backend, counting the writes a test cares about."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.progress_writes: list[dict[str, Any]] = []
        self.leases: list[int] = []

    async def progress(self, lease: Lease, progress: Mapping[str, Any]) -> Lease:
        self.progress_writes.append(dict(progress))
        return await super().progress(lease, progress)

    async def lease(self, owner: str, **kwargs: Any):  # type: ignore[override]
        taken = await super().lease(owner, **kwargs)
        if taken is not None:
            self.leases.append(taken.job.id)
        return taken


@pytest.fixture
def backend(engine: AsyncEngine, clock: FakeClock) -> CountingBackend:
    return CountingBackend(engine, clock=clock, lease_for=LEASE)


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    return tmp_path / "work"


@pytest.fixture
async def make_worker(
    engine: AsyncEngine, backend: CountingBackend, clock: FakeClock, work_dir: Path
) -> AsyncIterator[Callable[..., Awaitable[Worker]]]:
    started: list[Worker] = []

    async def make(handlers: Mapping[str, JobHandler], **options: Any) -> Worker:
        options.setdefault("backend", backend)
        worker = Worker(
            options.pop("backend"),
            handlers,
            work_dir=work_dir,
            write_log=job_log_writer(engine),
            clock=clock,
            lease_for=LEASE,
            draw=lambda: 0.0,
            **options,
        )
        await worker.start()
        started.append(worker)
        return worker

    yield make
    for worker in started:
        if worker.state is WorkerState.RUNNING:
            stopping = asyncio.ensure_future(worker.stop(dt.timedelta(0)))
            deadline = asyncio.get_running_loop().time() + 30
            while not stopping.done():
                assert asyncio.get_running_loop().time() < deadline, "the worker did not stop"
                clock.advance(60)
                await asyncio.sleep(0.01)
            await stopping


async def get(backend: DatabaseJobBackend, job_id: int) -> JobRecord:
    job = await backend.get(job_id)
    assert job is not None
    return job


def status_is(backend: DatabaseJobBackend, job_id: int, *statuses: str):
    async def check() -> JobRecord | None:
        job = await get(backend, job_id)
        return job if job.status in statuses else None

    return check


async def log_rows(engine: AsyncEngine, job_id: int) -> list[tuple[Any, ...]]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            select(
                job_logs.c.attempt,
                job_logs.c.level,
                job_logs.c.message,
                job_logs.c.code,
                job_logs.c.hint,
            )
            .where(job_logs.c.job_id == job_id)
            .order_by(job_logs.c.id)
        )
        return [tuple(row) for row in rows]


async def enqueue(backend: DatabaseJobBackend, kind: str = "synthetic", **spec: Any) -> int:
    return (await backend.enqueue(JobSpec(kind=kind, **spec))).job.id


class Gate:
    """A handler that waits until the test opens it, recording what it saw."""

    def __init__(self, result: Mapping[str, Any] | None = None) -> None:
        self.opened = asyncio.Event()
        self.entered: list[int] = []
        self.contexts: dict[int, JobContext] = {}  # the latest attempt's
        self.attempts: list[JobContext] = []
        self.cancelled: list[int] = []
        self.result = result if result is not None else {"synthetic": True}

    async def __call__(self, job: JobRecord, context: JobContext) -> Mapping[str, Any] | None:
        self.entered.append(job.id)
        self.contexts[job.id] = context
        self.attempts.append(context)
        try:
            await self.opened.wait()
        except asyncio.CancelledError:
            self.cancelled.append(job.id)
            raise
        return self.result


# ---------------------------------------------------------------- running a job


async def test_a_job_runs_in_its_private_workdir_and_its_result_is_stored(
    make_worker, backend: CountingBackend, work_dir: Path
):
    seen: dict[str, Any] = {}

    async def handler(job: JobRecord, context: JobContext) -> Mapping[str, Any]:
        seen["workdir"] = context.workdir
        seen["mode"] = stat.S_IMODE(context.workdir.stat().st_mode)
        (context.workdir / "part.bin").write_bytes(b"synthetic")
        return {"items": 3, "payload": job.payload}

    job_id = await enqueue(backend, payload={"n": 1})
    await make_worker({"synthetic": handler})
    job = await eventually(status_is(backend, job_id, JobStatus.SUCCEEDED))
    assert job.result == {"items": 3, "payload": {"n": 1}}
    assert job.attempts == 1 and job.error is None
    assert seen["workdir"] == work_dir / f"job-{job_id}"
    assert seen["mode"] == 0o700
    await eventually(lambda: not seen["workdir"].exists())  # removed once finished


async def test_a_kind_without_a_handler_is_never_leased(
    make_worker, backend: CountingBackend, clock: FakeClock
):
    other = await enqueue(backend, kind="other")
    gate = Gate()
    gate.opened.set()
    mine = await enqueue(backend)
    await make_worker({"synthetic": gate})
    await eventually(status_is(backend, mine, JobStatus.SUCCEEDED))
    await settle(clock, 10, 5)
    assert (await get(backend, other)).status == JobStatus.QUEUED
    assert other not in backend.leases


async def test_notify_wakes_the_worker_before_its_next_poll(make_worker, backend: CountingBackend):
    gate = Gate()
    gate.opened.set()
    worker = await make_worker({"synthetic": gate})
    await asyncio.sleep(0.1)  # the worker found nothing and waits for its poll
    job_id = await enqueue(backend)
    worker.notify()  # the clock never moves in this test
    await eventually(status_is(backend, job_id, JobStatus.SUCCEEDED))


# ---------------------------------------------------------------- concurrency


async def test_concurrency_and_per_kind_limits_hold(
    make_worker, backend: CountingBackend, clock: FakeClock
):
    slow, fast = Gate(), Gate()
    slow_ids = [await enqueue(backend, kind="slow") for _ in range(3)]
    fast_ids = [await enqueue(backend, kind="fast") for _ in range(3)]
    worker = await make_worker({"slow": slow, "fast": fast}, concurrency=3, limits={"slow": 1})
    await eventually(lambda: len(slow.entered) + len(fast.entered) == 3)
    await settle(clock, 6, 3)  # polls, ticks and heartbeats: nothing more starts
    assert len(slow.entered) == 1 and len(fast.entered) == 2
    assert len(worker.running) == 3
    slow.opened.set()
    fast.opened.set()
    for job_id in slow_ids + fast_ids:
        await eventually(status_is(backend, job_id, JobStatus.SUCCEEDED))
    assert sorted(slow.entered) == slow_ids


# ---------------------------------------------------------------- progress (PERF-2)


async def test_progress_is_coalesced_and_written_within_two_seconds(
    make_worker, backend: CountingBackend, clock: FakeClock
):
    reported = asyncio.Event()
    finish = asyncio.Event()

    async def chatty(job: JobRecord, context: JobContext) -> None:
        for done in range(1, 50_001):
            context.progress(done / 50_000, stage="download", done=done, total=50_000)
        reported.set()
        await finish.wait()
        context.progress(1.0, stage="done")

    job_id = await enqueue(backend)
    await make_worker({"synthetic": chatty})
    await eventually(reported.is_set)
    assert backend.progress_writes == []  # nothing written while the job reports
    await eventually(lambda: clock.waits_for(TICK))  # an advance before this would wake nothing
    clock.advance(TICK)
    job = await eventually(lambda: _with_progress(backend, job_id))
    assert job.progress == {
        "fraction": 1.0,
        "stage": "download",
        "message": None,
        "done": 50_000,
        "total": 50_000,
    }
    assert len(backend.progress_writes) == 1  # 50,000 reports, one write
    await settle(clock, 3, 3)
    assert len(backend.progress_writes) == 1  # unchanged progress is not written again
    finish.set()
    job = await eventually(status_is(backend, job_id, JobStatus.SUCCEEDED))
    assert job.progress is not None and job.progress["stage"] == "done"


async def _with_progress(backend: DatabaseJobBackend, job_id: int) -> JobRecord | None:
    job = await get(backend, job_id)
    return job if job.progress else None


async def test_warnings_and_log_lines_reach_the_job_log(
    make_worker, engine: AsyncEngine, backend: CountingBackend, clock: FakeClock
):
    finish = asyncio.Event()

    async def handler(job: JobRecord, context: JobContext) -> None:
        context.log.info("synthetic step one")
        context.emit_warning("synthetic.slow", "The synthetic source is slow.", hint="Wait.")
        await finish.wait()
        context.log.info("synthetic step two")

    job_id = await enqueue(backend)
    await make_worker({"synthetic": handler})
    await eventually(lambda: backend.leases)
    # The lease is counted before the worker starts waiting for its first tick:
    # an advance before that wait begins would wake nothing.
    await eventually(lambda: clock.waits_for(TICK))
    clock.advance(TICK)  # a tick writes what the job logged so far
    await eventually(lambda: _rows(engine, job_id, 2))
    finish.set()
    await eventually(status_is(backend, job_id, JobStatus.SUCCEEDED))
    assert await log_rows(engine, job_id) == [
        (1, "info", "synthetic step one", None, None),
        (1, "warning", "The synthetic source is slow.", "synthetic.slow", "Wait."),
        (1, "info", "synthetic step two", None, None),
    ]


async def _rows(engine: AsyncEngine, job_id: int, count: int) -> bool:
    return len(await log_rows(engine, job_id)) >= count


# ---------------------------------------------------------------- failures (REL-2)


async def test_a_transient_failure_is_retried_with_backoff_up_to_five_attempts(
    make_worker, engine: AsyncEngine, backend: CountingBackend, clock: FakeClock
):
    calls: list[dt.datetime] = []

    async def flaky(job: JobRecord, context: JobContext) -> None:
        calls.append(clock())
        raise ServiceUnavailableError("The synthetic service is down.", hint="Wait.")

    job_id = await enqueue(backend)
    worker = await make_worker({"synthetic": flaky})
    delays = []
    for attempt in range(1, 5):
        job = await eventually(lambda attempt=attempt: _queued_after(backend, job_id, attempt))
        assert job.error is not None and job.error["code"] == "plugin.service_unavailable"
        delay = job.run_after - calls[-1]
        delays.append(delay.total_seconds())
        clock.advance(delay.total_seconds() - 1)
        await asyncio.sleep(0.1)
        assert len(calls) == attempt  # not before its time
        clock.advance(1)
        worker.notify()  # due now, rather than at the next poll
        await eventually(lambda attempt=attempt: len(calls) == attempt + 1)
    assert delays == [30, 60, 120, 240]
    job = await eventually(status_is(backend, job_id, JobStatus.FAILED))
    assert job.attempts == 5 and len(calls) == 5
    rows = await log_rows(engine, job_id)
    assert (
        1,
        "error",
        "The synthetic service is down.",
        "plugin.service_unavailable",
        "Wait.",
    ) in rows
    assert (1, "info", "Attempt 1 of 5 failed; retrying in 30 seconds.", None, None) in rows
    assert [row for row in rows if row[0] == 5] == [
        (5, "error", "The synthetic service is down.", "plugin.service_unavailable", "Wait.")
    ]


async def _queued_after(backend: DatabaseJobBackend, job_id: int, attempts: int):
    job = await get(backend, job_id)
    return job if job.status == JobStatus.QUEUED and job.attempts == attempts else None


async def test_a_permanent_failure_is_not_retried(make_worker, backend: CountingBackend, clock):
    calls = 0

    async def gone(job: JobRecord, context: JobContext) -> None:
        nonlocal calls
        calls += 1
        raise MediaUnavailableError("The synthetic item was removed.")

    job_id = await enqueue(backend)
    await make_worker({"synthetic": gone})
    job = await eventually(status_is(backend, job_id, JobStatus.FAILED))
    assert job.error == {
        "code": "source.unavailable",
        "message": "The synthetic item was removed.",
        "hint": None,
        "retryable": False,
    }
    await settle(clock, 3600, 4)
    assert calls == 1


async def test_an_unexpected_error_fails_the_job_without_its_text(
    make_worker, backend: CountingBackend
):
    async def buggy(job: JobRecord, context: JobContext) -> None:
        raise ValueError("synthetic-secret-value")

    job_id = await enqueue(backend)
    await make_worker({"synthetic": buggy})
    job = await eventually(status_is(backend, job_id, JobStatus.FAILED))
    assert job.error is not None
    assert job.error["code"] == "job.unexpected_error"
    assert job.error["retryable"] is False
    assert "ValueError" in job.error["message"]
    assert "synthetic-secret-value" not in str(job.error)


async def test_a_connection_error_counts_as_transient(make_worker, backend: CountingBackend):
    async def offline(job: JobRecord, context: JobContext) -> None:
        raise ConnectionError("synthetic")

    job_id = await enqueue(backend)
    await make_worker({"synthetic": offline})
    job = await eventually(lambda: _queued_after(backend, job_id, 1))
    assert job.error is not None
    assert (job.error["code"], job.error["retryable"]) == ("job.unexpected_error", True)


async def test_a_writer_that_waited_out_the_busy_timeout_is_retried(
    make_worker, engine: AsyncEngine, backend: CountingBackend, clock: FakeClock
):
    """REL-2: SQLite's ``database is locked`` is transient. Whatever held the lock lets go."""
    if engine.dialect.name != "sqlite":
        pytest.skip("only SQLite has a busy timeout")
    await shorten_busy_timeout(engine)
    calls = 0

    async def write() -> None:
        async with engine.connect() as conn:
            await immediate(conn)
            async with conn.begin():
                await conn.execute(select(jobs.c.id))

    async def writes(job: JobRecord, context: JobContext) -> Mapping[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            async with holding_the_write_lock(engine):
                await write()
        await write()
        return {"written": True}

    job_id = await enqueue(backend)
    worker = await make_worker({"synthetic": writes})
    job = await eventually(lambda: _queued_after(backend, job_id, 1))
    assert job.run_after == clock() + dt.timedelta(seconds=30)  # the first backoff
    assert job.error is not None
    assert (job.error["code"], job.error["retryable"]) == ("job.unexpected_error", True)
    assert "OperationalError" in job.error["message"]
    clock.advance(30)
    worker.notify()  # due now, rather than at the next poll
    job = await eventually(status_is(backend, job_id, JobStatus.SUCCEEDED))
    assert (job.attempts, job.result) == (2, {"written": True})


async def test_another_database_error_is_not_retried(
    make_worker, engine: AsyncEngine, backend: CountingBackend, clock: FakeClock
):
    """The lock error alone is transient, not every error of its class."""
    calls = 0

    async def broken(job: JobRecord, context: JobContext) -> None:
        nonlocal calls
        calls += 1
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1 FROM synthetic_missing_table"))

    job_id = await enqueue(backend)
    await make_worker({"synthetic": broken})
    job = await eventually(status_is(backend, job_id, JobStatus.FAILED))
    assert job.error is not None
    assert (job.error["code"], job.error["retryable"]) == ("job.unexpected_error", False)
    await settle(clock, 3600, 4)
    assert calls == 1


async def test_a_rate_limit_waits_at_least_as_long_as_asked(
    make_worker, backend: CountingBackend, clock: FakeClock
):
    async def limited(job: JobRecord, context: JobContext) -> None:
        raise RateLimitedError("Slow down.", retry_after_ms=600_000)

    job_id = await enqueue(backend)
    await make_worker({"synthetic": limited})
    job = await eventually(lambda: _queued_after(backend, job_id, 1))
    assert job.run_after == clock() + dt.timedelta(minutes=10)


async def test_a_workdir_that_cannot_be_made_is_a_transient_failure(
    make_worker, backend: CountingBackend, work_dir: Path
):
    job_id = await enqueue(backend)
    work_dir.mkdir(parents=True)
    (work_dir / f"job-{job_id}").write_text("in the way")
    gate = Gate()
    await make_worker({"synthetic": gate})
    job = await eventually(lambda: _queued_after(backend, job_id, 1))
    assert job.error is not None and job.error["code"] == "job.workdir_unavailable"
    assert gate.entered == []


async def test_a_result_that_is_not_a_mapping_fails_the_job(make_worker, backend):
    async def wrong(job: JobRecord, context: JobContext) -> Any:
        return ["not", "a", "mapping"]

    job_id = await enqueue(backend)
    await make_worker({"synthetic": wrong})
    job = await eventually(status_is(backend, job_id, JobStatus.FAILED))
    assert job.error is not None and job.error["code"] == "job.invalid_result"


# ---------------------------------------------------------------- the server log (OPS-2)


class ServerLogLines:
    """Both forms of the server's log, formatted as each line is written, as in production.

    The job's id comes from the context a line is logged in, so a record
    formatted later would lose it.
    """

    def __init__(self) -> None:
        self.text = logging.StreamHandler(io.StringIO())
        self.text.setFormatter(TextFormatter())
        self.json = logging.StreamHandler(io.StringIO())
        self.json.setFormatter(JsonFormatter())

    def text_lines(self) -> list[str]:
        stream = cast(io.StringIO, self.text.stream)
        return stream.getvalue().splitlines()

    def json_lines(self) -> list[dict[str, Any]]:
        stream = cast(io.StringIO, self.json.stream)
        return [json.loads(line) for line in stream.getvalue().splitlines()]

    def failures(self) -> list[str]:
        return [line for line in self.text_lines() if " boardtape.jobs.failure " in line]

    def json_failures(self) -> list[dict[str, Any]]:
        return [line for line in self.json_lines() if line["logger"] == "boardtape.jobs.failure"]

    def errors_for(self, job_id: int) -> list[dict[str, Any]]:
        """Every line at ERROR or worse about ``job_id``, from any logger."""
        return [
            line
            for line in self.json_lines()
            if line.get("job_id") == job_id and line["level"] in ("ERROR", "CRITICAL")
        ]


@pytest.fixture
def server_log() -> Iterator[ServerLogLines]:
    lines = ServerLogLines()
    root = logging.getLogger()
    for handler in (lines.text, lines.json):
        root.addHandler(handler)
    try:
        yield lines
    finally:
        for handler in (lines.text, lines.json):
            root.removeHandler(handler)


async def test_a_job_that_fails_for_good_writes_one_error_line_to_the_server_log(
    make_worker, backend: CountingBackend, server_log: ServerLogLines
):
    async def gone(job: JobRecord, context: JobContext) -> None:
        raise MediaUnavailableError("The synthetic item was removed.", hint="Pick another.")

    job_id = await enqueue(backend)
    await make_worker({"synthetic": gone})
    await eventually(status_is(backend, job_id, JobStatus.FAILED))
    # The worker writes the line once the failure is stored, so the status can
    # be seen first.
    await eventually(server_log.failures)
    (line,) = server_log.failures()
    assert line.endswith(
        f" ERROR boardtape.jobs.failure job={job_id}: job {job_id} (synthetic) failed: "
        "source.unavailable: The synthetic item was removed."
    )
    (entry,) = server_log.json_failures()
    assert (entry["level"], entry["job_id"]) == ("ERROR", job_id)
    assert entry["message"] == (
        f"job {job_id} (synthetic) failed: source.unavailable: The synthetic item was removed."
    )
    assert "exception" not in entry  # an expected error has no traceback
    assert server_log.errors_for(job_id) == [entry]


async def test_an_attempt_that_will_be_retried_is_a_warning_and_the_last_an_error(
    make_worker, backend: CountingBackend, clock: FakeClock, server_log: ServerLogLines
):
    async def flaky(job: JobRecord, context: JobContext) -> None:
        raise ServiceUnavailableError("The synthetic service is down.", hint="Wait.")

    job_id = await enqueue(backend, max_attempts=2)
    worker = await make_worker({"synthetic": flaky})
    await eventually(lambda: _queued_after(backend, job_id, 1))
    await eventually(server_log.failures)
    assert server_log.errors_for(job_id) == []
    clock.advance(30)
    worker.notify()
    await eventually(status_is(backend, job_id, JobStatus.FAILED))
    await eventually(lambda: len(server_log.failures()) == 2)
    assert [(e["level"], e["job_id"], e["message"]) for e in server_log.json_failures()] == [
        (
            "WARNING",
            job_id,
            f"job {job_id} (synthetic): attempt 1 of 2 failed, retrying in 30 seconds: "
            "plugin.service_unavailable: The synthetic service is down.",
        ),
        (
            "ERROR",
            job_id,
            f"job {job_id} (synthetic) failed: plugin.service_unavailable: "
            "The synthetic service is down.",
        ),
    ]


async def test_an_unexpected_error_gets_one_error_line_with_its_traceback(
    make_worker, backend: CountingBackend, server_log: ServerLogLines
):
    async def buggy(job: JobRecord, context: JobContext) -> None:
        raise ValueError("synthetic unexpected text")

    job_id = await enqueue(backend)
    await make_worker({"synthetic": buggy})
    await eventually(status_is(backend, job_id, JobStatus.FAILED))
    await eventually(server_log.failures)
    (entry,) = server_log.errors_for(job_id)
    assert entry["logger"] == "boardtape.jobs.failure"
    assert entry["message"] == (
        f"job {job_id} (synthetic) failed: job.unexpected_error: "
        "The job stopped on an unexpected error (ValueError)."
    )
    assert "ValueError: synthetic unexpected text" in entry["exception"]
    (line,) = server_log.failures()
    assert "\\nValueError: synthetic unexpected text" in line  # on the same line


async def test_the_failure_line_is_redacted_and_stays_on_one_line(
    make_worker, backend: CountingBackend, server_log: ServerLogLines
):
    secret = "synthetic-worker-secret-0123456789"
    REDACTOR.add(secret)
    message = f"first part\nERROR boardtape forged: second part for {secret}"

    async def leaky(job: JobRecord, context: JobContext) -> None:
        raise PluginError("synthetic.failed", message)

    try:
        job_id = await enqueue(backend)
        await make_worker({"synthetic": leaky})
        await eventually(status_is(backend, job_id, JobStatus.FAILED))
        await eventually(server_log.failures)
    finally:
        REDACTOR.discard(secret)
    (line,) = server_log.failures()
    assert line.endswith(
        f"failed: synthetic.failed: first part\\nERROR boardtape forged: second part for {REDACTED}"
    )
    assert not any(text.startswith("ERROR boardtape forged") for text in server_log.text_lines())
    assert all(secret not in text for text in server_log.text_lines())
    (entry,) = server_log.json_failures()
    assert secret not in entry["message"] and "first part\nERROR" in entry["message"]


async def test_a_workdir_failure_s_line_carries_the_os_error(
    make_worker, backend: CountingBackend, work_dir: Path, server_log: ServerLogLines
):
    job_id = await enqueue(backend)
    work_dir.mkdir(parents=True)
    (work_dir / f"job-{job_id}").write_text("in the way")
    await make_worker({"synthetic": Gate()})
    await eventually(lambda: _queued_after(backend, job_id, 1))
    await eventually(server_log.failures)
    (entry,) = server_log.json_failures()
    assert entry["level"] == "WARNING"
    assert "job.workdir_unavailable" in entry["message"]
    assert f"job-{job_id}" in entry["exception"]


def test_the_backoff_doubles_up_to_its_ceiling_less_its_jitter():
    backoff = Backoff()
    assert [backoff.delay(n).total_seconds() for n in range(1, 9)] == [
        30,
        60,
        120,
        240,
        480,
        960,
        1800,
        1800,
    ]
    assert backoff.delay(1, draw=0.999).total_seconds() == pytest.approx(30 * 0.8, rel=1e-3)
    limited = RateLimitedError("slow", retry_after_ms=90_000)
    assert backoff.delay(1, error=limited).total_seconds() == 90
    bad_options: list[dict[str, Any]] = [
        {"first": dt.timedelta(0)},
        {"longest": dt.timedelta(seconds=1)},
        {"factor": 0.5},
        {"jitter": 1.0},
    ]
    for bad in bad_options:
        with pytest.raises(ValueError):
            Backoff(**bad)


# ---------------------------------------------------------------- cancellation


async def test_a_cancel_sets_the_flag_cancels_the_task_and_records_cancelled(
    make_worker, backend: CountingBackend, clock: FakeClock
):
    gate = Gate()
    job_id = await enqueue(backend)
    await make_worker({"synthetic": gate})
    await eventually(lambda: gate.entered)
    await backend.cancel(job_id)
    await eventually(lambda: clock.waits_for(TICK))  # an advance before this would wake nothing
    clock.advance(5)  # the next heartbeat brings the request
    job = await eventually(status_is(backend, job_id, JobStatus.CANCELLED))
    assert gate.cancelled == [job_id]
    assert gate.contexts[job_id].cancelled is True
    assert job.result is None


async def test_a_lost_lease_stops_the_attempt_and_writes_nothing_more(
    make_worker, engine: AsyncEngine, backend: CountingBackend, clock: FakeClock
):
    gate = Gate({"by": "second attempt"})
    job_id = await enqueue(backend)
    await make_worker({"synthetic": gate}, concurrency=1)
    await eventually(lambda: gate.attempts)
    stalled = gate.attempts[0]
    stalled.progress(0.5, stage="stalled")
    stalled.log.info("synthetic line from the stalled attempt")
    # The clock jumps past the lease before the worker's next tick, as when its
    # event loop was stuck: its next write misses, and the attempt stops.
    clock.advance(LEASE.total_seconds() + 1)
    await eventually(lambda: gate.cancelled)
    assert stalled.cancelled is True
    # The job's lease had run out, so the worker leases it again: a new
    # attempt, under a new token. Nothing the stalled attempt reported landed.
    await eventually(lambda: len(gate.attempts) == 2)
    job = await get(backend, job_id)
    assert job.status == JobStatus.RUNNING and job.attempts == 2 and job.progress is None
    gate.opened.set()
    job = await eventually(status_is(backend, job_id, JobStatus.SUCCEEDED))
    assert job.result == {"by": "second attempt"} and job.progress is None
    assert await log_rows(engine, job_id) == []


# ---------------------------------------------------------------- shutdown (REL-3)


async def test_shutdown_waits_for_a_job_that_finishes_within_the_grace(
    make_worker, backend: CountingBackend, clock: FakeClock
):
    gate = Gate()
    job_id = await enqueue(backend)
    worker = await make_worker({"synthetic": gate})
    await eventually(lambda: gate.entered)
    stopping = asyncio.ensure_future(worker.stop(dt.timedelta(seconds=10)))
    await eventually(lambda: clock.waits_for(10))
    later = await enqueue(backend)
    worker.notify()
    clock.advance(5)
    await asyncio.sleep(0.1)
    gate.opened.set()
    await eventually(stopping.done)
    assert worker.state is WorkerState.STOPPED
    assert (await get(backend, job_id)).status == JobStatus.SUCCEEDED
    assert gate.cancelled == []
    assert (await get(backend, later)).status == JobStatus.QUEUED  # not taken while stopping
    assert later not in backend.leases


async def test_shutdown_cancels_after_the_grace_and_the_job_runs_on_the_next_start(
    make_worker, backend: CountingBackend, clock: FakeClock, work_dir: Path
):
    gate = Gate()
    job_id = await enqueue(backend)
    worker = await make_worker({"synthetic": gate})
    await eventually(lambda: gate.entered)
    (work_dir / f"job-{job_id}" / "partial.bin").write_bytes(b"synthetic")
    stopping = asyncio.ensure_future(worker.stop(dt.timedelta(seconds=10)))
    await eventually(lambda: clock.waits_for(10))  # the grace has begun
    await settle(clock, 9, 3)
    assert not stopping.done() and gate.cancelled == []  # still in its grace
    clock.advance(2)
    await eventually(stopping.done)
    assert gate.cancelled == [job_id]
    assert gate.contexts[job_id].cancelled is True
    job = await get(backend, job_id)
    assert job.status == JobStatus.QUEUED and job.attempts == 0  # released, no attempt lost
    assert (work_dir / f"job-{job_id}" / "partial.bin").exists()  # kept for the next run
    again = Gate()
    again.opened.set()
    await make_worker({"synthetic": again})
    job = await eventually(status_is(backend, job_id, JobStatus.SUCCEEDED))
    assert job.attempts == 1


@pytest.fixture
def release() -> Iterator[asyncio.Event]:
    """Lets a handler that ignores cancellation end, even when its test fails.

    Otherwise closing the event loop would wait for it forever.
    """
    event = asyncio.Event()
    yield event
    event.set()


async def test_a_job_that_ignores_its_cancel_is_left_for_its_lease_to_run_out(
    make_worker, backend: CountingBackend, clock: FakeClock, release: asyncio.Event
):
    entered = asyncio.Event()

    async def stubborn(job: JobRecord, context: JobContext) -> None:
        entered.set()
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue  # a badly behaved plugin

    job_id = await enqueue(backend)
    worker = await make_worker({"synthetic": stubborn})
    await eventually(entered.is_set)
    stopping = asyncio.ensure_future(
        worker.stop(dt.timedelta(seconds=7), cancel_wait=dt.timedelta(seconds=13))
    )
    # 7 and 13 seconds: no other timer of the worker's waits that long.
    await eventually(lambda: clock.waits_for(7))  # the grace
    clock.advance(7)
    await eventually(lambda: clock.waits_for(13))  # the wait after cancelling
    clock.advance(13)
    await eventually(stopping.done)
    assert worker.state is WorkerState.STOPPED
    job = await get(backend, job_id)
    assert job.status == JobStatus.RUNNING  # nothing released while it may still run


async def test_a_job_that_ignores_its_cancel_after_losing_its_lease_keeps_its_slot(
    make_worker, backend: CountingBackend, clock: FakeClock, release: asyncio.Event
):
    entered: list[int] = []

    async def stubborn(job: JobRecord, context: JobContext) -> None:
        entered.append(job.id)
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue  # a badly behaved plugin

    job_id = await enqueue(backend)
    worker = await make_worker({"synthetic": stubborn}, concurrency=1)
    await eventually(lambda: entered)
    clock.advance(LEASE.total_seconds() + 1)  # the lease is lost
    await settle(clock, 30, 6)
    # The job is due again, but this worker does not start a second copy
    # while the first still runs.
    assert entered == [job_id] and worker.running == {job_id}
    stopping = asyncio.ensure_future(
        worker.stop(dt.timedelta(seconds=7), cancel_wait=dt.timedelta(seconds=13))
    )
    await eventually(lambda: clock.waits_for(7))  # the grace
    clock.advance(7)
    await eventually(lambda: clock.waits_for(13))  # the wait after cancelling
    clock.advance(13)
    await eventually(stopping.done)  # stop() is not held up by the handler
    assert worker.state is WorkerState.STOPPED
    assert (await get(backend, job_id)).status == JobStatus.RUNNING  # nothing written


async def test_a_worker_starts_once_and_stops_quietly_when_never_started(
    backend: CountingBackend, engine: AsyncEngine, work_dir: Path
):
    worker = Worker(backend, {}, work_dir=work_dir, write_log=job_log_writer(engine))
    await worker.stop()
    assert worker.state is WorkerState.STOPPED
    with pytest.raises(RuntimeError):
        await worker.start()


def test_the_worker_checks_its_options(backend: CountingBackend, engine, work_dir: Path):
    write = job_log_writer(engine)
    bad_options: list[dict[str, Any]] = [
        {"concurrency": 0},
        {"limits": {"synthetic": 0}},
        {"lease_for": dt.timedelta(0)},
        {"heartbeat_every": LEASE, "lease_for": LEASE},
        {"progress_every": dt.timedelta(0)},
    ]
    for bad in bad_options:
        with pytest.raises(ValueError):
            Worker(backend, {}, work_dir=work_dir, write_log=write, **bad)


# ---------------------------------------------------------------- a killed worker (REL-1)

#: A worker in a child process whose job never ends. Its clock is frozen at
#: START, so its lease runs out at START + LEASE whatever the real time.
VICTIM = """
import asyncio, datetime as dt, os, sys
from pathlib import Path
from boardtape.db.engine import create_engine
from boardtape.jobs import DatabaseJobBackend, Worker, job_log_writer

START = dt.datetime.fromisoformat(sys.argv[1])
LEASE = dt.timedelta(seconds=float(sys.argv[2]))
marker, work_dir = Path(sys.argv[3]), Path(sys.argv[4])

class Frozen:
    def __call__(self):
        return START
    async def sleep(self, seconds):
        await asyncio.sleep(0.05)

async def forever(job, context):
    context.progress(0.25, stage="victim")
    # Renamed into place, so that the test never sees it without its content.
    partial = marker.with_name(marker.name + ".partial")
    partial.write_text(str(job.id))
    os.replace(partial, marker)
    await asyncio.Event().wait()

async def main():
    engine = create_engine(os.environ["VICTIM_DATABASE_URL"])
    clock = Frozen()
    backend = DatabaseJobBackend(engine, clock=clock, lease_for=LEASE)
    worker = Worker(backend, {"synthetic": forever}, work_dir=work_dir,
                    write_log=job_log_writer(engine), clock=clock, lease_for=LEASE,
                    owner="victim")
    await worker.start()
    await asyncio.Event().wait()

asyncio.run(main())
"""


async def test_a_killed_workers_job_is_reclaimed_exactly_once(
    make_worker,
    engine: AsyncEngine,
    backend: CountingBackend,
    clock: FakeClock,
    tmp_path: Path,
    work_dir: Path,
):
    job_id = await enqueue(backend)
    marker = tmp_path / "leased"
    env = {**os.environ, "VICTIM_DATABASE_URL": engine.url.render_as_string(hide_password=False)}
    victim = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        VICTIM,
        START.isoformat(),
        str(LEASE.total_seconds()),
        str(marker),
        str(work_dir),
        env=env,
    )
    try:
        await eventually(marker.exists, within=60)
        assert marker.read_text() == str(job_id)
        await asyncio.sleep(0.3)  # let it be in the middle of its work
    finally:
        victim.send_signal(signal.SIGKILL)
        await asyncio.wait_for(victim.wait(), 30)
    assert victim.returncode == -signal.SIGKILL
    job = await get(backend, job_id)
    assert job.status == JobStatus.RUNNING and job.attempts == 1
    assert job.lease_owner is not None and job.lease_owner.startswith("victim:")

    runs: list[int] = []

    async def rescue(job: JobRecord, context: JobContext) -> Mapping[str, Any]:
        runs.append(job.id)
        return {"by": "rescuer"}

    # Before the victim's lease runs out, nobody takes the job.
    clock.advance(LEASE.total_seconds() - 5)
    rescuer = await make_worker({"synthetic": rescue}, owner="rescuer")
    await settle(clock, 4, 4)
    assert runs == [] and job_id not in backend.leases
    # Once it has, the job is reclaimed, once.
    await settle(clock, 3, 3)
    rescuer.notify()  # the clock now stands still: a worker that missed it would never poll
    job = await eventually(status_is(backend, job_id, JobStatus.SUCCEEDED))
    assert job.result == {"by": "rescuer"} and job.attempts == 2
    await settle(clock, 600, 10)
    assert runs == [job_id]
    assert backend.leases == [job_id]
