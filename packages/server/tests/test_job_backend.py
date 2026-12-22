# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The database job backend (ADR-0002, work package 3.1), on SQLite and PostgreSQL.

The fence cases are ported from ``scripts/spikes/sqlite_leasing.py``'s
``fence_check``: for each fenced write, a row where exactly one condition of the
fence fails, one where none does, and a lease that runs out while the write
waits for the lock. Two cases are new: a later lease by the same worker, which
the per-lease token must tell apart, and the ``cancelling`` status, which still
holds its lease.

Every test runs on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL``
names one. Time comes from a fake clock, so no test sleeps for a lease to run
out. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from pipeline_harness import clear
from sqlalchemy import Table, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import Job, JobLog, JobStatus
from boardtape.errors import BoardtapeError, error_fields
from boardtape.jobs import (
    ACTIVE_STATUSES,
    DatabaseJobBackend,
    JobBackend,
    JobNotFoundError,
    JobSpec,
    Lease,
    LeaseLostError,
)
from boardtape_sdk import PluginError

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
LEASE = dt.timedelta(seconds=30)
START = dt.datetime(2026, 3, 1, 12, 0, tzinfo=dt.UTC)
jobs = cast(Table, Job.__table__)


class FakeClock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> dt.datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += dt.timedelta(seconds=seconds)


class SyntheticError(BoardtapeError):
    code = "test.synthetic"
    retryable = True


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
        await _check_active_invariant(engine)
    finally:
        await engine.dispose()


async def _check_active_invariant(engine: AsyncEngine) -> None:
    """Whatever a test did: ``finished_at`` is NULL exactly while a job is active."""
    async with engine.connect() as conn:
        rows = (await conn.execute(select(jobs.c.id, jobs.c.status, jobs.c.finished_at))).all()
    for job_id, status, finished_at in rows:
        assert (finished_at is None) == (status in ACTIVE_STATUSES), (job_id, status, finished_at)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def backend(engine: AsyncEngine, clock: FakeClock) -> DatabaseJobBackend:
    return DatabaseJobBackend(engine, clock=clock, lease_for=LEASE)


async def force(engine: AsyncEngine, job_id: int, **values: Any) -> None:
    """Set columns directly, as the spike's fence check set up its rows."""
    async with engine.begin() as conn:
        await conn.execute(update(jobs).where(jobs.c.id == job_id).values(**values))


async def leased(backend: DatabaseJobBackend, owner: str = "A", **spec: Any) -> Lease:
    await backend.enqueue(JobSpec(kind=spec.pop("kind", "synthetic"), **spec))
    taken = await backend.lease(owner)
    assert taken is not None
    return taken.lease


def _as_protocol(engine: AsyncEngine) -> JobBackend:
    """Pyright fails here if ``DatabaseJobBackend`` stops satisfying ``JobBackend``."""
    return DatabaseJobBackend(engine)


# ---------------------------------------------------------------- fence cases


#: Each fenced write, called as a worker would.
WRITES: dict[str, Callable[[DatabaseJobBackend, Lease], Coroutine[Any, Any, object]]] = {
    "heartbeat": lambda b, lease: b.heartbeat(lease),
    "progress": lambda b, lease: b.progress(lease, {"fraction": 0.5, "stage": "synthetic"}),
    "complete": lambda b, lease: b.complete(lease, {"synthetic": True}),
    "fail": lambda b, lease: b.fail(lease, SyntheticError("synthetic failure")),
    "release": lambda b, lease: b.release(lease),
}


async def _lease_expired(
    engine: AsyncEngine, clock: FakeClock, b: DatabaseJobBackend, lease: Lease
):
    clock.advance(LEASE.total_seconds() + 1)  # lease_expires_at >= now


async def _other_owner(engine: AsyncEngine, clock: FakeClock, b: DatabaseJobBackend, lease: Lease):
    await force(engine, lease.job_id, lease_owner="B:0000000000000000")  # lease_owner = token


async def _not_running(engine: AsyncEngine, clock: FakeClock, b: DatabaseJobBackend, lease: Lease):
    await force(engine, lease.job_id, status=JobStatus.SUCCEEDED, finished_at=clock.now)


async def _same_owner_new_lease(
    engine: AsyncEngine, clock: FakeClock, b: DatabaseJobBackend, lease: Lease
):
    """The same worker leased the job again after its first lease ran out."""
    clock.advance(LEASE.total_seconds() + 1)
    again = await b.lease("A")
    assert again is not None and again.lease.job_id == lease.job_id
    assert again.lease.token != lease.token and again.lease.attempt == lease.attempt + 1


#: (case, how to set it up, should the write land?)
FENCE_CASES = {
    "holder": (None, True),
    "lease_expired": (_lease_expired, False),
    "other_owner": (_other_owner, False),
    "not_running": (_not_running, False),
    "same_owner_new_lease": (_same_owner_new_lease, False),
}


@pytest.mark.parametrize("case", FENCE_CASES)
@pytest.mark.parametrize("write", WRITES)
async def test_fenced_write_lands_only_under_its_own_valid_lease(
    engine: AsyncEngine, clock: FakeClock, backend: DatabaseJobBackend, write: str, case: str
):
    lease = await leased(backend)
    setup, should_land = FENCE_CASES[case]
    if setup is not None:
        await setup(engine, clock, backend, lease)
    clock.advance(1)  # so a heartbeat that lands changes the row
    before = await backend.get(lease.job_id)
    if should_land:
        await WRITES[write](backend, lease)
        assert await backend.get(lease.job_id) != before
    else:
        with pytest.raises(LeaseLostError) as raised:
            await WRITES[write](backend, lease)
        assert raised.value.code == "job.lease_lost"
        assert await backend.get(lease.job_id) == before  # nothing written


@asynccontextmanager
async def holding_the_lock(engine: AsyncEngine, job_id: int) -> AsyncIterator[None]:
    """Hold the lock a write for ``job_id`` needs: SQLite's write lock, PostgreSQL's row lock."""
    async with engine.connect() as conn:
        await immediate(conn)
        async with conn.begin():
            await conn.execute(select(jobs.c.id).where(jobs.c.id == job_id).with_for_update())
            yield


@pytest.mark.parametrize("expires_while_waiting", [True, False], ids=["expires", "holds"])
@pytest.mark.parametrize("write", WRITES)
async def test_a_write_reads_the_clock_only_once_it_holds_the_lock(
    engine: AsyncEngine,
    clock: FakeClock,
    backend: DatabaseJobBackend,
    write: str,
    expires_while_waiting: bool,
):
    """The lease runs out while the write waits for the lock: the write must miss.

    It would land if it read the clock before it got the lock, or (on SQLite)
    began with a deferred ``BEGIN``. The control case shows the wait alone
    does not make a write miss.
    """
    lease = await leased(backend)
    async with holding_the_lock(engine, lease.job_id):
        task = asyncio.create_task(WRITES[write](backend, lease))
        await asyncio.sleep(0.2)
        assert not task.done(), "the write did not wait for the lock"
        if expires_while_waiting:
            clock.advance(LEASE.total_seconds() + 1)
    if expires_while_waiting:
        with pytest.raises(LeaseLostError):
            await task
    else:
        await task


async def test_cancelling_still_holds_the_lease(backend: DatabaseJobBackend):
    lease = await leased(backend)
    await backend.cancel(lease.job_id)
    beat = await backend.heartbeat(lease)
    assert beat.cancel_requested
    assert (await backend.progress(beat, {"fraction": 0.9})).cancel_requested


# ---------------------------------------------------------------- leasing


async def test_a_lease_marks_the_job_running_with_a_new_token(
    backend: DatabaseJobBackend, clock: FakeClock
):
    queued = await backend.enqueue(JobSpec(kind="synthetic", payload={"n": 1}))
    taken = await backend.lease("worker-1")
    assert taken is not None
    lease, job = taken.lease, taken.job
    assert job.id == queued.job.id and job.status == JobStatus.RUNNING
    assert lease.token.startswith("worker-1:") and job.lease_owner == lease.token
    assert lease.attempt == job.attempts == 1
    assert lease.expires_at == job.lease_expires_at == clock.now + LEASE
    assert job.started_at == job.heartbeat_at == clock.now
    assert job.payload == {"n": 1}
    assert await backend.lease("worker-2") is None  # nothing else is due


async def test_a_running_job_is_not_leased_again_before_its_lease_runs_out(
    backend: DatabaseJobBackend, clock: FakeClock
):
    lease = await leased(backend)
    clock.advance(LEASE.total_seconds())  # exactly at expiry: still held
    assert await backend.lease("B") is None
    clock.advance(1)
    again = await backend.lease("B")
    assert again is not None and again.lease.job_id == lease.job_id
    assert again.lease.attempt == 2 and again.lease.token.startswith("B:")


async def test_a_heartbeat_extends_the_lease(backend: DatabaseJobBackend, clock: FakeClock):
    lease = await leased(backend)
    clock.advance(20)
    beat = await backend.heartbeat(lease)
    assert beat.expires_at == clock.now + LEASE and not beat.cancel_requested
    clock.advance(20)  # past the first expiry, inside the second
    assert await backend.lease("B") is None
    await backend.complete(beat)


async def test_lease_order_priority_then_run_after_then_id(
    backend: DatabaseJobBackend, clock: FakeClock
):
    early = clock.now - dt.timedelta(minutes=5)
    a = (await backend.enqueue(JobSpec(kind="k"))).job.id
    b = (await backend.enqueue(JobSpec(kind="k", run_after=early))).job.id
    c = (await backend.enqueue(JobSpec(kind="k", priority=5))).job.id
    d = (await backend.enqueue(JobSpec(kind="k"))).job.id
    later = (await backend.enqueue(JobSpec(kind="k", run_after=clock.now + LEASE))).job.id
    order = []
    while (taken := await backend.lease("A")) is not None:
        order.append(taken.job.id)
    assert order == [c, b, a, d]
    clock.advance(LEASE.total_seconds())
    taken = await backend.lease("A", kinds=["k"])
    assert taken is not None and taken.job.id == later


async def test_a_lease_with_nothing_to_do_never_waits_for_the_lock(
    engine: AsyncEngine, clock: FakeClock, backend: DatabaseJobBackend
):
    """An idle worker's poll takes no lock, so it never makes a request's write fail.

    On SQLite, a request that has read in a deferred transaction and then
    writes fails at once with ``database is locked`` while another connection
    holds the write lock. Here the job that is running, the job that waits for
    it and a job of another kind give a lease nothing to do: it must answer at
    once, even while another connection holds the lock. Once the running job's
    lease runs out, there is work again, and the lease takes it.
    """
    running = await leased(backend)
    await backend.enqueue(JobSpec(kind="after", depends_on=running.job_id))
    await backend.enqueue(JobSpec(kind="other"))
    async with holding_the_lock(engine, running.job_id):
        assert await asyncio.wait_for(backend.lease("B", kinds=["synthetic", "after"]), 1) is None
    clock.advance(LEASE.total_seconds() + 1)
    taken = await backend.lease("B", kinds=["synthetic", "after"])
    assert taken is not None and taken.job.id == running.job_id


async def test_lease_only_the_kinds_asked_for(backend: DatabaseJobBackend):
    await backend.enqueue(JobSpec(kind="download"))
    assert await backend.lease("A", kinds=[]) is None
    assert await backend.lease("A", kinds=["notify"]) is None
    taken = await backend.lease("A", kinds=["notify", "download"])
    assert taken is not None and taken.job.kind == "download"


async def test_concurrent_leasers_never_take_the_same_job(engine: AsyncEngine, clock: FakeClock):
    backend = DatabaseJobBackend(engine, clock=clock, lease_for=LEASE)
    ids = {(await backend.enqueue(JobSpec(kind="synthetic"))).job.id for _ in range(24)}
    taken: list[int] = []

    async def worker(name: str) -> None:
        while (got := await backend.lease(name)) is not None:
            taken.append(got.job.id)
            await backend.complete(got.lease)

    await asyncio.gather(*(worker(f"w{n}") for n in range(4)))
    assert sorted(taken) == sorted(ids)


async def test_an_expired_cancelling_job_is_cancelled_not_leased(
    backend: DatabaseJobBackend, clock: FakeClock
):
    lease = await leased(backend)
    waiting = await backend.enqueue(JobSpec(kind="after", depends_on=lease.job_id))
    await backend.cancel(lease.job_id)
    clock.advance(LEASE.total_seconds() + 1)
    assert await backend.lease("B") is None
    job = await backend.get(lease.job_id)
    assert job is not None and job.status == JobStatus.CANCELLED and job.lease_owner is None
    after = await backend.get(waiting.job.id)
    assert after is not None and after.status == JobStatus.CANCELLED
    assert after.cancelled_with_id == lease.job_id


async def test_an_expired_lease_on_the_last_attempt_fails_the_job(
    backend: DatabaseJobBackend, clock: FakeClock
):
    lease = await leased(backend, max_attempts=2)
    clock.advance(LEASE.total_seconds() + 1)
    second = await backend.lease("B")
    assert second is not None and second.lease.attempt == 2
    clock.advance(LEASE.total_seconds() + 1)
    assert await backend.lease("C") is None
    job = await backend.get(lease.job_id)
    assert job is not None and job.status == JobStatus.FAILED and job.finished_at == clock.now
    assert job.error is not None and job.error["code"] == "job.lease_expired"
    assert job.error["retryable"] is True


async def test_a_job_an_expired_lease_failed_gets_one_line_in_the_server_log(
    backend: DatabaseJobBackend, clock: FakeClock, caplog: pytest.LogCaptureFixture
):
    """OPS-2, #338: as one its handler failed does, and only once it has failed."""
    lease = await leased(backend, max_attempts=2)
    clock.advance(LEASE.total_seconds() + 1)
    assert await backend.lease("B") is not None  # an attempt was left: no line
    assert [r for r in caplog.records if r.name == "boardtape.jobs.failure"] == []
    clock.advance(LEASE.total_seconds() + 1)
    assert await backend.lease("C") is None
    (record,) = [r for r in caplog.records if r.name == "boardtape.jobs.failure"]
    assert record.levelname == "ERROR"
    assert record.getMessage() == (
        f"job {lease.job_id} (synthetic) failed: job.lease_expired: "
        "The job's worker stopped responding during its last allowed attempt."
    )
    assert await backend.lease("D") is None  # and not again
    assert len([r for r in caplog.records if r.name == "boardtape.jobs.failure"]) == 1


# ---------------------------------------------------------------- lease-expiry hook


class ExpiryHook:
    """An ``on_lease_expired`` hook that records each call, and logs a line for the job.

    The line stands for whatever its owner writes: it must commit with the
    job's ending. ``seen`` is the job's status as the transaction reads it.
    """

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[int, str, str]] = []
        self.fail = fail

    async def __call__(self, conn: Any, job: Any) -> None:
        seen = (await conn.execute(select(jobs.c.status).where(jobs.c.id == job.id))).scalar()
        self.calls.append((job.id, job.status, seen))
        await conn.execute(
            insert(cast(Table, JobLog.__table__)).values(
                job_id=job.id, attempt=job.attempts, level="info", message="synthetic hook"
            )
        )
        if self.fail:
            raise RuntimeError("synthetic hook failure")


async def hook_lines(engine: AsyncEngine, job_id: int) -> list[str]:
    log = cast(Table, JobLog.__table__)
    async with engine.connect() as conn:
        rows = await conn.execute(select(log.c.message).where(log.c.job_id == job_id))
        return [row.message for row in rows]


async def test_the_lease_expiry_hook_gets_each_job_an_expiry_ended_in_its_transaction(
    engine: AsyncEngine, clock: FakeClock
):
    hook = ExpiryHook()
    backend = DatabaseJobBackend(engine, clock=clock, lease_for=LEASE, on_lease_expired=hook)
    last = await leased(backend, max_attempts=1)
    cancelling = await leased(backend, owner="B")
    await backend.cancel(cancelling.job_id)
    retried = await leased(backend, owner="C", max_attempts=2)
    clock.advance(LEASE.total_seconds() + 1)

    again = await backend.lease("D")
    # The one with attempts left is leased again, and is no ending.
    assert again is not None and again.job.id == retried.job_id
    assert sorted(hook.calls) == sorted(
        [
            (last.job_id, JobStatus.FAILED, JobStatus.FAILED),
            (cancelling.job_id, JobStatus.CANCELLED, JobStatus.CANCELLED),
        ]
    )
    assert await hook_lines(engine, last.job_id) == ["synthetic hook"]
    assert await hook_lines(engine, cancelling.job_id) == ["synthetic hook"]


async def test_the_lease_expiry_hook_is_not_called_for_a_job_its_handler_ended(
    engine: AsyncEngine, clock: FakeClock
):
    hook = ExpiryHook()
    backend = DatabaseJobBackend(engine, clock=clock, lease_for=LEASE, on_lease_expired=hook)
    lease = await leased(backend, max_attempts=1)
    assert await backend.fail(lease, SyntheticError("synthetic failure")) == JobStatus.FAILED
    clock.advance(LEASE.total_seconds() + 1)
    assert await backend.lease("B") is None
    assert hook.calls == []


async def test_a_failing_lease_expiry_hook_rolls_back_only_its_own_writes(
    engine: AsyncEngine, clock: FakeClock, caplog: pytest.LogCaptureFixture
):
    hook = ExpiryHook(fail=True)
    backend = DatabaseJobBackend(engine, clock=clock, lease_for=LEASE, on_lease_expired=hook)
    lease = await leased(backend, max_attempts=1)
    clock.advance(LEASE.total_seconds() + 1)
    queued = await backend.enqueue(JobSpec(kind="next"))

    taken = await backend.lease("B")
    assert taken is not None and taken.job.id == queued.job.id  # leasing goes on
    job = await backend.get(lease.job_id)
    assert job is not None and job.status == JobStatus.FAILED
    assert job.error is not None and job.error["code"] == "job.lease_expired"
    assert await hook_lines(engine, lease.job_id) == []
    assert "the lease-expiry hook failed" in caplog.text


async def test_a_naive_clock_is_refused(engine: AsyncEngine):
    backend = DatabaseJobBackend(engine, clock=lambda: dt.datetime(2026, 3, 1))
    with pytest.raises(ValueError, match="naive"):
        await backend.enqueue(JobSpec(kind="synthetic"))


# ---------------------------------------------------------------- outcomes


async def test_complete_stores_the_result_and_clears_the_lease(
    backend: DatabaseJobBackend, clock: FakeClock
):
    lease = await leased(backend)
    await backend.fail(lease, SyntheticError("first"), retry_at=clock.now)
    lease = (await backend.lease("A")).lease  # type: ignore[union-attr]
    clock.advance(5)
    assert await backend.complete(lease, {"files": 2}) == JobStatus.SUCCEEDED
    job = await backend.get(lease.job_id)
    assert job is not None and job.result == {"files": 2} and job.error is None
    assert job.finished_at == clock.now and job.lease_owner is None and job.lease_expires_at is None


async def test_progress_is_stored(backend: DatabaseJobBackend):
    lease = await leased(backend)
    report = {"fraction": 0.25, "stage": "download", "message": "Synthetic", "done": 1, "total": 4}
    await backend.progress(lease, report)
    job = await backend.get(lease.job_id)
    assert job is not None and job.progress == report


async def test_fail_with_retry_queues_the_job_again(backend: DatabaseJobBackend, clock: FakeClock):
    lease = await leased(backend)
    error = SyntheticError("synthetic outage", hint="Wait.")
    retry_at = clock.now + dt.timedelta(minutes=2)
    assert await backend.fail(lease, error, retry_at=retry_at) == JobStatus.QUEUED
    job = await backend.get(lease.job_id)
    assert job is not None and job.run_after == retry_at and job.finished_at is None
    assert job.error == error_fields(error) and job.lease_owner is None and job.attempts == 1
    assert await backend.lease("A") is None  # not before retry_at
    clock.advance(120)
    again = await backend.lease("A")
    assert again is not None and again.lease.attempt == 2


@pytest.mark.parametrize(
    ("error", "attempts_left"),
    [
        (SyntheticError("permanent", retryable=False), True),
        (SyntheticError("transient"), False),
        (PluginError("plugin.synthetic", "from a plugin", hint="Check it."), True),
    ],
    ids=["not-retryable", "no-attempts-left", "plugin-error"],
)
async def test_fail_without_a_retry_fails_the_job(
    backend: DatabaseJobBackend, clock: FakeClock, error: Any, attempts_left: bool
):
    lease = await leased(backend, max_attempts=2 if attempts_left else 1)
    assert await backend.fail(lease, error, retry_at=clock.now) == JobStatus.FAILED
    job = await backend.get(lease.job_id)
    assert job is not None and job.finished_at == clock.now
    assert job.error == error_fields(error)
    assert job.error is not None and set(job.error) == {"code", "message", "hint", "retryable"}


async def test_release_requeues_without_counting_the_attempt(
    backend: DatabaseJobBackend, clock: FakeClock
):
    lease = await leased(backend)
    assert await backend.release(lease) == JobStatus.QUEUED
    job = await backend.get(lease.job_id)
    assert job is not None and job.attempts == 0 and job.lease_owner is None
    again = await backend.lease("A")
    assert again is not None and again.lease.attempt == 1 and again.lease.token != lease.token
    with pytest.raises(LeaseLostError):
        await backend.heartbeat(lease)


@pytest.mark.parametrize(
    ("write", "status"),
    [
        ("complete", JobStatus.SUCCEEDED),
        ("fail", JobStatus.CANCELLED),
        ("release", JobStatus.CANCELLED),
    ],
)
async def test_how_a_cancelling_job_ends(backend: DatabaseJobBackend, write: str, status: str):
    lease = await leased(backend)
    waiting = await backend.enqueue(JobSpec(kind="after", depends_on=lease.job_id))
    await backend.cancel(lease.job_id)
    assert await WRITES[write](backend, lease) == status
    after = await backend.get(waiting.job.id)
    assert after is not None
    assert after.status == (
        JobStatus.QUEUED if status == JobStatus.SUCCEEDED else JobStatus.CANCELLED
    )
    # #232: a job taken along by a cancel says whose; the cancelled job itself does not.
    assert after.cancelled_with_id == (None if status == JobStatus.SUCCEEDED else lease.job_id)
    ended = await backend.get(lease.job_id)
    assert ended is not None and ended.cancelled_with_id is None


# ---------------------------------------------------------------- cancel and retry


async def test_cancel_a_queued_job(backend: DatabaseJobBackend, clock: FakeClock):
    queued = await backend.enqueue(JobSpec(kind="synthetic"))
    job = await backend.cancel(queued.job.id)
    assert job is not None and job.status == JobStatus.CANCELLED and job.finished_at == clock.now
    assert await backend.lease("A") is None


async def test_a_cancel_records_each_job_it_takes_along(backend: DatabaseJobBackend):
    """#232: every queued job behind the cancelled one, however far, names it."""
    first = await backend.enqueue(JobSpec(kind="first"))
    second = await backend.enqueue(JobSpec(kind="second", depends_on=first.job.id))
    third = await backend.enqueue(JobSpec(kind="third", depends_on=second.job.id))
    other = await backend.enqueue(JobSpec(kind="other"))
    cancelled = await backend.cancel(first.job.id)
    assert cancelled is not None and cancelled.cancelled_with_id is None
    for taken in (second, third):
        job = await backend.get(taken.job.id)
        assert job is not None and job.status == JobStatus.CANCELLED
        assert job.cancelled_with_id == first.job.id
    alone = await backend.cancel(other.job.id)
    assert alone is not None and alone.cancelled_with_id is None


async def test_a_retry_clears_whose_cancel_took_the_job_along(backend: DatabaseJobBackend):
    first = await backend.enqueue(JobSpec(kind="first"))
    second = await backend.enqueue(JobSpec(kind="second", depends_on=first.job.id))
    await backend.cancel(first.job.id)
    retried = await backend.retry(second.job.id)
    assert retried is not None and retried.status == JobStatus.QUEUED
    assert retried.cancelled_with_id is None


async def test_cancel_a_running_job_asks_it_to_stop(backend: DatabaseJobBackend):
    lease = await leased(backend)
    job = await backend.cancel(lease.job_id)
    assert job is not None and job.status == JobStatus.CANCELLING and job.lease_owner == lease.token
    assert (await backend.cancel(lease.job_id)).status == JobStatus.CANCELLING  # type: ignore[union-attr]


async def test_cancel_a_finished_or_missing_job(backend: DatabaseJobBackend):
    lease = await leased(backend)
    await backend.complete(lease)
    before = await backend.get(lease.job_id)
    assert await backend.cancel(lease.job_id) == before
    assert await backend.cancel(10**9) is None


async def test_retry_a_failed_job(backend: DatabaseJobBackend, clock: FakeClock):
    lease = await leased(backend, max_attempts=1)
    await backend.progress(lease, {"fraction": 0.5})
    await backend.fail(lease, SyntheticError("synthetic"))
    clock.advance(60)
    job = await backend.retry(lease.job_id)
    assert job is not None and job.status == JobStatus.QUEUED and job.attempts == 0
    assert job.error is None and job.progress is None and job.finished_at is None
    assert job.run_after == clock.now
    again = await backend.lease("A")
    assert again is not None and again.job.id == lease.job_id and again.lease.attempt == 1


async def test_retry_an_active_or_missing_job_changes_nothing(backend: DatabaseJobBackend):
    queued = await backend.enqueue(JobSpec(kind="synthetic"))
    assert await backend.retry(queued.job.id) == queued.job
    assert await backend.retry(10**9) is None


async def test_retry_returns_the_active_job_that_has_the_key(backend: DatabaseJobBackend):
    lease = await leased(backend, dedupe_key="synthetic:1")
    await backend.cancel(lease.job_id)
    await backend.release(lease)  # now cancelled
    newer = await backend.enqueue(JobSpec(kind="synthetic", dedupe_key="synthetic:1"))
    assert newer.created
    retried = await backend.retry(lease.job_id)
    assert retried == newer.job
    old = await backend.get(lease.job_id)
    assert old is not None and old.status == JobStatus.CANCELLED


# ---------------------------------------------------------------- dedupe keys


async def test_enqueue_returns_the_active_job_with_the_key(backend: DatabaseJobBackend):
    first = await backend.enqueue(JobSpec(kind="download", dedupe_key="download:1:item-a"))
    second = await backend.enqueue(
        JobSpec(kind="download", dedupe_key="download:1:item-a", payload={"ignored": True})
    )
    other = await backend.enqueue(JobSpec(kind="download", dedupe_key="download:1:item-b"))
    unkeyed = [await backend.enqueue(JobSpec(kind="download")) for _ in range(2)]
    assert first.created and not second.created and second.job == first.job
    assert other.created and other.job.id != first.job.id
    assert all(e.created for e in unkeyed) and unkeyed[0].job.id != unkeyed[1].job.id


@pytest.mark.parametrize("ending", ["complete", "fail", "cancel"])
async def test_a_finished_job_frees_its_key(backend: DatabaseJobBackend, ending: str):
    lease = await leased(backend, dedupe_key="download:1:item-a")
    running = await backend.enqueue(JobSpec(kind="download", dedupe_key="download:1:item-a"))
    assert not running.created and running.job.id == lease.job_id
    if ending == "complete":
        await backend.complete(lease)
    elif ending == "fail":
        await backend.fail(lease, SyntheticError("synthetic", retryable=False))
    else:
        await backend.cancel(lease.job_id)
        await backend.release(lease)
    again = await backend.enqueue(JobSpec(kind="download", dedupe_key="download:1:item-a"))
    assert again.created and again.job.id != lease.job_id


async def test_concurrent_enqueues_with_one_key_make_one_job(engine: AsyncEngine, clock: FakeClock):
    backends = [DatabaseJobBackend(engine, clock=clock) for _ in range(8)]
    results = await asyncio.gather(
        *(b.enqueue(JobSpec(kind="download", dedupe_key="download:1:item-a")) for b in backends)
    )
    assert sum(r.created for r in results) == 1
    assert len({r.job.id for r in results}) == 1


async def test_the_database_refuses_two_active_jobs_with_one_key(engine: AsyncEngine):
    row = {"kind": "k", "status": JobStatus.QUEUED, "dedupe_key": "same", "payload": {}}
    async with engine.begin() as conn:
        finished = {**row, "status": JobStatus.SUCCEEDED, "finished_at": START}
        await conn.execute(insert(jobs).values(**finished))
        await conn.execute(insert(jobs).values(**finished))  # finished jobs keep their keys
        await conn.execute(insert(jobs).values(**row))
        await conn.execute(insert(jobs).values(**{**row, "dedupe_key": None}))
        await conn.execute(insert(jobs).values(**{**row, "dedupe_key": None}))
    with pytest.raises(IntegrityError):
        async with engine.begin() as conn:
            await conn.execute(insert(jobs).values(**row))


# ---------------------------------------------------------------- dependencies


async def test_a_job_waits_for_its_dependency_to_succeed(backend: DatabaseJobBackend):
    first = await backend.enqueue(JobSpec(kind="download"))
    second = await backend.enqueue(JobSpec(kind="import", depends_on=first.job.id, priority=9))
    taken = await backend.lease("A")
    assert taken is not None and taken.job.id == first.job.id
    assert await backend.lease("B") is None
    await backend.complete(taken.lease)
    after = await backend.lease("B")
    assert after is not None and after.job.id == second.job.id


async def test_a_job_waiting_on_a_failure_waits_for_its_retry(backend: DatabaseJobBackend):
    first = await backend.enqueue(JobSpec(kind="download", max_attempts=1))
    second = await backend.enqueue(JobSpec(kind="import", depends_on=first.job.id))
    taken = await backend.lease("A")
    assert taken is not None
    await backend.fail(taken.lease, SyntheticError("synthetic"))
    assert await backend.lease("A") is None
    waiting = await backend.get(second.job.id)
    assert waiting is not None and waiting.status == JobStatus.QUEUED
    await backend.retry(first.job.id)
    again = await backend.lease("A")
    assert again is not None and again.job.id == first.job.id
    await backend.complete(again.lease)
    after = await backend.lease("A")
    assert after is not None and after.job.id == second.job.id


async def test_cancel_cancels_the_jobs_that_wait_on_it(backend: DatabaseJobBackend):
    first = await backend.enqueue(JobSpec(kind="download"))
    second = await backend.enqueue(JobSpec(kind="import", depends_on=first.job.id))
    third = await backend.enqueue(JobSpec(kind="notify", depends_on=second.job.id))
    unrelated = await backend.enqueue(JobSpec(kind="notify"))
    await backend.cancel(first.job.id)
    for job_id, status in [
        (second.job.id, JobStatus.CANCELLED),
        (third.job.id, JobStatus.CANCELLED),
        (unrelated.job.id, JobStatus.QUEUED),
    ]:
        job = await backend.get(job_id)
        assert job is not None and job.status == status


async def test_a_missing_dependency_is_refused(backend: DatabaseJobBackend):
    with pytest.raises(JobNotFoundError) as raised:
        await backend.enqueue(JobSpec(kind="import", depends_on=10**9))
    assert raised.value.code == "job.not_found"


def test_the_revision_and_the_model_index_the_same_active_jobs():
    """``migrate --check`` compares an index's columns and uniqueness, not its ``WHERE``."""
    from boardtape.db.models import ACTIVE_DEDUPE_KEY

    (revision,) = Path(migrate.SCRIPT_LOCATION, "versions").glob("0001_*.py")
    assert f'ACTIVE_DEDUPE_KEY = "{ACTIVE_DEDUPE_KEY}"' in revision.read_text(encoding="utf-8")
    (index,) = [i for i in jobs.indexes if i.name == "uq_jobs_active_dedupe_key"]
    for dialect in ("sqlite", "postgresql"):
        assert str(index.dialect_options[dialect]["where"]) == ACTIVE_DEDUPE_KEY
