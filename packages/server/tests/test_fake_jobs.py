# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The fake job and the development setting that turns it on (work package 3.7).

The fake job exists for development and for the browser end-to-end test of
milestone M3's exit. These tests check that it is off by default, and absent
then from everything a user can reach, and that with the setting on a
running app queues it, runs it, fails it on request, retries it and cancels
it. They run on SQLite; the backend's own tests cover PostgreSQL. All data is
synthetic.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import Table, insert
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import Actor, Via
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, DevelopmentSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import JobStatus, Role, User
from boardtape.jobs.backend import JobRecord
from boardtape.jobs.fake import FAKE_FAILURE, FAKE_JOB_KIND, FAKE_WARNING, FakeJobs
from boardtape_sdk import PluginError
from boardtape_sdk.testing import FakeJobContext

FAKE_JOBS = "/api/v1/development/fake-jobs"
USER_ID = 1


async def _signed_in(request: Request, db: AsyncSession) -> Actor:
    return Actor(user_id=USER_ID, role=Role.ADMIN, via=Via.SESSION, credential_id=1)


async def _add_user(url: str) -> None:
    engine = create_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                insert(cast(Table, User.__table__)).values(
                    id=USER_ID, username="synthetic-admin", role=Role.ADMIN
                )
            )
    finally:
        await engine.dispose()


def _settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, fake_jobs: bool) -> Settings:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    (tmp_path / "data").mkdir(exist_ok=True)
    url = f"sqlite+aiosqlite:///{tmp_path / 'data' / 'boardtape.db'}"
    settings = Settings(
        data_dir=tmp_path / "data",
        database=DatabaseSettings(url=url),
        development=DevelopmentSettings(fake_jobs=fake_jobs),
    )
    migrate.upgrade("head", settings)
    asyncio.run(_add_user(url))
    return settings


def _client(app: FastAPI) -> TestClient:
    app.state.actor_sources = (_signed_in,)
    return TestClient(app, base_url="http://localhost")


def _job(client: TestClient, job_id: int) -> dict[str, Any]:
    response = client.get(f"/api/v1/jobs/{job_id}")
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def _wait_for(
    client: TestClient, job_id: int, *statuses: str, within: float = 10
) -> dict[str, Any]:
    deadline = time.monotonic() + within
    while True:
        job = _job(client, job_id)
        if job["status"] in statuses:
            return job
        if time.monotonic() > deadline:
            raise AssertionError(f"job {job_id} is {job['status']}, not one of {statuses}")
        time.sleep(0.05)


# ---------------------------------------------------------------- off


def test_the_setting_is_off_by_default():
    assert Settings.model_fields["development"].default == DevelopmentSettings()
    assert DevelopmentSettings().fake_jobs is False


def test_the_environment_turns_it_on(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE__DEVELOPMENT__FAKE_JOBS", "true")
    assert Settings().development.fake_jobs is True


@pytest.fixture
def off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[FastAPI, TestClient]]:
    app = create_app(_settings(tmp_path, monkeypatch, fake_jobs=False))
    with _client(app) as client:
        yield app, client


def test_off_no_handler_is_registered_and_the_route_is_not_found(
    off: tuple[FastAPI, TestClient], caplog: pytest.LogCaptureFixture
):
    app, client = off
    assert app.state.job_handlers == {}
    assert FAKE_JOB_KIND not in app.state.worker._handlers  # pyright: ignore[reportPrivateUsage]
    response = client.post(FAKE_JOBS, json={})
    assert response.status_code == 404
    assert response.json()["code"] == "http.not_found"
    assert client.get("/api/v1/jobs").json()["items"] == []
    assert "fake_jobs" not in caplog.text


def test_off_or_on_a_caller_who_is_not_signed_in_gets_401(off: tuple[FastAPI, TestClient]):
    app, client = off
    app.state.actor_sources = ()
    assert client.post(FAKE_JOBS, json={}).status_code == 401


@pytest.mark.parametrize("fake_jobs", [False, True])
def test_the_route_is_not_in_the_openapi_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_jobs: bool
):
    schema = create_app(_settings(tmp_path, monkeypatch, fake_jobs=fake_jobs)).openapi()
    assert not [path for path in schema["paths"] if "/development" in path]
    assert "FakeJobRequest" not in schema.get("components", {}).get("schemas", {})
    assert "development_fake_jobs_create" not in json.dumps(schema)


# ---------------------------------------------------------------- on


@pytest.fixture
def on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[FastAPI, TestClient]]:
    app = create_app(_settings(tmp_path, monkeypatch, fake_jobs=True))
    with _client(app) as client:
        yield app, client


def test_on_the_server_says_so_at_startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog):
    caplog.set_level(logging.WARNING, logger="boardtape.api.app")
    app = create_app(_settings(tmp_path, monkeypatch, fake_jobs=True))
    assert FAKE_JOB_KIND in app.state.job_handlers
    assert "development.fake_jobs is on" in caplog.text


def test_a_fake_job_is_queued_runs_and_succeeds(on: tuple[FastAPI, TestClient]):
    _, client = on
    response = client.post(FAKE_JOBS, json={"steps": 2, "step_seconds": 0, "warn": True})
    assert response.status_code == 201, response.text
    queued = response.json()
    assert queued["kind"] == FAKE_JOB_KIND
    assert queued["status"] == JobStatus.QUEUED
    assert "payload" not in queued

    done = _wait_for(client, queued["id"], JobStatus.SUCCEEDED)
    assert done["warnings"] == 1
    lines = client.get(f"/api/v1/jobs/{queued['id']}/log").json()["items"]
    assert [line["code"] for line in lines if line["level"] == "warning"] == [FAKE_WARNING]
    assert sum("step" in line["message"] for line in lines if line["level"] == "info") == 2


def test_a_fake_job_fails_on_request_and_a_retry_succeeds(on: tuple[FastAPI, TestClient]):
    _, client = on
    job = client.post(FAKE_JOBS, json={"steps": 1, "step_seconds": 0, "fail_runs": 1}).json()
    failed = _wait_for(client, job["id"], JobStatus.FAILED)
    assert failed["error"]["code"] == FAKE_FAILURE
    assert failed["error"]["retryable"] is False
    assert failed["retry"] == {"available": True, "reason": None}

    retried = client.post(f"/api/v1/jobs/{job['id']}/retry")
    assert retried.status_code == 200, retried.text
    assert _wait_for(client, job["id"], JobStatus.SUCCEEDED)["error"] is None


def test_a_long_fake_job_can_be_cancelled_while_it_runs(on: tuple[FastAPI, TestClient]):
    _, client = on
    job = client.post(FAKE_JOBS, json={"steps": 600, "step_seconds": 0.05}).json()
    _wait_for(client, job["id"], JobStatus.RUNNING)
    cancelled = client.post(f"/api/v1/jobs/{job['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] in (JobStatus.CANCELLING, JobStatus.CANCELLED)
    _wait_for(client, job["id"], JobStatus.CANCELLED)


def test_a_fake_job_can_wait_for_another(on: tuple[FastAPI, TestClient]):
    _, client = on
    first = client.post(FAKE_JOBS, json={"steps": 1, "step_seconds": 0, "fail_runs": 1}).json()
    second = client.post(FAKE_JOBS, json={"depends_on": first["id"], "step_seconds": 0}).json()
    assert second["depends_on_id"] == first["id"]
    _wait_for(client, first["id"], JobStatus.FAILED)
    waiting = _job(client, second["id"])
    assert waiting["status"] == JobStatus.QUEUED
    assert waiting["waits_on"] == {"id": first["id"], "kind": FAKE_JOB_KIND, "status": "failed"}


@pytest.mark.parametrize(
    "body",
    [
        {"steps": 0},
        {"steps": 601},
        {"step_seconds": -1},
        {"step_seconds": 11},
        {"fail_runs": -1},
        {"payload": {"anything": "else"}},
    ],
)
def test_a_fake_job_outside_its_limits_is_refused(
    on: tuple[FastAPI, TestClient], body: dict[str, Any]
):
    _, client = on
    response = client.post(FAKE_JOBS, json=body)
    assert response.status_code == 422, response.text
    assert client.get("/api/v1/jobs").json()["items"] == []


def test_waiting_for_a_job_that_does_not_exist_is_not_found(on: tuple[FastAPI, TestClient]):
    _, client = on
    response = client.post(FAKE_JOBS, json={"depends_on": 999})
    assert response.status_code == 404
    assert "999" in response.json()["message"]


# ---------------------------------------------------------------- the handler


def _record(job_id: int, payload: dict[str, Any]) -> JobRecord:
    return cast(JobRecord, SimpleNamespace(id=job_id, payload=payload))


async def test_the_handler_reports_each_step_and_counts_runs_per_job(tmp_path: Path):
    jobs = FakeJobs()
    context = FakeJobContext(workdir=tmp_path)
    payload = {"steps": 3, "step_seconds": 0, "fail_runs": 2}
    for run in (1, 2):
        with pytest.raises(PluginError) as failure:
            await jobs.run(_record(7, payload), context)
        assert failure.value.code == FAKE_FAILURE
        assert f"run {run}" in failure.value.message
    assert await jobs.run(_record(7, payload), context) == {"steps": 3, "run": 3}
    # Another job keeps its own count.
    with pytest.raises(PluginError):
        await jobs.run(_record(8, payload), context)
    fractions = [event.fraction for event in context.progress_events[:4]]
    assert fractions == [0, 1 / 3, 2 / 3, 1.0]
    assert context.warnings == []
