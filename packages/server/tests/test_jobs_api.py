# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The job routes: list, detail, log, retry and cancel (work package 3.5; ACT-1 to ACT-3, ACT-6).

The app is driven over ASGI with ``httpx``, with a fake actor source in
place of a session, and the shared job backend that the lifespan would make.
Jobs are written straight into the table in the state a test needs, keeping
the backend's rule that ``finished_at`` is set exactly when a job is no
longer active. Tests run on SQLite, and on PostgreSQL when
``BOARDTAPE_TEST_DATABASE_URL`` names one. All data is synthetic.
"""

from __future__ import annotations

import datetime as dt
import itertools
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy import Table, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.v1.events import event_bus
from boardtape.api.v1.jobs import job_resource
from boardtape.auth.authorize import (
    INSTANCE,
    JOBS_CANCEL,
    JOBS_LIST,
    JOBS_READ,
    JOBS_RETRY,
    Actor,
    InLibrary,
    Instance,
    Via,
    authorize,
    is_permitted,
)
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Job,
    JobLog,
    JobStatus,
    Library,
    Performance,
    PluginInstance,
    Role,
)
from boardtape.jobs import DatabaseJobBackend, JobRecord
from boardtape.jobs.events import JobChanged
from boardtape.pipeline.core import (
    CHAIN,
    DOWNLOAD,
    PLAN,
    PROBE,
    PUBLISH,
    RENDER,
    REPUBLISH,
    dedupe_key,
)

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
NOW = dt.datetime.now(dt.UTC).replace(microsecond=0)
ADMIN = Actor(user_id=1, role=Role.ADMIN, via=Via.SESSION, credential_id=10)
VIEWER = Actor(user_id=2, role=Role.VIEWER, via=Via.SESSION, credential_id=20)
FINISHED = {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}
jobs = cast(Table, Job.__table__)
job_logs = cast(Table, JobLog.__table__)
libraries = cast(Table, Library.__table__)
performances = cast(Table, Performance.__table__)
plugin_instances = cast(Table, PluginInstance.__table__)


class Source:
    """A fake actor source: the actor every request has."""

    def __init__(self, actor: Actor | None = ADMIN) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'jobs.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url, pool_size=2, max_overflow=0, pool_timeout=2)
    try:
        await migrate.upgrade_async(engine)
        async with engine.begin() as conn:  # PostgreSQL: a shared database
            await conn.execute(delete(job_logs))
            await conn.execute(delete(jobs))
            await conn.execute(delete(performances))
            await conn.execute(delete(libraries))
            await conn.execute(delete(plugin_instances))
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def library(engine: AsyncEngine) -> int:
    return await add_library(engine, "Synthetic Library A")


@pytest.fixture
def source() -> Source:
    return Source()


@pytest.fixture
def app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    engine: AsyncEngine,
    source: Source,
) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
        )
    )
    app.state.engine = engine
    app.state.actor_sources = (source,)
    # What the lifespan would have made: the shared backend, publishing to the bus.
    app.state.job_backend = DatabaseJobBackend(engine, on_change=event_bus(app).job_changed)
    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


# ---------------------------------------------------------------- helpers


async def add_library(engine: AsyncEngine, name: str) -> int:
    async with engine.begin() as conn:
        storage = (
            await conn.execute(
                insert(plugin_instances)
                .values(kind="storage", plugin="local", name=f"storage for {name}", config={})
                .returning(plugin_instances.c.id)
            )
        ).scalar_one()
        return (
            await conn.execute(
                insert(libraries)
                .values(name=name, storage_instance_id=storage)
                .returning(libraries.c.id)
            )
        ).scalar_one()


async def add_job(engine: AsyncEngine, **values: Any) -> int:
    """A job row in the state ``values`` give, with ``finished_at`` set when it is finished."""
    status = values.setdefault("status", JobStatus.QUEUED)
    created = values.setdefault("created_at", NOW)
    values.setdefault("kind", "synthetic.work")
    values.setdefault("run_after", created)
    values.setdefault("updated_at", created)
    values.setdefault("payload", {"url": "https://media.example.test/a"})
    if status in FINISHED:
        values.setdefault("finished_at", created + dt.timedelta(minutes=1))
    if status in (JobStatus.RUNNING, JobStatus.CANCELLING):
        values.setdefault("lease_owner", "host-a:4242:0123456789abcdef")
        values.setdefault("lease_expires_at", NOW + dt.timedelta(minutes=5))
        values.setdefault("started_at", created)
        values.setdefault("attempts", 1)
    async with engine.begin() as conn:
        return (await conn.execute(insert(jobs).values(**values).returning(jobs.c.id))).scalar_one()


async def add_log(engine: AsyncEngine, job_id: int, *lines: tuple[int, str, str]) -> None:
    """Log lines for ``job_id``: (attempt, level, message) each, in order."""
    async with engine.begin() as conn:
        for i, (attempt, level, message) in enumerate(lines):
            await conn.execute(
                insert(job_logs).values(
                    job_id=job_id,
                    attempt=attempt,
                    level=level,
                    message=message,
                    logged_at=NOW + dt.timedelta(seconds=i),
                    code="synthetic.warning" if level == "warning" else None,
                )
            )


async def status_of(engine: AsyncEngine, job_id: int) -> str:
    async with engine.connect() as conn:
        return (await conn.execute(select(jobs.c.status).where(jobs.c.id == job_id))).scalar_one()


FAILURE = {
    "code": "synthetic.failed",
    "message": "The synthetic source refused.",
    "hint": "Try again later.",
    "retryable": True,
}


# ---------------------------------------------------------------- the list


async def test_the_list_is_newest_first_and_pages(client: httpx.AsyncClient, engine: AsyncEngine):
    ids = [await add_job(engine, created_at=NOW - dt.timedelta(minutes=10 - i)) for i in range(5)]
    first = (await client.get("/api/v1/jobs", params={"limit": 2})).json()
    assert [item["id"] for item in first["items"]] == ids[::-1][:2]
    second = (
        await client.get("/api/v1/jobs", params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    third = (
        await client.get("/api/v1/jobs", params={"limit": 2, "cursor": second["next_cursor"]})
    ).json()
    seen = [item["id"] for page in (first, second, third) for item in page["items"]]
    assert seen == ids[::-1]
    assert third["next_cursor"] is None


async def test_jobs_created_at_once_page_by_id(client: httpx.AsyncClient, engine: AsyncEngine):
    ids = [await add_job(engine) for _ in range(3)]
    first = (await client.get("/api/v1/jobs", params={"limit": 2})).json()
    rest = (
        await client.get("/api/v1/jobs", params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    assert [i["id"] for i in first["items"] + rest["items"]] == ids[::-1]


async def test_an_empty_list(client: httpx.AsyncClient):
    r = await client.get("/api/v1/jobs")
    assert r.status_code == 200
    assert r.json() == {"items": [], "next_cursor": None}


async def test_the_list_filters_by_status_and_library(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    other = await add_library(engine, "Synthetic Library B")
    queued = await add_job(engine, library_id=library)
    failed = await add_job(engine, library_id=library, status=JobStatus.FAILED, error=FAILURE)
    running = await add_job(engine, library_id=other, status=JobStatus.RUNNING)
    instance_job = await add_job(engine, status=JobStatus.SUCCEEDED)

    async def ids(**params: Any) -> set[int]:
        r = await client.get("/api/v1/jobs", params=params)
        assert r.status_code == 200, r.text
        return {item["id"] for item in r.json()["items"]}

    assert await ids() == {queued, failed, running, instance_job}
    assert await ids(status="failed") == {failed}
    assert await ids(status=["queued", "running"]) == {queued, running}
    assert await ids(library_id=library) == {queued, failed}
    assert await ids(library_id=other, status="queued") == set()


async def test_an_unknown_status_filter_is_refused(client: httpx.AsyncClient):
    r = await client.get("/api/v1/jobs", params={"status": "exploded"})
    assert r.status_code == 422
    assert r.json()["fields"][0]["field"] == "status.0"  # the first value given


async def test_a_list_item_is_the_stream_summary(client: httpx.AsyncClient, engine: AsyncEngine):
    job_id = await add_job(
        engine,
        status=JobStatus.RUNNING,
        progress={"fraction": 0.5, "stage": "download", "message": None, "done": 5, "total": 10},
        dedupe_key="synthetic:1",
        result=None,
    )
    item = (await client.get("/api/v1/jobs")).json()["items"][0]
    assert item["id"] == job_id
    assert item["status"] == "running"
    assert item["worker"] == "host-a:4242"  # never the lease token
    assert item["progress"]["stage"] == "download"
    assert item["attempts"] == 1
    for hidden in ("payload", "result", "lease_owner", "dedupe_key", "created_by"):
        assert hidden not in item
    assert "0123456789abcdef" not in str(item)


# ---------------------------------------------------------------- detail


async def test_the_detail_of_a_failed_job(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    job_id = await add_job(
        engine, library_id=library, status=JobStatus.FAILED, error=FAILURE, attempts=5
    )
    await add_log(
        engine,
        job_id,
        (1, "info", "Started."),
        (1, "warning", "Slow source."),
        (2, "warning", "Slow source again."),
        (5, "error", "The synthetic source refused."),
    )
    r = await client.get(f"/api/v1/jobs/{job_id}")
    assert r.status_code == 200, r.text
    detail = r.json()
    assert detail["status"] == "failed"
    assert detail["library_id"] == library
    assert detail["error"] == FAILURE
    assert detail["warnings"] == 2
    assert detail["waits_on"] is None
    assert detail["retry"] == {"available": True, "reason": None}
    assert detail["cancel"] == {"available": False, "reason": "The job has finished."}


async def test_a_waiting_job_names_the_job_it_waits_on(
    client: httpx.AsyncClient, engine: AsyncEngine
):
    first = await add_job(engine, kind="synthetic.download", status=JobStatus.RUNNING)
    second = await add_job(engine, kind="synthetic.publish", depends_on_id=first)
    detail = (await client.get(f"/api/v1/jobs/{second}")).json()
    assert detail["depends_on_id"] == first
    assert detail["waits_on"] == {"id": first, "kind": "synthetic.download", "status": "running"}


@pytest.mark.parametrize(
    ("status", "retry", "cancel"),
    [
        (JobStatus.QUEUED, "The job has not finished.", None),
        (JobStatus.RUNNING, "The job has not finished.", None),
        (JobStatus.CANCELLING, "The job is being cancelled.", "The job is being cancelled."),
        (JobStatus.SUCCEEDED, "The job succeeded.", "The job has finished."),
        (JobStatus.FAILED, None, "The job has finished."),
        (JobStatus.CANCELLED, None, "The job was cancelled."),
    ],
)
async def test_the_detail_says_why_an_action_is_not_available(
    client: httpx.AsyncClient,
    engine: AsyncEngine,
    status: JobStatus,
    retry: str | None,
    cancel: str | None,
):
    job_id = await add_job(engine, status=status)
    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["retry"] == {"available": retry is None, "reason": retry}
    assert detail["cancel"] == {"available": cancel is None, "reason": cancel}


async def test_a_missing_job_is_not_found(client: httpx.AsyncClient):
    for method, path in [
        ("GET", "/api/v1/jobs/999999"),
        ("GET", "/api/v1/jobs/999999/log"),
        ("POST", "/api/v1/jobs/999999/retry"),
        ("POST", "/api/v1/jobs/999999/cancel"),
    ]:
        r = await client.request(method, path)
        assert (r.status_code, r.json()["code"]) == (404, "http.not_found"), path


# ---------------------------------------------------------------- the log


async def test_the_log_is_oldest_first_and_pages(client: httpx.AsyncClient, engine: AsyncEngine):
    job_id = await add_job(engine, status=JobStatus.FAILED, error=FAILURE)
    other = await add_job(engine)
    await add_log(engine, job_id, *[(1, "info", f"Line {i}.") for i in range(5)])
    await add_log(engine, other, (1, "info", "Another job's line."))
    first = (await client.get(f"/api/v1/jobs/{job_id}/log", params={"limit": 3})).json()
    assert [line["message"] for line in first["items"]] == ["Line 0.", "Line 1.", "Line 2."]
    rest = (
        await client.get(
            f"/api/v1/jobs/{job_id}/log", params={"limit": 3, "cursor": first["next_cursor"]}
        )
    ).json()
    assert [line["message"] for line in rest["items"]] == ["Line 3.", "Line 4."]
    assert rest["next_cursor"] is None
    line = first["items"][0]
    assert set(line) == {"id", "attempt", "logged_at", "level", "message", "code", "hint"}


async def test_the_log_filters(client: httpx.AsyncClient, engine: AsyncEngine):
    job_id = await add_job(engine, status=JobStatus.FAILED, error=FAILURE)
    await add_log(
        engine,
        job_id,
        (1, "info", "First attempt."),
        (1, "warning", "First warning."),
        (2, "info", "Second attempt."),
        (2, "error", "Second failure."),
    )

    async def messages(**params: Any) -> list[str]:
        r = await client.get(f"/api/v1/jobs/{job_id}/log", params=params)
        assert r.status_code == 200, r.text
        return [line["message"] for line in r.json()["items"]]

    assert await messages(attempt=2) == ["Second attempt.", "Second failure."]
    assert await messages(level=["warning", "error"]) == ["First warning.", "Second failure."]
    everything = (await client.get(f"/api/v1/jobs/{job_id}/log")).json()["items"]
    assert await messages(after_id=everything[1]["id"]) == ["Second attempt.", "Second failure."]
    assert (
        await client.get(f"/api/v1/jobs/{job_id}/log", params={"attempt": 0})
    ).status_code == 422


# ---------------------------------------------------------------- retry


async def test_retry_queues_a_failed_job_again(client: httpx.AsyncClient, engine: AsyncEngine):
    job_id = await add_job(engine, status=JobStatus.FAILED, error=FAILURE, attempts=5)
    r = await client.post(f"/api/v1/jobs/{job_id}/retry")
    assert r.status_code == 200, r.text
    detail = r.json()
    assert (detail["id"], detail["status"], detail["attempts"]) == (job_id, "queued", 0)
    assert detail["error"] is None
    assert detail["finished_at"] is None
    assert detail["cancel"]["available"]
    assert await status_of(engine, job_id) == "queued"


async def test_retry_is_idempotent(client: httpx.AsyncClient, engine: AsyncEngine):
    job_id = await add_job(engine, status=JobStatus.CANCELLED)
    first = await client.post(f"/api/v1/jobs/{job_id}/retry")
    second = await client.post(f"/api/v1/jobs/{job_id}/retry")
    assert first.status_code == second.status_code == 200
    assert first.json()["status"] == second.json()["status"] == "queued"
    assert first.json()["updated_at"] == second.json()["updated_at"]


async def test_retry_leaves_an_active_job_as_it_is(client: httpx.AsyncClient, engine: AsyncEngine):
    job_id = await add_job(engine, status=JobStatus.RUNNING)
    r = await client.post(f"/api/v1/jobs/{job_id}/retry")
    assert r.status_code == 200
    assert r.json()["status"] == "running"


async def test_a_job_that_succeeded_cannot_be_retried(
    client: httpx.AsyncClient, engine: AsyncEngine
):
    job_id = await add_job(engine, status=JobStatus.SUCCEEDED)
    r = await client.post(f"/api/v1/jobs/{job_id}/retry")
    assert (r.status_code, r.json()["code"]) == (409, "job.not_retryable")
    assert await status_of(engine, job_id) == "succeeded"


async def test_retry_answers_with_the_active_job_doing_the_same_work(
    client: httpx.AsyncClient, engine: AsyncEngine
):
    failed = await add_job(
        engine, status=JobStatus.FAILED, error=FAILURE, dedupe_key="synthetic:same"
    )
    active = await add_job(engine, dedupe_key="synthetic:same")
    r = await client.post(f"/api/v1/jobs/{failed}/retry")
    assert r.status_code == 200
    assert (r.json()["id"], r.json()["status"]) == (active, "queued")
    assert await status_of(engine, failed) == "failed"


async def add_chain(
    engine: AsyncEngine, library: int, status: str, after: str, *, later: str | None = None
) -> list[int]:
    """A performance's pipeline jobs: ingest succeeded, the download ``status``, then ``after``.

    ``later``, when given, is the status of the steps after probe. A cancelled
    step behind a cancelled one was taken along by the first of them
    (``cancelled_with_id``), as ``JobBackend.cancel`` leaves them.
    """
    async with engine.begin() as conn:
        performance = (
            await conn.execute(
                insert(performances)
                .values(library_id=library, state="downloading", created_at=NOW, updated_at=NOW)
                .returning(performances.c.id)
            )
        ).scalar_one()
    ids: list[int] = []
    root: int | None = None  # the cancelled step the ones behind it were taken along with
    for kind in CHAIN:
        state = {CHAIN[0]: JobStatus.SUCCEEDED, DOWNLOAD: status, PROBE: after}.get(
            kind, later or after
        )
        cancelled = state == JobStatus.CANCELLED
        job_id = await add_job(
            engine,
            kind=kind,
            status=state,
            library_id=library,
            performance_id=performance,
            dedupe_key=dedupe_key(kind, performance),
            depends_on_id=ids[-1] if ids else None,
            payload={},
            cancelled_with_id=root if cancelled else None,
        )
        root = (root or job_id) if cancelled else None
        ids.append(job_id)
    return ids


async def active_jobs(engine: AsyncEngine) -> list[tuple[int, str, int | None]]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            select(jobs.c.id, jobs.c.kind, jobs.c.depends_on_id)
            .where(jobs.c.finished_at.is_(None))
            .order_by(jobs.c.id)
        )
        return [tuple(row) for row in rows]


async def test_retry_of_a_cancelled_pipeline_step_queues_the_steps_after_it_again(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    """ACT-6, bug #178: a cancel cancelled them with the step; the retry carries it on."""
    ids = await add_chain(engine, library, JobStatus.CANCELLED, after=JobStatus.CANCELLED)
    r = await client.post(f"/api/v1/jobs/{ids[1]}/retry")
    assert r.status_code == 200, r.text
    assert (r.json()["id"], r.json()["status"]) == (ids[1], "queued")
    active = await active_jobs(engine)
    assert active[0] == (ids[1], DOWNLOAD, ids[0])
    assert [kind for _, kind, _ in active[1:]] == list(CHAIN[2:])
    for (previous, _, _), (job_id, _, depends_on) in itertools.pairwise(active):
        assert job_id > ids[-1] and depends_on == previous
    for job_id in ids[2:]:
        assert await status_of(engine, job_id) == "cancelled"

    again = await client.post(f"/api/v1/jobs/{ids[1]}/retry")
    assert again.status_code == 200
    assert await active_jobs(engine) == active  # idempotent: nothing queued twice


async def test_retry_of_a_failed_pipeline_step_queues_nothing_twice(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    """A failure leaves the steps after it queued, waiting on it: the retry finds them."""
    ids = await add_chain(engine, library, JobStatus.FAILED, after=JobStatus.QUEUED)
    r = await client.post(f"/api/v1/jobs/{ids[1]}/retry")
    assert r.status_code == 200, r.text
    assert await active_jobs(engine) == [
        (job_id, kind, previous)
        for job_id, kind, previous in zip(ids[1:], CHAIN[1:], ids[:-1], strict=True)
    ]


@pytest.mark.parametrize("status", [JobStatus.CANCELLED, JobStatus.FAILED])
async def test_retry_of_a_step_waiting_on_an_unfinished_one_retries_the_earliest(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int, status: str
):
    """Bug #184: publish waits on a cancelled render, behind a cancelled or failed download."""
    ids = await add_chain(engine, library, status, after=JobStatus.CANCELLED)
    r = await client.post(f"/api/v1/jobs/{ids[-1]}/retry")
    assert r.status_code == 200, r.text
    assert (r.json()["id"], r.json()["status"], r.json()["kind"]) == (ids[1], "queued", DOWNLOAD)
    active = await active_jobs(engine)
    assert active[0] == (ids[1], DOWNLOAD, ids[0])
    assert [kind for _, kind, _ in active[1:]] == list(CHAIN[2:])
    for (previous, _, _), (job_id, _, depends_on) in itertools.pairwise(active):
        assert job_id > ids[-1] and depends_on == previous
    assert await status_of(engine, ids[-1]) == "cancelled"  # its new job is the last above


async def test_retry_looks_back_past_a_queued_step_to_a_failed_one(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    """Plan, cancelled, waits on probe, still queued, which waits on the failed download."""
    ids = await add_chain(
        engine, library, JobStatus.FAILED, after=JobStatus.QUEUED, later=JobStatus.CANCELLED
    )
    plan = ids[CHAIN.index(PROBE) + 1]
    r = await client.post(f"/api/v1/jobs/{plan}/retry")
    assert r.status_code == 200, r.text
    assert (r.json()["id"], r.json()["status"]) == (ids[1], "queued")
    active = await active_jobs(engine)
    assert active[:2] == [(ids[1], DOWNLOAD, ids[0]), (ids[2], PROBE, ids[1])]
    assert [kind for _, kind, _ in active[2:]] == list(CHAIN[3:])
    for (previous, _, _), (job_id, _, depends_on) in itertools.pairwise(active[1:]):
        assert job_id > ids[-1] and depends_on == previous
    assert active[-1][1] == PUBLISH


async def test_retry_of_a_step_waiting_on_a_running_one_retries_it_alone(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    """The step before it is still running: the retried step waits on it again."""
    ids = await add_chain(
        engine, library, JobStatus.SUCCEEDED, after=JobStatus.RUNNING, later=JobStatus.CANCELLED
    )
    plan = ids[CHAIN.index(PROBE) + 1]
    r = await client.post(f"/api/v1/jobs/{plan}/retry")
    assert r.status_code == 200, r.text
    assert (r.json()["id"], r.json()["status"]) == (plan, "queued")
    active = await active_jobs(engine)
    assert active[:2] == [(ids[2], PROBE, ids[1]), (plan, CHAIN[3], ids[2])]
    assert [kind for _, kind, _ in active[2:]] == list(CHAIN[4:])


async def add_steps(
    engine: AsyncEngine, library: int, steps: list[tuple[str, str, str | None]]
) -> dict[str, int]:
    """A performance's jobs, each waiting on the one before: (kind, status, taken along with).

    The third item names the kind of the job whose cancel took this one along.
    """
    async with engine.begin() as conn:
        performance = (
            await conn.execute(
                insert(performances)
                .values(library_id=library, state="processing", created_at=NOW, updated_at=NOW)
                .returning(performances.c.id)
            )
        ).scalar_one()
    ids: dict[str, int] = {}
    previous: int | None = None
    for kind, status, taken_with in steps:
        previous = ids[kind] = await add_job(
            engine,
            kind=kind,
            status=status,
            library_id=library,
            performance_id=performance,
            dedupe_key=dedupe_key(kind, performance),
            depends_on_id=previous,
            payload={},
            cancelled_with_id=ids[taken_with] if taken_with else None,
        )
    return ids


#: The render an operator cancelled while the plan ran, which then failed (#232).
RENDER_CANCELLED_PLAN_FAILED = [
    *[(kind, JobStatus.SUCCEEDED, None) for kind in CHAIN[:3]],
    (PLAN, JobStatus.FAILED, None),
    (RENDER, JobStatus.CANCELLED, None),
    (PUBLISH, JobStatus.CANCELLED, RENDER),
]


async def test_retry_of_an_earlier_step_leaves_a_step_the_operator_cancelled(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    """PIPE-1, #232: the operator retried the plan, not the render they cancelled."""
    ids = await add_steps(engine, library, RENDER_CANCELLED_PLAN_FAILED)
    r = await client.post(f"/api/v1/jobs/{ids[PLAN]}/retry")
    assert r.status_code == 200, r.text
    assert await active_jobs(engine) == [(ids[PLAN], PLAN, ids[PROBE])]
    assert await status_of(engine, ids[RENDER]) == "cancelled"


async def test_retry_of_a_step_the_operator_cancelled_lifts_its_cancel(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    """#232: retried from the failed plan before it, the render and what it took along run."""
    ids = await add_steps(engine, library, RENDER_CANCELLED_PLAN_FAILED)
    r = await client.post(f"/api/v1/jobs/{ids[RENDER]}/retry")
    assert r.status_code == 200, r.text
    assert r.json()["id"] == ids[PLAN]
    active = await active_jobs(engine)
    assert [kind for _, kind, _ in active] == [PLAN, RENDER, PUBLISH]
    for (previous, _, _), (job_id, _, depends_on) in itertools.pairwise(active):
        assert job_id > ids[PUBLISH] and depends_on == previous


@pytest.mark.parametrize("taken_with", [RENDER, None])
async def test_retry_queues_a_republish_again_only_when_a_cancel_took_it_along(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int, taken_with: str | None
):
    """#232: a republish waiting behind a cancelled render; the operator retries the render."""
    ids = await add_steps(
        engine,
        library,
        [
            *[(kind, JobStatus.SUCCEEDED, None) for kind in CHAIN[:4]],
            (RENDER, JobStatus.CANCELLED, None),
            (PUBLISH, JobStatus.CANCELLED, RENDER),
            (REPUBLISH, JobStatus.CANCELLED, taken_with),
        ],
    )
    r = await client.post(f"/api/v1/jobs/{ids[RENDER]}/retry")
    assert r.status_code == 200, r.text
    active = await active_jobs(engine)
    expected = [RENDER, PUBLISH, REPUBLISH] if taken_with else [RENDER, PUBLISH]
    assert [kind for _, kind, _ in active] == expected
    for (previous, _, _), (_, _, depends_on) in itertools.pairwise(active):
        assert depends_on == previous
    assert await status_of(engine, ids[REPUBLISH]) == "cancelled"


async def test_retry_of_a_republish_behind_a_cancelled_step_retries_from_that_step(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    """A republish waiting on a cancelled publish would wait for good: the publish runs first."""
    ids = await add_steps(
        engine,
        library,
        [
            *[(kind, JobStatus.SUCCEEDED, None) for kind in CHAIN[:5]],
            (PUBLISH, JobStatus.CANCELLED, None),
            (REPUBLISH, JobStatus.CANCELLED, None),  # the operator cancelled both
        ],
    )
    r = await client.post(f"/api/v1/jobs/{ids[REPUBLISH]}/retry")
    assert r.status_code == 200, r.text
    assert r.json()["id"] == ids[PUBLISH]
    active = await active_jobs(engine)
    assert active[0] == (ids[PUBLISH], PUBLISH, ids[RENDER])
    assert [(kind, depends_on) for _, kind, depends_on in active[1:]] == [(REPUBLISH, ids[PUBLISH])]


# ---------------------------------------------------------------- cancel


async def test_cancel_a_queued_job_and_what_waits_on_it(
    client: httpx.AsyncClient, engine: AsyncEngine
):
    job_id = await add_job(engine)
    waiting = await add_job(engine, depends_on_id=job_id)
    r = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert r.status_code == 200, r.text
    detail = r.json()
    assert detail["status"] == "cancelled"
    assert detail["retry"]["available"]
    assert detail["cancel"] == {"available": False, "reason": "The job was cancelled."}
    assert await status_of(engine, waiting) == "cancelled"


async def test_cancel_a_running_job_makes_it_cancelling(
    client: httpx.AsyncClient, engine: AsyncEngine
):
    job_id = await add_job(engine, status=JobStatus.RUNNING)
    first = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    second = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert first.json()["status"] == second.json()["status"] == "cancelling"
    assert first.json()["updated_at"] == second.json()["updated_at"]
    assert first.json()["worker"] == "host-a:4242"


async def test_cancel_a_cancelled_job_changes_nothing(
    client: httpx.AsyncClient, engine: AsyncEngine
):
    job_id = await add_job(engine, status=JobStatus.CANCELLED)
    r = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert (r.status_code, r.json()["status"]) == (200, "cancelled")


async def state_of(engine: AsyncEngine, performance_id: int) -> str:
    async with engine.connect() as conn:
        return (
            await conn.execute(
                select(performances.c.state).where(performances.c.id == performance_id)
            )
        ).scalar_one()


async def performance_of(engine: AsyncEngine, job_id: int) -> int:
    async with engine.connect() as conn:
        return (
            await conn.execute(select(jobs.c.performance_id).where(jobs.c.id == job_id))
        ).scalar_one()


async def test_cancel_of_a_queued_pipeline_step_makes_its_performance_need_attention(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    """PIPE-1 (work package 6.9): at once, with the steps after it cancelled."""
    ids = await add_chain(engine, library, JobStatus.QUEUED, after=JobStatus.QUEUED)
    performance = await performance_of(engine, ids[1])
    r = await client.post(f"/api/v1/jobs/{ids[2]}/cancel")
    assert (r.status_code, r.json()["status"]) == (200, "cancelled")
    assert await state_of(engine, performance) == "needs_attention"
    assert await status_of(engine, ids[1]) == "queued"  # the step before it still runs
    assert [await status_of(engine, job_id) for job_id in ids[3:]] == ["cancelled"] * 3

    listed = (await client.get("/api/v1/performances")).json()["items"]
    assert [item["attention"] for item in listed if item["id"] == performance] == [
        {"job_id": ids[2], "kind": PROBE, "status": "cancelled"}
    ]


async def test_cancel_of_a_running_pipeline_step_waits_for_its_worker(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    """The job is only cancelling: its handler marks the performance as it stops."""
    ids = await add_chain(engine, library, JobStatus.QUEUED, after=JobStatus.QUEUED)
    async with engine.begin() as conn:
        await conn.execute(
            update(jobs)
            .where(jobs.c.id == ids[1])
            .values(
                status=JobStatus.RUNNING,
                lease_owner="host-a:4242:0123456789abcdef",
                lease_expires_at=NOW + dt.timedelta(minutes=5),
                attempts=1,
            )
        )
    performance = await performance_of(engine, ids[1])
    r = await client.post(f"/api/v1/jobs/{ids[1]}/cancel")
    assert (r.status_code, r.json()["status"]) == (200, "cancelling")
    assert await state_of(engine, performance) == "downloading"


async def test_cancel_of_a_job_that_is_not_a_step_changes_no_performance(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
):
    ids = await add_chain(engine, library, JobStatus.SUCCEEDED, after=JobStatus.SUCCEEDED)
    performance = await performance_of(engine, ids[1])
    other = await add_job(engine, kind="tracklist.import", performance_id=performance)
    r = await client.post(f"/api/v1/jobs/{other}/cancel")
    assert (r.status_code, r.json()["status"]) == (200, "cancelled")
    assert await state_of(engine, performance) == "downloading"


async def test_retry_records_when_the_job_was_retried(
    client: httpx.AsyncClient, engine: AsyncEngine
):
    """Work package 6.9: a step that succeeds queues the steps after it only if retried."""
    job_id = await add_job(engine, status=JobStatus.FAILED, error=FAILURE)
    async with engine.connect() as conn:
        retried_at = select(jobs.c.retried_at).where(jobs.c.id == job_id)
        assert (await conn.execute(retried_at)).scalar_one() is None
    r = await client.post(f"/api/v1/jobs/{job_id}/retry")
    assert r.status_code == 200, r.text
    async with engine.connect() as conn:
        assert (await conn.execute(retried_at)).scalar_one() is not None


@pytest.mark.parametrize("status", [JobStatus.SUCCEEDED, JobStatus.FAILED])
async def test_a_finished_job_cannot_be_cancelled(
    client: httpx.AsyncClient, engine: AsyncEngine, status: JobStatus
):
    job_id = await add_job(engine, status=status, error=FAILURE)
    r = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert (r.status_code, r.json()["code"]) == (409, "job.not_cancellable")
    assert await status_of(engine, job_id) == status


# ---------------------------------------------------------------- the backend


async def test_a_change_through_the_routes_reaches_the_event_bus(
    app: FastAPI, client: httpx.AsyncClient, engine: AsyncEngine
):
    job_id = await add_job(engine, status=JobStatus.FAILED, error=FAILURE)
    with event_bus(app).subscribe() as subscription:
        await client.post(f"/api/v1/jobs/{job_id}/retry")
        events = subscription.drain()
    assert [(e.job.id, e.job.status) for e in events if isinstance(e, JobChanged)] == [
        (job_id, "queued")
    ]


async def test_the_routes_use_the_apps_backend_when_it_has_one(
    app: FastAPI, client: httpx.AsyncClient, engine: AsyncEngine
):
    changed: list[JobRecord] = []
    backend = DatabaseJobBackend(engine, on_change=changed.append)
    app.state.job_backend = backend
    job_id = await add_job(engine)
    await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert [(job.id, job.status) for job in changed] == [(job_id, "cancelled")]


# ---------------------------------------------------------------- authorization


async def test_a_job_belongs_to_its_library_or_the_instance(engine: AsyncEngine, library: int):
    in_library = await add_job(engine, library_id=library)
    of_instance = await add_job(engine)
    async with AsyncSession(engine) as db:
        assert await job_resource(in_library, db) == InLibrary(library)
        assert await job_resource(of_instance, db) == INSTANCE


@pytest.mark.parametrize("action", [JOBS_READ, JOBS_RETRY, JOBS_CANCEL])
def test_a_jobs_actions_apply_to_a_library_or_the_instance(action):
    for resource in (InLibrary(3), INSTANCE):
        assert is_permitted(ADMIN, action, resource)
        assert not is_permitted(VIEWER, action, resource)
    assert JOBS_LIST.scope is Instance
    with pytest.raises(TypeError, match=r"jobs\.list applies to Instance, not InLibrary"):
        authorize(ADMIN, JOBS_LIST, InLibrary(3))


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/jobs"),
        ("GET", "/api/v1/jobs/{id}"),
        ("GET", "/api/v1/jobs/{id}/log"),
        ("POST", "/api/v1/jobs/{id}/retry"),
        ("POST", "/api/v1/jobs/{id}/cancel"),
    ],
)
async def test_an_actor_who_may_not_is_refused(
    client: httpx.AsyncClient,
    engine: AsyncEngine,
    source: Source,
    library: int,
    method: str,
    path: str,
):
    job_id = await add_job(engine, library_id=library, status=JobStatus.FAILED, error=FAILURE)
    source.actor = VIEWER
    r = await client.request(method, path.format(id=job_id))
    assert (r.status_code, r.json()["code"]) == (403, "auth.forbidden")
    source.actor = None
    r = await client.request(method, path.format(id=job_id))
    assert (r.status_code, r.json()["code"]) == (401, "auth.unauthenticated")
    assert await status_of(engine, job_id) == "failed"


# ---------------------------------------------------------------- OpenAPI


def test_the_openapi_entries(app: FastAPI):
    schema = app.openapi()
    paths = schema["paths"]
    operations = {
        ("/api/v1/jobs", "get"): "jobs_list",
        ("/api/v1/jobs/{job_id}", "get"): "jobs_get",
        ("/api/v1/jobs/{job_id}/log", "get"): "jobs_log",
        ("/api/v1/jobs/{job_id}/retry", "post"): "jobs_retry",
        ("/api/v1/jobs/{job_id}/cancel", "post"): "jobs_cancel",
    }
    for (path, method), operation_id in operations.items():
        operation = paths[path][method]
        assert operation["operationId"] == operation_id
        assert operation["tags"] == ["jobs"]
        assert "default" in operation["responses"]  # ErrorResponse
    components = schema["components"]["schemas"]
    assert {"JobSummary", "JobDetail", "JobLogLine", "JobAction", "JobWaitsOn"} <= set(components)
    assert "payload" not in components["JobDetail"]["properties"]
    list_params = {p["name"] for p in paths["/api/v1/jobs"]["get"]["parameters"]}
    assert list_params == {"status", "library_id", "limit", "cursor"}
