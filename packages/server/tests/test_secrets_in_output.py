# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""SEC-7: no output carries a secret.

The PRD's requirement: no log line, job log, error, API response, audit entry
or diagnostic contains a password, a session or API key, a setup token, a
cookie value, a webhook secret or a PO token. This test feeds known values
of each through every path that exists so far, and searches every output
for them.

It grows with each milestone (plan work package 2.4 starts it); each path
has its own section. So far:

- **Job logs** (work package 3.5): what a job logs through its context, a
  warning's hint, the worker's own entries, a failure's message and hint in
  ``jobs.error``, and the server log the job's logger propagates to. Outputs
  searched: every ``job_logs`` column, ``jobs.error``, the job routes'
  responses (list, detail, log), the event stream's ``JobSummary``, and the
  captured server log.

All values are synthetic.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from secrets import token_hex
from typing import cast

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy import Table, delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.v1.events import JobSummary
from boardtape.auth.authorize import Actor, Via
from boardtape.auth.setup import SetupState
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import Job, JobLog, Role
from boardtape.jobs import DatabaseJobBackend, JobSpec, WorkerJobContext, write_job_log
from boardtape.jobs.redact import REDACTOR
from boardtape_sdk import PluginError

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
ADMIN = Actor(user_id=1, role=Role.ADMIN, via=Via.SESSION, credential_id=10)
jobs = cast(Table, Job.__table__)
job_logs = cast(Table, JobLog.__table__)

#: The kinds of secret SEC-7 names, and one a plugin holds. Each test makes new
#: random values (``secret_values``): no secret-shaped literal sits in the source.
#: The setup token is issued by ``SetupState``, so it is registered as the server does.
KINDS = (
    "password",
    "session key",
    "api key",
    "setup token",
    "cookie value",
    "webhook secret",
    "po token",
    "plugin secret",
)


def secret_values() -> dict[str, str]:
    """A fresh random value for each kind but the setup token."""
    return {kind: f"synthetic{token_hex(10)}" for kind in KINDS if kind != "setup token"}


def shapes(secrets: dict[str, str]) -> list[str]:
    """Every way the secrets might turn up in what a job, or the worker, logs."""
    s = secrets
    return [
        # A password on a command line, in a URL, in a config dump.
        f"Running tool --password {s['password']} --verbose",
        f"Connecting to https://someone:{s['password']}@feed.example.test/rss",
        f'config: {{"password": "{s["password"]}"}}',
        # A session key or an API key in request headers or a query string.
        f"Request headers: Cookie: boardtape_session={s['session key']}",
        f"Authorization: Bearer {s['api key']}",
        f"X-Api-Key: {s['api key']}",
        f"GET https://api.example.test/items?api_key={s['api key']}&page=2",
        # The setup token, bare.
        f"Unexpected value {s['setup token']} in the input",
        # A cookie value as a server sets it.
        f"Set-Cookie: visitor={s['cookie value']}; Path=/; HttpOnly",
        # A webhook secret, in its URL and as a setting.
        f"Notifying https://hooks.example.test/services/T00/B00/{s['webhook secret']}",
        f"Posting to https://chat.example.test/api/webhooks/42/{s['webhook secret']}",
        f"webhook_secret={s['webhook secret']}",
        # A PO token in a media URL (ADR-0005) and on yt-dlp's command line.
        f"[download] https://rr1.media.example.test/play?id=x&pot={s['po token']}&itag=140",
        f"yt-dlp --po-token web+{s['po token']} --format 140",
        # A plugin's secret, bare: the server registered it when it decrypted it.
        f"The synthetic plugin answered for {s['plugin secret']}",
    ]


# ---------------------------------------------------------------- fixtures


@pytest.fixture
def secrets_known() -> Iterator[dict[str, str]]:
    """The secrets, with the setup token and the plugin secret registered as the server does."""
    setup = SetupState()
    values = dict(secret_values(), **{"setup token": setup.issue_token()})
    REDACTOR.add(values["plugin secret"])  # what the secret store does on decrypting it
    try:
        yield values
    finally:
        REDACTOR.discard(values["plugin secret"])
        REDACTOR.discard(values["setup token"])


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'sec7.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url)
    try:
        await migrate.upgrade_async(engine)
        async with engine.begin() as conn:  # PostgreSQL: a shared database
            await conn.execute(delete(job_logs))
            await conn.execute(delete(jobs))
        yield engine
    finally:
        await engine.dispose()


async def admin(request: Request, db: AsyncSession) -> Actor | None:
    return ADMIN


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
        )
    )
    app.state.engine = engine
    app.state.actor_sources = (admin,)
    return app


def assert_clean(output: str, secrets: dict[str, str], where: str) -> None:
    leaked = [kind for kind, value in secrets.items() if value in output]
    assert not leaked, f"{where} carries: {leaked}"


# ---------------------------------------------------------------- job logs


async def test_job_logs_carry_no_secret(
    app: FastAPI,
    engine: AsyncEngine,
    tmp_path: Path,
    secrets_known: dict[str, str],
    caplog: pytest.LogCaptureFixture,
):
    lines = shapes(secrets_known)
    # Every shape carries its secret before redaction: the test feeds what it means to.
    assert all(any(value in line for value in secrets_known.values()) for line in lines)
    assert {k for k, v in secrets_known.items() if any(v in line for line in lines)} == set(
        secrets_known
    )

    backend = DatabaseJobBackend(engine)
    job = (await backend.enqueue(JobSpec(kind="synthetic.work"))).job
    leased = await backend.lease("host-a:1", kinds=["synthetic.work"])
    assert leased is not None

    # What a job logs and warns through its context, and what the worker adds.
    context = WorkerJobContext(
        job_id=job.id,
        library_id=None,
        attempt=leased.lease.attempt,
        workdir=tmp_path,
        http=httpx.AsyncClient(),
        clock=lambda: dt.datetime.now(dt.UTC),
    )
    with caplog.at_level(logging.INFO, logger="boardtape.jobs.job"):
        for line in lines:
            context.log.info(line)
            context.log.info("%s", line)  # the same, as a format argument
            context.emit_warning("synthetic.warning", line, hint=line)
        try:
            raise RuntimeError(lines[0])
        except RuntimeError:
            context.log.exception("The step failed: %s", lines[1])
    for line in lines:
        context.add_log("error", line, code="synthetic.failed", hint=line)
    await write_job_log(engine, context.take_log())

    # A failure whose message and hint quote the secrets, as a plugin's might.
    await backend.fail(
        leased.lease,
        PluginError(code="synthetic.failed", message=" | ".join(lines), hint=lines[-1]),
    )
    await context.http.aclose()

    async with engine.connect() as conn:
        stored_logs = (await conn.execute(select(job_logs))).all()
        stored_error = (
            await conn.execute(select(jobs.c.error).where(jobs.c.id == job.id))
        ).scalar()
    assert len(stored_logs) >= len(lines) * 4
    assert_clean(repr(stored_logs), secrets_known, "job_logs")
    assert stored_error is not None
    assert_clean(repr(stored_error), secrets_known, "jobs.error")
    assert "[redacted]" in stored_error["message"]
    assert_clean(caplog.text, secrets_known, "the server log")
    assert "[redacted]" in caplog.text

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        responses = [
            await client.get("/api/v1/jobs"),
            await client.get(f"/api/v1/jobs/{job.id}"),
            await client.get(f"/api/v1/jobs/{job.id}/log", params={"limit": 200}),
        ]
    for response in responses:
        assert response.status_code == 200, response.text
        assert_clean(response.text, secrets_known, f"GET {response.url.path}")

    record = await backend.get(job.id)
    assert record is not None
    assert_clean(JobSummary.of(record).model_dump_json(), secrets_known, "the job event")


async def test_job_logs_written_directly_are_redacted_too(
    engine: AsyncEngine, secrets_known: dict[str, str]
):
    """``write_job_log`` redacts whoever calls it, not only the worker's context."""
    from boardtape.jobs import JobLogEntry

    backend = DatabaseJobBackend(engine)
    job = (await backend.enqueue(JobSpec(kind="synthetic.work"))).job
    now = dt.datetime.now(dt.UTC)
    await write_job_log(
        engine,
        [
            JobLogEntry(
                job_id=job.id,
                library_id=None,
                attempt=1,
                logged_at=now,
                level="info",
                message=line,
                hint=line,
            )
            for line in shapes(secrets_known)
        ],
    )
    async with engine.connect() as conn:
        stored = (await conn.execute(select(job_logs.c.message, job_logs.c.hint))).all()
    assert len(stored) == len(shapes(secrets_known))
    assert_clean(repr(stored), secrets_known, "job_logs")
