# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""First-run setup: the token, the setup routes, the gate before setup and the closed state.

SETUP-1 to SETUP-5, HA-8 and ADR-0023 decision 17. Every test here uses the
real "is there an administrator" check (``not_set_up``) on a migrated SQLite
database. All names are synthetic.
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession
from typer.testing import CliRunner

from boardtape import cli
from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.setup_gate import passes_before_setup
from boardtape.auth import setup as auth_setup
from boardtape.auth.passwords import PASSWORD_RULE, PasswordTooShort, verify_password
from boardtape.auth.sessions import SESSION_COOKIE
from boardtape.auth.setup import (
    MAX_TOKEN_FAILURES,
    TOKEN_LINE_PREFIX,
    SetupState,
    create_administrator,
    setup_host_allowed,
)
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings, ServerSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import Role, Session, User

pytestmark = pytest.mark.usefixtures("not_set_up")

PASSWORD = "synthetic-password-0123"
USERNAME = "synthetic-admin"
TOKEN_LINE = re.compile(rf"^{re.escape(TOKEN_LINE_PREFIX)}(?P<token>[A-Za-z0-9_-]+)$", re.M)


def make_settings(tmp_path: Path, **kw: Any) -> Settings:
    db = tmp_path / "data" / "boardtape.db"
    return Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}"), **kw
    )


@pytest.fixture(autouse=True)
def no_bundled_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")


def migrated_app(tmp_path: Path, **kw: Any) -> FastAPI:
    settings = make_settings(tmp_path, **kw)
    migrate.upgrade("head", settings)
    return create_app(settings)


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    """A fresh instance with no administrator; ``serve`` would have issued a token."""
    return migrated_app(tmp_path)


def issue(app: FastAPI) -> str:
    return app.state.setup.issue_token()


def local(app: FastAPI, **kw: Any) -> TestClient:
    return TestClient(app, base_url="http://localhost", follow_redirects=False, **kw)


def form(token: str | None, username: str = USERNAME, password: str = PASSWORD) -> dict[str, Any]:
    body: dict[str, Any] = {"username": username, "password": password}
    if token is not None:
        body["token"] = token
    return body


def users(app: FastAPI) -> list[User]:
    async def load() -> list[User]:
        engine = create_engine(app.state.settings.database_url)
        try:
            async with engine.connect() as connection:
                rows = await connection.execute(select(User))
                return [User(**row._mapping) for row in rows]
        finally:
            await engine.dispose()

    return asyncio.run(load())


def add_admin_elsewhere(app: FastAPI) -> None:
    """As ``boardtape create-admin`` would, from another process."""

    async def add() -> None:
        engine = create_engine(app.state.settings.database_url)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    insert(User).values(username="synthetic-cli-admin", role=Role.ADMIN)
                )
        finally:
            await engine.dispose()

    asyncio.run(add())


# ---- the token ------------------------------------------------------------------


def test_a_token_is_long_random_and_only_itself():
    state = SetupState()
    token = state.issue_token()
    assert re.fullmatch(r"[A-Za-z0-9_-]{27}", token)
    assert SetupState().issue_token() != token
    assert state.check_token(f"  {token}\n")  # pasted with whitespace
    assert not state.check_token(token[:-1])
    assert not state.check_token("")
    assert not state.check_token(None)
    assert state.check_token(token)


def test_without_a_token_nothing_is_accepted():
    assert not SetupState().check_token("")
    assert not SetupState().check_token("anything")


def test_five_wrong_tokens_end_it_and_the_log_says_what_next(caplog: pytest.LogCaptureFixture):
    state = SetupState()
    token = state.issue_token()
    with caplog.at_level(logging.WARNING, logger="boardtape.auth.setup"):
        for _ in range(MAX_TOKEN_FAILURES - 1):
            assert not state.check_token("wrong")
        assert state.token_issued and not caplog.records
        assert not state.check_token("wrong")
    assert not state.token_issued
    assert not state.check_token(token)
    [record] = caplog.records
    message = record.getMessage()
    assert "refused 5 times" in message and "Restart" in message and "create-admin" in message
    assert token not in message


@pytest.mark.parametrize("presented", ["cl\u00e9", "\u4ee4\u724c", "token\udc80"])
def test_a_token_with_a_character_outside_ascii_is_refused_and_counted(presented: str):
    # hmac.compare_digest raises on text that is not ASCII (#514).
    state = SetupState()
    token = state.issue_token()
    for _ in range(MAX_TOKEN_FAILURES - 1):
        assert not state.check_token(presented)
    assert state.token_issued
    assert state.check_token(token)
    assert not state.check_token(f"{token}\u00e9")
    assert not state.token_issued


def test_marking_setup_complete_drops_the_token():
    state = SetupState()
    token = state.issue_token()
    state.mark_complete()
    assert not state.check_token(token)


async def test_create_administrator_adds_one_with_a_hashed_password(tmp_path: Path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'boardtape.db'}"
    await migrate.upgrade_async(url)
    engine = create_engine(url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            user = await create_administrator(db, f" {USERNAME}\t", PASSWORD)
            assert user.id is not None
            assert (user.username, user.role) == (USERNAME, Role.ADMIN)
            assert user.password_hash and verify_password(PASSWORD, user.password_hash).ok
            with pytest.raises(PasswordTooShort):
                await create_administrator(db, "synthetic-other", "short")
            with pytest.raises(ValueError, match="username"):
                await create_administrator(db, "   ", PASSWORD)
            await db.commit()
        assert await auth_setup.admin_exists(engine)  # the real check (not_set_up)
    finally:
        await engine.dispose()


# ---- the host rule (SETUP-3) ----------------------------------------------------


@pytest.mark.parametrize(
    ("host", "base_url", "allowed"),
    [
        ("localhost", None, True),
        ("localhost:8000", None, True),
        ("boardtape.localhost:8000", None, True),
        ("127.0.0.1:8000", None, True),
        ("127.1.2.3", None, True),
        ("[::1]:8000", None, True),
        ("192.0.2.10:8000", None, False),
        ("[2001:db8::1]", None, False),
        ("boardtape.example", None, False),
        ("boardtape.example", "https://boardtape.example", True),
        ("BOARDTAPE.example:443", "https://boardtape.example/", True),
        ("other.example", "https://boardtape.example", False),
        ("192.0.2.10:8000", "http://192.0.2.10:8000", True),
        ("[2001:db8::1]:8000", "http://[2001:db8::1]:8000", True),
        ("localhost", "https://boardtape.example", True),  # loopback stays open
        ("", None, False),
        (None, None, False),
        ("[::1", None, False),
    ],
)
def test_the_wizard_answers_loopback_and_the_base_url_only(
    host: str | None, base_url: str | None, allowed: bool
):
    assert setup_host_allowed(host, base_url) is allowed


# ---- before setup: every other route goes to setup (SETUP-1) ---------------------


@pytest.mark.parametrize(
    ("path", "passes"),
    [
        ("/api/v1/system/health", True),
        ("/api/v1/setup", True),
        ("/api/v1/openapi.json", True),
        ("/api/docs", True),
        ("/setup", True),
        ("/setup/library", True),
        ("/assets/index-abc123.js", True),
        ("/favicon.svg", True),
        ("/cut-opener.js", True),
        ("/", False),
        ("/ingest", False),
        ("/archive/42", False),
        ("/api/v1/jobs", False),
        ("/api/v1/setupx", False),
        ("/setupx", False),
        ("/api/v1/system/health.json", False),
    ],
)
def test_what_passes_before_setup(path: str, passes: bool):
    assert passes_before_setup(path) is passes


def test_before_setup_the_api_answers_503_and_pages_redirect(app: FastAPI):
    with local(app) as client:
        assert client.get("/api/v1/system/health").status_code == 200
        api = client.get("/api/v1/libraries")
        assert api.status_code == 503
        assert api.json() == {
            "code": "setup.required",
            "message": "Boardtape is not set up yet.",
            "hint": (
                "Open the setup page on the computer Boardtape runs on to create the "
                "administrator, or run `boardtape create-admin`."
            ),
            "retryable": False,
            "fields": [],
        }
        for page in ("/", "/ingest", "/archive/42"):
            r = client.get(page)
            assert (r.status_code, r.headers["location"]) == (307, "/setup"), page
            assert r.headers["cache-control"] == "no-store"
            assert "content-security-policy" in r.headers  # the outer layers still apply
        assert client.head("/").status_code == 307
        write = client.post("/ingest", json={})
        assert (write.status_code, write.json()["code"]) == (503, "setup.required")
        assert client.get("/api/v1/openapi.json").status_code == 200
        assert client.get("/favicon.svg").status_code == 404  # served (or not) as a file


def test_the_redirect_keeps_the_path_prefix(app: FastAPI):
    with TestClient(
        app, base_url="http://localhost", root_path="/synthetic-prefix", follow_redirects=False
    ) as client:
        r = client.get("/synthetic-prefix/archive")
    assert (r.status_code, r.headers["location"]) == (307, "/synthetic-prefix/setup")


def test_the_host_guard_still_answers_first(app: FastAPI):
    client = TestClient(app, base_url="http://rebinding.example", follow_redirects=False)
    with client:
        r = client.get("/api/v1/libraries")
    assert (r.status_code, r.json()["code"]) == (400, "request.host_not_allowed")


# ---- the setup routes -----------------------------------------------------------


def test_setup_says_what_the_form_must_say(app: FastAPI):
    issue(app)
    with local(app) as client:
        r = client.get("/api/v1/setup")
    assert r.status_code == 200
    assert r.json() == {
        "password_rule": PASSWORD_RULE,
        "min_password_length": 12,
        "max_password_length": 1024,
    }


def test_setup_creates_the_administrator_signs_them_in_and_closes(app: FastAPI):
    token = issue(app)
    with local(app) as client:
        r = client.post("/api/v1/setup", json=form(token, username=f"  {USERNAME} "))
        assert r.status_code == 201, r.text
        body = r.json()
        assert body == {"id": body["id"], "username": USERNAME, "role": "admin"}
        cookie = r.headers["set-cookie"]
        assert cookie.startswith(f"{SESSION_COOKIE}=") and "HttpOnly" in cookie
        assert client.cookies.get(SESSION_COOKIE)

        # Setup is closed for good: both routes are gone, the token with them.
        assert client.get("/api/v1/setup").status_code == 404
        again = client.post("/api/v1/setup", json=form(token, username="synthetic-second"))
        assert (again.status_code, again.json()["code"]) == (404, "http.not_found")
        # And nothing redirects to setup any more: the API answers the new administrator.
        assert client.get("/").status_code == 200
        assert client.get("/api/v1/libraries").status_code == 200

    [user] = users(app)
    assert (user.username, user.role) == (USERNAME, Role.ADMIN)
    assert user.password_hash and user.password_hash.startswith("$argon2id$")
    assert verify_password(PASSWORD, user.password_hash).ok
    assert not app.state.setup.token_issued

    async def sessions() -> list[int]:
        engine = create_engine(app.state.settings.database_url)
        try:
            async with engine.connect() as connection:
                return list(await connection.scalars(select(Session.user_id)))
        finally:
            await engine.dispose()

    assert asyncio.run(sessions()) == [user.id]


def test_a_missing_a_wrong_and_a_reused_token_get_the_same_answer(app: FastAPI):
    token = issue(app)
    answers = []
    with local(app) as client:
        answers.append(client.post("/api/v1/setup", json=form(None)))
        answers.append(client.post("/api/v1/setup", json=form("")))
        answers.append(client.post("/api/v1/setup", json=form("not-the-token")))
        answers.append(client.post("/api/v1/setup", json=form(token[:-1])))
        # Used: a token issued and then spent on another administrator (by the
        # wizard or create-admin) is no longer the token, even before the gate
        # learns setup is closed.
        app.state.setup.issue_token()
        answers.append(client.post("/api/v1/setup", json=form(token)))
    first = answers[0].json()
    assert answers[0].status_code == 403
    assert first["code"] == "setup.token_refused"
    assert first["message"] == "The setup token is not valid."
    for r in answers:
        assert (r.status_code, r.json()) == (403, first)
    assert users(app) == []


def test_a_token_with_a_character_outside_ascii_gets_the_same_answer(app: FastAPI):
    issue(app)
    with local(app) as client:
        wrong = client.post("/api/v1/setup", json=form("not-the-token"))
        accented = client.post("/api/v1/setup", json=form("cl\u00e9"))
    assert (accented.status_code, accented.json()) == (403, wrong.json())
    assert accented.json()["code"] == "setup.token_refused"
    assert users(app) == []


def test_five_wrong_tokens_end_the_token(app: FastAPI, caplog: pytest.LogCaptureFixture):
    token = issue(app)
    with local(app) as client, caplog.at_level(logging.WARNING, logger="boardtape.auth.setup"):
        for n in range(MAX_TOKEN_FAILURES):
            r = client.post("/api/v1/setup", json=form(f"wrong-{n}"))
            assert r.status_code == 403
        late = client.post("/api/v1/setup", json=form(token))
    assert (late.status_code, late.json()["code"]) == (403, "setup.token_refused")
    assert users(app) == []
    assert any("no longer works" in record.getMessage() for record in caplog.records)
    assert all(token not in record.getMessage() for record in caplog.records)


def test_a_rejected_password_keeps_the_token(app: FastAPI):
    token = issue(app)
    with local(app) as client:
        short = client.post("/api/v1/setup", json=form(token, password="too-short"))
        assert short.status_code == 422
        error = short.json()
        assert error["code"] == "auth.password_too_short"
        assert error["hint"] == PASSWORD_RULE
        assert [(f["location"], f["field"], f["code"]) for f in error["fields"]] == [
            ("body", "password", "auth.password_too_short")
        ]
        long = client.post("/api/v1/setup", json=form(token, password="x" * 1025))
        assert (long.status_code, long.json()["code"]) == (422, "auth.password_too_long")
        blank = client.post("/api/v1/setup", json=form(token, username="   "))
        assert (blank.status_code, blank.json()["code"]) == (422, "request.invalid")
        assert [f["field"] for f in blank.json()["fields"]] == ["username"]
        assert client.post("/api/v1/setup", json=form(token)).status_code == 201


def test_a_wrong_token_is_refused_before_the_password_is_checked(app: FastAPI):
    issue(app)
    with local(app) as client:
        r = client.post("/api/v1/setup", json=form("wrong", password="short"))
    assert (r.status_code, r.json()["code"]) == (403, "setup.token_refused")


@pytest.mark.parametrize("host", ["192.0.2.10:8000", "[2001:db8::1]"])
def test_a_non_loopback_host_gets_the_two_ways_forward(app: FastAPI, host: str):
    token = issue(app)
    client = TestClient(app, base_url=f"http://{host}", follow_redirects=False)
    with client:
        status = client.get("/api/v1/setup")
        create = client.post("/api/v1/setup", json=form(token))
        page = client.get("/archive")
    for r in (status, create):
        assert r.status_code == 403
        error = r.json()
        assert error["code"] == "setup.host_not_allowed"
        assert "server.base_url" in error["hint"] and "boardtape create-admin" in error["hint"]
    assert (page.status_code, page.headers["location"]) == (307, "/setup")  # the UI explains
    assert users(app) == []
    with local(app) as client:  # the refusal there did not count against the token
        assert client.post("/api/v1/setup", json=form(token)).status_code == 201


def test_the_base_url_host_may_set_up(tmp_path: Path):
    app = migrated_app(tmp_path, server=ServerSettings(base_url="https://boardtape.example"))
    token = issue(app)
    with TestClient(app, base_url="https://boardtape.example") as client:
        assert client.get("/api/v1/setup").status_code == 200
        r = client.post("/api/v1/setup", json=form(token))
    assert r.status_code == 201, r.text
    assert "Secure" in r.headers["set-cookie"]


def test_an_administrator_made_elsewhere_closes_setup(app: FastAPI):
    token = issue(app)
    with local(app) as client:
        assert client.get("/api/v1/setup").status_code == 200
        add_admin_elsewhere(app)
        assert client.get("/api/v1/setup").status_code == 404
        assert client.post("/api/v1/setup", json=form(token)).status_code == 404
        assert client.get("/").status_code == 200
    assert [u.username for u in users(app)] == ["synthetic-cli-admin"]


def test_setup_is_closed_from_the_start_when_an_administrator_exists(app: FastAPI):
    add_admin_elsewhere(app)
    with local(app) as client:
        assert client.get("/api/v1/setup").status_code == 404
        assert client.get("/").status_code == 200


# ---- app mode (HA-8, ADR-0023 decision 17) ---------------------------------------


def test_in_app_mode_there_is_no_setup(tmp_path: Path):
    app = migrated_app(tmp_path, home_assistant=HomeAssistantSettings(enabled=True))
    token = issue(app)  # even with a token, which serve never makes in app mode
    with local(app) as client:
        status = client.get("/api/v1/setup")
        create = client.post("/api/v1/setup", json=form(token))
        other = client.get("/api/v1/libraries")
        page = client.get("/")
    assert (status.status_code, status.json()["code"]) == (404, "http.not_found")
    assert (create.status_code, create.json()["code"]) == (404, "http.not_found")
    # No 503: nothing waits for setup. The route asks for a sign-in, as any would.
    assert (other.status_code, other.json()["code"]) == (401, "auth.unauthenticated")
    assert page.status_code == 200
    assert users(app) == []


# ---- serve prints the token (SETUP-2) --------------------------------------------


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[FastAPI, dict]]:
    """What serve would start uvicorn with (it never starts), on a database in ``tmp_path``."""
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    calls: list[tuple[FastAPI, dict]] = []
    monkeypatch.setattr(cli, "run_server", lambda app, options: calls.append((app, options)))
    return calls


def serve(*args: str):
    return CliRunner().invoke(cli.app, ["serve", *args])


def says_nothing_about_setup(output: str) -> bool:
    return TOKEN_LINE_PREFIX.strip() not in output and "administrator" not in output


def test_serve_prints_a_token_that_sets_up(served: list[tuple[FastAPI, dict]]):
    result = serve()
    assert result.exit_code == 0, result.output
    [match] = TOKEN_LINE.finditer(result.output)
    lines = result.output.splitlines()
    after = lines[lines.index(match[0]) + 1]
    assert after == (
        "No administrator yet: open http://localhost:8000/setup on the computer Boardtape "
        "runs on and enter the setup token above. It works once, until Boardtape stops."
    )
    [(app, _options)] = served
    with local(app) as client:
        assert client.post("/api/v1/setup", json=form(match["token"])).status_code == 201

    again = serve()  # set up now: no token, nothing about setup
    assert again.exit_code == 0, again.output
    assert says_nothing_about_setup(again.output)
    assert served[-1][0].state.setup.token_issued is False


def test_serve_makes_a_new_token_each_start(served: list[tuple[FastAPI, dict]]):
    first = TOKEN_LINE.search(serve().output)
    second = TOKEN_LINE.search(serve().output)
    assert first and second and first["token"] != second["token"]
    old_app, new_app = served[0][0], served[1][0]
    assert not new_app.state.setup.check_token(first["token"])
    assert old_app.state.setup.check_token(first["token"])


@pytest.mark.parametrize(
    ("args", "env", "address"),
    [
        ((), {"BOARDTAPE__SERVER__BASE_URL": "https://boardtape.example"},
         "https://boardtape.example/setup"),
        (("--port", "9100"), {}, "http://localhost:9100/setup"),
        (("--port", "0"), {}, "http://localhost:<port>/setup (the port uvicorn reports below)"),
    ],
)  # fmt: skip
def test_serve_names_the_wizard_address(
    served: list[tuple[FastAPI, dict]],
    monkeypatch: pytest.MonkeyPatch,
    args: tuple[str, ...],
    env: dict[str, str],
    address: str,
):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    result = serve(*args)
    assert result.exit_code == 0, result.output
    assert f"No administrator yet: open {address} on the computer" in result.output


def test_serve_prints_no_token_in_app_mode(
    served: list[tuple[FastAPI, dict]], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("BOARDTAPE__HOME_ASSISTANT__ENABLED", "true")
    result = serve()
    assert result.exit_code == 0, result.output
    assert says_nothing_about_setup(result.output)
    [(app, _options)] = served
    assert not app.state.setup.token_issued
