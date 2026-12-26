# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""SEC-7: no secret reaches a log line, an API response, an audit entry or a job log.

Each case drives Boardtape through one path with known, synthetic secret
values, and the test then searches everything Boardtape put out for each
of them:

- every log record, at every level, from every logger (with its traceback),
  and every line the server's log makes of it, as text and as JSON;
- every API response the case's clients received: status line, headers and
  body. ``Set-Cookie`` is the one header left out, since putting the session
  token there is its job; the token must still appear nowhere else;
- every row of the tables in ``SCANNED_TABLES``: the audit log, the jobs
  (with their stored errors) and the job log.

Every case runs twice: once as in production, and once with ``database.echo``
on, when SQLAlchemy logs every statement the server runs. The engine hides the
statements' parameters (``hide_parameters``), so a password typed into the
username field of the sign-in form reaches no log line then either.

A secret is meant to appear in exactly one place, such as a new API key in
the answer that creates it. A case marks that response with
``out.reveals(response, value)``: the response is left out of the search,
and the test checks the value really was in it, so the case is known to have
fed the secret through.

**Adding a case.** Write a function that takes a ``Run`` and decorate it with
``@case``. Register each secret it uses with ``run.secret(name, value)``
before or after it appears (a session cookie is known only once it is set),
and drive Boardtape with ``run.client()``, whose responses are recorded, or
anything else whose output goes to the log or the scanned tables. Use
``run.signed_in()`` for a client with a session, and ``in_engine(run, work)``
to work on the case's database directly, as the job cases do. For a new kind
of output, add its table to ``SCANNED_TABLES``. Make each value with
``synthetic(label)``: random for each run, so that it cannot appear by
chance, and so that no secret-shaped text is committed for a secret scanner
to flag.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar
from unittest import mock
from urllib.parse import quote, quote_plus

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

import boardtape.builtin.source_youtube.versions as youtube_versions
import boardtape.cli.doctor as doctor
import boardtape.diagnostics.checks as diagnostic_checks
from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.sessions import SESSION_COOKIE
from boardtape.auth.setup import SetupState, create_administrator
from boardtape.builtin.source_youtube.versions import Component
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import JobStatus
from boardtape.jobs import (
    Backoff,
    DatabaseJobBackend,
    JobLogEntry,
    JobRecord,
    JobSpec,
    Worker,
    WorkerJobContext,
    job_log_writer,
    write_job_log,
)
from boardtape.jobs.redact import REDACTOR
from boardtape.logging import JsonFormatter, TextFormatter
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape_sdk import HealthStatus, JobContext, PluginContext, PluginError, PluginHealth

#: Every table a secret must never reach. ``secrets`` holds plugin secrets
#: encrypted: neither its rows nor any other may hold one in clear (CFG-6).
SCANNED_TABLES: tuple[str, ...] = (
    "audit_log",
    "jobs",
    "job_logs",
    "plugin_instances",
    "secrets",
)

USERNAME = "synthetic-sec7-admin"


def synthetic(label: str) -> str:
    """A secret value for this run only: random, so no secret-shaped text is committed."""
    return f"sec7-{label}-{secrets.token_urlsafe(12)}"


PASSWORD = synthetic("password")


@dataclass
class Run:
    """One case's instance, its secrets, and the outputs to search."""

    app: FastAPI
    secrets: dict[str, str] = field(default_factory=dict)
    responses: list[httpx.Response] = field(default_factory=list)
    revealed: list[tuple[httpx.Response, str]] = field(default_factory=list)
    clients: list[TestClient] = field(default_factory=list)
    #: Anything else a case received, such as what a command printed: (where, text).
    printed: list[tuple[str, str]] = field(default_factory=list)

    def secret(self, name: str, value: str) -> str:
        """Search every output for ``value``; ``name`` says which secret it is in a failure."""
        assert len(value) >= 12, f"{name}: too short to search for safely"
        self.secrets[name] = value
        return value

    def client(self) -> TestClient:
        """A client whose every response is searched. Started; closed at the end."""
        c = TestClient(self.app, base_url="http://localhost", raise_server_exceptions=False)
        c.event_hooks["response"] = [self._keep]
        c.__enter__()
        self.clients.append(c)
        return c

    def signed_in(self) -> TestClient:
        """A client signed in as ``USERNAME``, its session cookie registered as a secret."""
        c = self.client()
        r = c.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD})
        assert r.status_code == 204, r.text
        self.secret("session cookie", c.cookies[SESSION_COOKIE])
        return c

    def reveals(self, response: httpx.Response, value: str) -> None:
        """``response`` is the one place ``value`` belongs: not searched, but must hold it."""
        self.revealed.append((response, value))

    def _keep(self, response: httpx.Response) -> None:
        response.read()
        self.responses.append(response)

    def close(self) -> None:
        for c in self.clients:
            c.__exit__(None, None, None)


@dataclass(frozen=True)
class Case:
    """A path to feed secrets through, and whether its instance starts with an administrator."""

    drive: Callable[[Run], None]
    administrator: bool


#: The cases, by name.
CASES: dict[str, Case] = {}


def case(*, administrator: bool = True) -> Callable[[Callable[[Run], None]], Callable[[Run], None]]:
    """Register a SEC-7 case. ``administrator=False`` starts before setup (``USERNAME`` absent)."""

    def register(drive: Callable[[Run], None]) -> Callable[[Run], None]:
        CASES[drive.__name__] = Case(drive, administrator)
        return drive

    return register


# ---- Cases --------------------------------------------------------------------------


@case()
def signing_in(run: Run) -> None:
    """Sign-in: wrong passwords, an overlong one, malformed bodies, the throttle, success."""
    wrong = run.secret("wrong password", synthetic("wrong"))
    overlong = run.secret("overlong password", synthetic("overlong") + "x" * 2000)
    c = run.client()
    for username in (USERNAME, "synthetic-sec7-nobody"):
        c.post("/api/v1/auth/sign-in", json={"username": username, "password": wrong})
    c.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": overlong})
    # A password typed in the username field is not kept either.
    c.post("/api/v1/auth/sign-in", json={"username": wrong, "password": wrong})
    c.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": 123456789012345})
    c.post(
        "/api/v1/auth/sign-in",
        content=f'{{"username": "{USERNAME}", "password": "{wrong}"',  # not JSON
        headers={"Content-Type": "application/json"},
    )
    c.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": [wrong]})
    run.secret("password", PASSWORD)
    run.signed_in().get("/api/v1/auth/session")
    for _ in range(6):  # into the throttle
        c.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": wrong})


@case()
def changing_the_password(run: Run) -> None:
    """The password form: a wrong current password, a rejected new one, then a change."""
    run.secret("password", PASSWORD)
    wrong = run.secret("wrong current password", synthetic("wrong-current"))
    new = run.secret("new password", synthetic("new"))
    rejected = run.secret("rejected new password", synthetic("too-long") + "y" * 1100)
    c = run.signed_in()
    c.post("/api/v1/auth/password", json={"current_password": wrong, "new_password": new})
    c.post("/api/v1/auth/password", json={"current_password": PASSWORD, "new_password": rejected})
    c.post("/api/v1/auth/password", json={"current_password": PASSWORD, "new_password": new})
    c.post("/api/v1/auth/end-other-sessions")
    c.post("/api/v1/auth/sign-out")
    c.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": new})


@case()
def resetting_the_password(run: Run) -> None:
    """The reset form (ADR-0032), refused outside Home Assistant with what was typed in it."""
    new = run.secret("new password", synthetic("reset"))
    run.signed_in().post("/api/v1/auth/reset-password", json={"new_password": new})


@case()
def api_keys(run: Run) -> None:
    """A key: created (its one showing), listed, used, refused, revoked, then refused again."""
    c = run.signed_in()
    created = c.post("/api/v1/auth/keys", json={"name": "synthetic sec7 script"})
    key = run.secret("API key", created.json()["key"])
    run.reveals(created, key)
    c.get("/api/v1/auth/keys")
    script = run.client()
    script.get("/api/v1/audit-log", headers={"Authorization": f"Bearer {key}"})
    script.post("/api/v1/auth/sign-out", headers={"Authorization": f"Bearer {key}"})
    near = run.secret("near-miss key", key[:-4] + "Zz9Q")
    script.get("/api/v1/audit-log", headers={"Authorization": f"Bearer {near}"})
    c.delete(f"/api/v1/auth/keys/{created.json()['id']}")
    script.get("/api/v1/audit-log", headers={"Authorization": f"Bearer {key}"})
    c.get("/api/v1/audit-log")


@case()
def a_session_cookie_that_has_ended(run: Run) -> None:
    """An unknown or signed-out session cookie is refused without being echoed."""
    c = run.signed_in()
    c.post("/api/v1/auth/sign-out")
    stale = run.client()
    forged = run.secret("forged cookie", secrets.token_urlsafe(32))  # a token's shape
    stale.cookies.set(SESSION_COOKIE, forged)
    stale.get("/api/v1/auth/session")


@case(administrator=False)
def setting_up(run: Run) -> None:
    """The setup wizard: wrong tokens, a rejected password, then the administrator."""
    token = run.secret("setup token", run.app.state.setup.issue_token())
    wrong = run.secret("wrong setup token", secrets.token_urlsafe(20))  # a token's shape
    admin_password = run.secret("setup password", synthetic("setup"))
    c = run.client()
    body = {"username": "synthetic-sec7-second", "password": admin_password}
    c.post("/api/v1/setup", json={**body, "token": wrong})
    c.post("/api/v1/setup", json={**body, "token": token, "password": "short"})
    c.post("/api/v1/setup", json={**body, "token": token})


# ---- Plugin secrets (work package 4.2) ----------------------------------------------


class Sec7PlayerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retries: int = Field(default=1, ge=0, le=5)
    token: SecretStr
    webhook_secret: SecretStr | None = None

    @field_validator("token")
    @classmethod
    def _no_bang(cls, value: SecretStr) -> SecretStr:
        if "!" in value.get_secret_value():  # a careless plugin that names the value
            raise ValueError(f"{value.get_secret_value()} is not a token")
        return value


class Sec7Player:
    """A player whose health check and failures name its secret, as a careless plugin might."""

    id: ClassVar[str] = "sec7"
    version: ClassVar[str] = "1.0"
    requires_sdk: ClassVar[str] = ">=0.1.0.dev0,<0.2"
    capabilities: ClassVar[frozenset[str]] = frozenset()
    config_model: ClassVar[type[BaseModel]] = Sec7PlayerConfig

    def __init__(self, config: Sec7PlayerConfig, context: PluginContext) -> None:
        self.context = context
        self.config = config

    async def health(self) -> PluginHealth:
        token = self.context.secrets.get("token")
        self.context.log.info("checking with token %s", token)
        if self.config.retries == 0:
            raise RuntimeError(f"refused {token} and {self.context.secrets.get('webhook_secret')}")
        return PluginHealth(status=HealthStatus.OK, message=f"ok for {token}", hint=str(token))

    async def aclose(self) -> None:
        return None

    def wants(self, *_: object) -> bool:
        return False

    async def notify(self, *_: object) -> None:
        return None


@case()
def boot_time_settings(run: Run) -> None:
    """The boot-time settings, with a password in the database's address (CFG-2)."""
    password = run.secret("database password", synthetic("database"))
    c = run.signed_in()
    started_with = run.app.state.settings
    url = f"postgresql+psycopg://boardtape:{password}@db.invalid/boardtape"
    run.app.state.settings = Settings(database=DatabaseSettings(url=url))
    try:
        assert "db.invalid" in c.get("/api/v1/settings").text
    finally:
        run.app.state.settings = started_with


@case()
def plugin_secrets(run: Run) -> None:
    """A plugin instance's secrets: set, refused, listed, replaced, cleared, health-checked."""
    token = run.secret("plugin token", synthetic("plugin-token"))
    webhook = run.secret("webhook secret", synthetic("webhook"))
    replaced = run.secret("replacing plugin token", synthetic("plugin-token-2"))
    refused = run.secret("refused plugin token", synthetic("refused") + "!")
    in_config = run.secret("plugin token sent as config", synthetic("in-config"))
    c = run.signed_in()  # the lifespan has started: put the synthetic plugin in place
    shared = run.app.state.plugin_instances
    run.app.state.plugin_instances = PluginInstances(
        [LoadedPlugin("boardtape.players", "sec7", Sec7Player, None)], shared.key, shared.http
    )
    url = "/api/v1/plugins/instances"
    body = {"kind": "player", "plugin": "sec7", "name": "Synthetic SEC-7 player"}
    try:
        c.post(url, json={**body, "secrets": {"token": refused}})
        c.post(url, json={**body, "config": {"token": in_config}})
        created = c.post(url, json={**body, "secrets": {"token": token, "webhook_secret": webhook}})
        assert created.status_code == 201, created.text
        one = f"{url}/{created.json()['id']}"
        c.get("/api/v1/plugins")
        c.get(url)
        c.get(one)
        c.post(f"{one}/health")
        c.patch(one, json={"config": {"retries": 9}, "secrets": {"token": replaced}})
        c.patch(one, json={"secrets": {"token": refused}})
        c.patch(one, json={"config": {"retries": 0}})
        c.post(f"{one}/health")  # the plugin raises, naming both secrets
        c.patch(one, json={"secrets": {"token": replaced, "webhook_secret": None}})
        c.post(f"{one}/health")
        c.get(one)
        c.get("/api/v1/audit-log")
    finally:
        for value in (token, webhook, replaced):
            REDACTOR.discard(value)


@case()
def a_youtube_sources_credentials(run: Run) -> None:
    """The YouTube source's cookies and proxy password: refused, saved, used and cleared (7.3).

    Each cookie value is a secret, not only the text of all of them. The real
    plugin runs here, so yt-dlp is asked for its version, and the sidecar for an
    answer it does not give.
    """
    cookie = run.secret("cookie value", synthetic("cookie"))
    refused = run.secret("refused cookie value", synthetic("refused-cookie"))
    password = run.secret("proxy password", synthetic("proxy") + "/@")
    run.secret("proxy password in a URL", quote(password, safe=""))
    text = f".youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\t{cookie}\n"
    c = run.signed_in()
    url = "/api/v1/plugins/instances"
    (default,) = c.get(url, params={"kind": "source"}).json()["items"]
    one = f"{url}/{default['id']}"
    config = {
        "pot_base_url": "http://127.0.0.1:9",
        "cookies_notice_acknowledged": True,
        "proxy": "http://proxy.invalid:3128",
        "proxy_username": "dj",
    }
    credentials = {"cookies": text, "proxy_password": password}
    try:
        assert c.patch(one, json={"secrets": credentials}).status_code == 422  # not acknowledged
        for broken in (f"SAPISID={refused}", json.dumps([{"value": refused}])):
            r = c.patch(one, json={"config": config, "secrets": {"cookies": broken}})
            assert r.status_code == 422
        for wrong in (
            {"proxy": f"http://dj:{quote(password, safe='')}@proxy.invalid:3128"},
            {"pot_base_url": f"http://dj:{quote(password, safe='')}@pot.invalid/?x"},
            {"cookies": text},
            {"extra_args": ["--proxy", f"http://dj:{quote(password, safe='')}@proxy.invalid"]},
            {"extra_args": ["--add-headers", f"Cookie:SAPISID={refused}"]},
        ):
            assert c.patch(one, json={"config": {**config, **wrong}}).status_code == 422
        saved = c.patch(one, json={"config": config, "secrets": credentials})
        assert saved.status_code == 200, saved.text
        c.get(url)
        c.get("/api/v1/plugins")
        assert c.get(f"{one}/downloader").status_code == 200
        c.post(f"{one}/health")
        c.patch(one, json={"config": {}, "secrets": dict.fromkeys(credentials)})
        c.get("/api/v1/audit-log")
    finally:
        for value in credentials.values():
            REDACTOR.discard(value)


# ---- Job logs (work package 3.5) ----------------------------------------------------


def in_engine(run: Run, work: Callable[[AsyncEngine], Awaitable[Any]]) -> Any:
    """Run ``work`` on an engine of the case's own database, and dispose of it."""

    async def go() -> Any:
        engine = create_engine(run.app.state.settings.database_url)
        try:
            return await work(engine)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def job_secrets(run: Run) -> dict[str, str]:
    """A value of each kind of secret a job could meet, registered with the case.

    The setup token and a plugin's secret are registered with ``REDACTOR`` as
    the server does: the setup token when it is issued, a plugin secret when
    the secret store decrypts it. The case drops them again with
    ``forget_job_secrets``.
    """
    values = {
        kind: run.secret(kind, synthetic(kind.replace(" ", "-")))
        for kind in (
            "password",
            "session key",
            "api key",
            "cookie value",
            "webhook secret",
            "po token",
            "plugin secret",
        )
    }
    values["setup token"] = run.secret("setup token", SetupState().issue_token())
    REDACTOR.add(values["plugin secret"])
    return values


def forget_job_secrets(values: dict[str, str]) -> None:
    REDACTOR.discard(values["plugin secret"])
    REDACTOR.discard(values["setup token"])


def job_log_lines(s: dict[str, str]) -> list[str]:
    """Every way the secrets might turn up in what a job, or the worker, logs."""
    lines = [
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
        # A plugin's secret, bare.
        f"The synthetic plugin answered for {s['plugin secret']}",
    ]
    # Every secret is fed through: the case tests what it means to.
    assert all(any(value in line for line in lines) for value in s.values())
    return lines


def read_the_job(run: Run, job_id: int) -> None:
    """The job routes that show a job's log and error: the list, the detail, the log."""
    c = run.signed_in()
    for path in ("/api/v1/jobs", f"/api/v1/jobs/{job_id}", f"/api/v1/jobs/{job_id}/log"):
        r = c.get(path, params={"limit": 200} if path.endswith("/log") else None)
        assert r.status_code == 200, r.text


@case()
def a_job_that_logs_secrets(run: Run) -> None:
    """A job's log lines, warnings and traceback, the worker's entries, and a failure.

    What a job logs reaches the job log and, through ``boardtape.jobs.job``, the
    server log; its failure's message and hint reach ``jobs.error``, which the
    job routes and the event stream show.
    """
    values = job_secrets(run)
    lines = job_log_lines(values)

    async def work(engine: AsyncEngine) -> int:
        backend = DatabaseJobBackend(engine)
        job = (await backend.enqueue(JobSpec(kind="synthetic.sec7"))).job
        leased = await backend.lease("synthetic-host:1", kinds=["synthetic.sec7"])
        assert leased is not None
        context = WorkerJobContext(
            job_id=job.id,
            library_id=None,
            attempt=leased.lease.attempt,
            workdir=Path(run.app.state.settings.data_dir),
            clock=lambda: dt.datetime.now(dt.UTC),
        )
        for line in lines:
            context.log.info(line)
            context.log.info("%s", line)  # the same, as a format argument
            context.emit_warning("synthetic.warning", line, hint=line)
        try:
            raise RuntimeError(lines[0])
        except RuntimeError:
            context.log.exception("The step failed: %s", lines[1])
        for line in lines:  # what the worker adds about an attempt
            context.add_log("error", line, code="synthetic.failed", hint=line)
        await write_job_log(engine, context.take_log())
        await backend.fail(
            leased.lease,
            PluginError(code="synthetic.failed", message=" | ".join(lines), hint=lines[-1]),
        )
        return job.id

    try:
        job_id = in_engine(run, work)
        read_the_job(run, job_id)
    finally:
        forget_job_secrets(values)


@case()
def a_worker_whose_jobs_fail_with_secrets(run: Run) -> None:
    """The server log's line for each attempt that ends on an error (#338).

    One job fails, is retried, and fails for good, with every secret in its
    error's message; another stops on an unexpected error whose text and
    traceback hold them.
    """
    values = job_secrets(run)
    lines = job_log_lines(values)

    async def coded(job: JobRecord, context: JobContext) -> None:
        raise PluginError(code="synthetic.failed", message="\n".join(lines), retryable=True)

    async def unexpected(job: JobRecord, context: JobContext) -> None:
        raise RuntimeError("\n".join(lines))

    async def work(engine: AsyncEngine) -> list[int]:
        backend = DatabaseJobBackend(engine)
        ids = [
            (await backend.enqueue(JobSpec(kind=kind, max_attempts=2))).job.id
            for kind in ("synthetic.coded", "synthetic.unexpected")
        ]
        worker = Worker(
            backend,
            {"synthetic.coded": coded, "synthetic.unexpected": unexpected},
            work_dir=Path(run.app.state.settings.data_dir) / "work",
            write_log=job_log_writer(engine),
            backoff=Backoff(first=dt.timedelta(milliseconds=10)),
            poll_every=dt.timedelta(milliseconds=10),
        )
        await worker.start()
        try:
            for _ in range(1000):
                found = [await backend.get(job_id) for job_id in ids]
                if all(job is not None and job.status == JobStatus.FAILED for job in found):
                    break
                await asyncio.sleep(0.01)
            else:
                raise AssertionError("the jobs did not fail")
        finally:
            await worker.stop()
        return ids

    try:
        for job_id in in_engine(run, work):
            read_the_job(run, job_id)
    finally:
        forget_job_secrets(values)


@case()
def the_diagnostics_report(run: Run) -> None:
    """The report from the API and from ``doctor``, with secrets in what it reads (7.2).

    A tool's version, yt-dlp's and Deno's messages, and the running server's
    health answer are text from outside Boardtape: each holds every secret.
    """
    values = job_secrets(run)
    lines = job_log_lines(values)

    async def printed(argv: list[str]) -> str:
        return f"{argv[0]} version {values['plugin secret']} api_key={values['api key']}"

    async def versions(executable: Path | None) -> list[Component]:
        del executable
        return [
            Component("yt-dlp", "yt-dlp", "fail", lines[0], "\n".join(lines), lines[-1]),
            Component("deno", "Deno", "warn", lines[-2], " ".join(lines), None),
        ]

    def health(settings: Settings) -> dict[str, str]:
        del settings
        return {"worker": values["plugin secret"], "scheduler": lines[3]}

    try:
        with (
            mock.patch.object(diagnostic_checks, "_printed", printed),
            mock.patch.object(youtube_versions, "check_versions", versions),
            mock.patch.object(doctor, "server_health", health),
        ):
            r = run.signed_in().get("/api/v1/system/diagnostics")
            assert r.status_code == 200, r.text
            report = asyncio.run(doctor.make_report(run.app.state.settings))
        run.printed.append(("doctor's output", report.text))
        run.printed.append(("doctor's report", report.model_dump_json()))
    finally:
        forget_job_secrets(values)


@case()
def writing_the_job_log_directly(run: Run) -> None:
    """``write_job_log`` redacts whoever calls it, not only the worker's context."""
    values = job_secrets(run)
    lines = job_log_lines(values)

    async def work(engine: AsyncEngine) -> int:
        job = (await DatabaseJobBackend(engine).enqueue(JobSpec(kind="synthetic.sec7"))).job
        now = dt.datetime.now(dt.UTC)
        entries = [
            JobLogEntry(
                job_id=job.id,
                library_id=None,
                attempt=1,
                logged_at=now,
                level="info",
                message=line,
                hint=line,
            )
            for line in lines
        ]
        await write_job_log(engine, entries)
        return job.id

    try:
        job_id = in_engine(run, work)
        read_the_job(run, job_id)
    finally:
        forget_job_secrets(values)


# ---- The test -----------------------------------------------------------------------

#: Loggers held at WARNING, as in production. ``database.echo`` logs SQLAlchemy's
#: statements whatever their logger's level, as it does in production.
#: aiosqlite's DEBUG lines show parameters, but nothing in Boardtape turns them on.
QUIET_LOGGERS = ("sqlalchemy", "aiosqlite")

#: What SQLAlchemy logs in place of a statement's parameters.
PARAMETERS_HIDDEN = "[SQL parameters hidden due to hide_parameters=True]"


def make_settings(tmp_path: Path, *, echo: bool = False) -> Settings:
    db = tmp_path / "data" / "boardtape.db"
    return Settings(
        data_dir=tmp_path / "data",
        database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}", echo=echo),
    )


def in_db(settings: Settings, work: Callable[[AsyncSession], Awaitable[Any]]) -> Any:
    async def go() -> Any:
        engine = create_engine(settings.database_url)
        try:
            async with engine.connect() as conn:
                await immediate(conn)  # SQLite: read, then write, beside the app's writers
                async with AsyncSession(bind=conn) as db:
                    result = await work(db)
                    await db.commit()
                    return result
        finally:
            await engine.dispose()

    return asyncio.run(go())


def table_rows(settings: Settings) -> list[tuple[str, str]]:
    """Each row of each scanned table, as text, labelled with its table."""

    async def load(db: AsyncSession) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        for table in SCANNED_TABLES:
            for row in await db.execute(text(f"SELECT * FROM {table}")):
                found.append((f"table {table}", repr(tuple(row))))
        return found

    return in_db(settings, load)


def response_text(response: httpx.Response) -> str:
    """A response as a client sees it, but for ``Set-Cookie``."""
    request = response.request
    lines = [f"{request.method} {request.url} -> {response.status_code}"]
    lines += [f"{k}: {v}" for k, v in response.headers.multi_items() if k.lower() != "set-cookie"]
    lines.append(response.text)
    return "\n".join(lines)


def log_text(record: logging.LogRecord) -> str:
    message = record.getMessage()
    if record.exc_info:
        message += "\n" + logging.Formatter().formatException(record.exc_info)
    if record.stack_info:
        message += "\n" + record.stack_info
    return message


class ServerLog:
    """Both forms of the server's log (``boardtape.logging``), written as events happen."""

    def __init__(self) -> None:
        self.handlers = {
            "text": logging.StreamHandler(io.StringIO()),
            "json": logging.StreamHandler(io.StringIO()),
        }
        self.handlers["text"].setFormatter(TextFormatter())
        self.handlers["json"].setFormatter(JsonFormatter())

    def __enter__(self) -> ServerLog:
        for handler in self.handlers.values():
            logging.getLogger().addHandler(handler)
        return self

    def __exit__(self, *_: object) -> None:
        for handler in self.handlers.values():
            logging.getLogger().removeHandler(handler)

    def write(self, record: logging.LogRecord) -> None:
        for handler in self.handlers.values():
            handler.handle(record)

    def lines(self) -> list[tuple[str, str]]:
        """Each line as written, and a JSON one's strings as a reader decodes them too."""
        found: list[tuple[str, str]] = []
        for form, handler in self.handlers.items():
            for line in handler.stream.getvalue().splitlines():
                found.append((f"{form} log line", line))
                if form == "json":
                    values = json.loads(line).values()
                    found.append(("json log line, decoded", "\n".join(map(str, values))))
        return found


def outputs(
    run: Run,
    settings: Settings,
    records: list[logging.LogRecord],
    server_log: ServerLog | None = None,
) -> list[tuple[str, str]]:
    """Everything Boardtape put out in the case, each with where it came from."""
    found = [(f"log {r.name} {r.levelname}", log_text(r)) for r in records]
    found += server_log.lines() if server_log else []
    found += run.printed
    revealed = {id(response) for response, _ in run.revealed}
    found += [
        (f"response to {r.request.method} {r.request.url.path}", response_text(r))
        for r in run.responses
        if id(r) not in revealed
    ]
    return found + table_rows(settings)


@pytest.mark.usefixtures("not_set_up")
@pytest.mark.parametrize("echo", [False, True], ids=["echo-off", "echo-on"])
@pytest.mark.parametrize("name", sorted(CASES))
def test_no_secret_reaches_any_output(
    name: str,
    echo: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    settings = make_settings(tmp_path, echo=echo)
    migrate.upgrade("head", settings)
    the_case = CASES[name]
    if the_case.administrator:
        in_db(settings, lambda db: create_administrator(db, USERNAME, PASSWORD))
    for quiet in QUIET_LOGGERS:
        caplog.set_level(logging.WARNING, logger=quiet)
    caplog.set_level(logging.DEBUG)  # last: each call also sets the capturing handler's level
    run = Run(create_app(settings))
    with ServerLog() as server_log:
        try:
            the_case.drive(run)
        finally:
            run.close()

    assert server_log.lines(), "the case logged something"
    assert run.secrets, "a case feeds at least one secret"
    assert run.responses, "a case's clients made requests"
    for response, value in run.revealed:
        assert value in response.text, "a revealed secret is in the response that reveals it"
    leaks = [
        f"{secret} in {where}"
        for where, output in outputs(run, settings, caplog.records, server_log)
        for secret, value in run.secrets.items()
        if value in output
    ]
    assert leaks == []
    if echo:  # the case's statements were logged, with their parameters hidden
        assert any(r.getMessage().endswith(PARAMETERS_HIDDEN) for r in caplog.records)


def test_no_secret_reaches_the_server_s_log_from_a_logger_that_does_not_redact():
    """Boardtape's own lines, uvicorn's and a library's: only the log's format cleans them.

    Jobs' and plugins' loggers redact each record before any handler sees it.
    No other logger does, so here the records hold the secrets, and the lines
    must not: messages, arguments, tracebacks, stacks and requested addresses.
    """
    run = Run(FastAPI())
    values = job_secrets(run)
    # A known secret that percent-encoding, or JSON, writes another way.
    odd = run.secret("odd plugin secret", synthetic("odd") + '/"é+& \\')
    REDACTOR.add(odd)
    lines = [*job_log_lines(values), f"The synthetic plugin answered for {odd}"]
    targets = [
        f"/items/{quote(odd, safe='')}?page=2",
        f"/items?q={quote_plus(odd)}&page=2",
        f"/items?page=2&api_key={values['api key']}",
        f"/items?page=2&%61pi%5Fkey={values['api key']}",
        f"/items?next={quote('https://x.test/?token=' + values['session key'], safe='')}",
    ]
    server_log = ServerLog()
    logged = 0

    def write(name: str, message: str, *args: object, **fields: Any) -> None:
        # Straight to the two formats: pytest's own capture of the log does not redact.
        nonlocal logged
        exc_info = fields.pop("exc_info", None)
        server_log.write(
            logging.LogRecord(name, logging.ERROR, __file__, 1, message, args, exc_info, **fields)
        )
        logged += 1

    try:
        for name in ("boardtape.synthetic", "uvicorn.error", "synthetic.library"):
            for line in lines:
                write(name, line)
                write(name, "%s", line)
                write(name, "%d", line)  # a format its argument does not fit
                try:
                    raise RuntimeError(line)
                except RuntimeError as exc:
                    write(name, "It failed", exc_info=(type(exc), exc, exc.__traceback__))
                write(name, "It is here", sinfo=line)
        for target in targets:  # as uvicorn logs a request
            write(
                "uvicorn.access", '%s - "%s %s HTTP/%s" %d',
                "192.0.2.1:50000", "GET", target, "1.1", 200,
            )  # fmt: skip
    finally:
        forget_job_secrets(values)
        REDACTOR.discard(odd)

    # In a line of text, what is not printable is escaped: search for that form too.
    forms = {
        name: {value, quote(value, safe=""), quote_plus(value), json.dumps(value)[1:-1]}
        for name, value in run.secrets.items()
    }
    found = server_log.lines()
    leaks = [
        f"{secret} in {where}: {line}"
        for where, line in found
        for secret, written in forms.items()
        if any(form in line for form in written)
    ]
    assert leaks == []
    assert [where for where, _ in found].count("text log line") == logged
    assert [where for where, _ in found].count("json log line") == logged
    assert sum("page=2" in line for _, line in found) >= 4 * 3  # the rest of an address stays


def test_a_leak_is_found(tmp_path: Path):
    """The search works: a secret planted in a log line, a response and the audit log is found."""
    from boardtape.auth import audit

    settings = make_settings(tmp_path)
    migrate.upgrade("head", settings)
    value = synthetic("planted")
    record = logging.LogRecord(
        "boardtape.test", logging.INFO, __file__, 1, "saw %s", (value,), None
    )

    async def plant(db: AsyncSession) -> None:
        await audit.record(db, audit.SYSTEM, "test.planted", details={"note": value})

    in_db(settings, plant)
    run = Run(FastAPI())
    request = httpx.Request("GET", "http://localhost/api/v1/test")
    run.responses.append(httpx.Response(200, json={"echo": value}, request=request))
    run.secret("planted", value)
    found = [where for where, output in outputs(run, settings, [record]) if value in output]
    assert found == ["log boardtape.test INFO", "response to GET /api/v1/test", "table audit_log"]
