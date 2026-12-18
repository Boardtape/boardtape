# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""SEC-7: no secret reaches a log line, an API response, an audit entry or a job log.

Each case drives Boardtape through one path with known, synthetic secret
values, and the test then searches everything Boardtape put out for each
of them:

- every log record, at every level, from every logger (with its traceback);
- every API response the case's clients received: status line, headers and
  body. ``Set-Cookie`` is the one header left out, since putting the session
  token there is its job; the token must still appear nowhere else;
- every row of the tables in ``SCANNED_TABLES`` (the audit log, and the job
  log once work package 3.5 adds it).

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
``run.signed_in()`` for a client with a session. For a new kind of output,
such as job logs, add its table to ``SCANNED_TABLES``. Make each value with
``synthetic(label)``: random for each run, so that it cannot appear by
chance, and so that no secret-shaped text is committed for a secret scanner
to flag.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.sessions import SESSION_COOKIE
from boardtape.auth.setup import create_administrator
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine

#: Every table a secret must never reach. Work package 3.5 adds ``job_logs``.
SCANNED_TABLES: tuple[str, ...] = ("audit_log",)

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
            async with AsyncSession(engine) as db:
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


def outputs(
    run: Run, settings: Settings, records: list[logging.LogRecord]
) -> list[tuple[str, str]]:
    """Everything Boardtape put out in the case, each with where it came from."""
    found = [(f"log {r.name} {r.levelname}", log_text(r)) for r in records]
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
    try:
        the_case.drive(run)
    finally:
        run.close()

    assert run.secrets, "a case feeds at least one secret"
    assert run.responses, "a case's clients made requests"
    for response, value in run.revealed:
        assert value in response.text, "a revealed secret is in the response that reveals it"
    leaks = [
        f"{secret} in {where}"
        for where, output in outputs(run, settings, caplog.records)
        for secret, value in run.secrets.items()
        if value in output
    ]
    assert leaks == []
    if echo:  # the case's statements were logged, with their parameters hidden
        assert any(r.getMessage().endswith(PARAMETERS_HIDDEN) for r in caplog.records)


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
