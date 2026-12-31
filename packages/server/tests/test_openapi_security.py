# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The credentials each operation declares are the ones its route takes (AUTH-6, AUTH-7).

``boardtape.api.openapi`` declares them, for the samples and clients made from
the schema; the routes enforce them. Every operation is held to its route's
own guard:

- no ``require()`` check: a public route (``test_authz_coverage`` holds those
  to AUTH-6's list), which declares that it needs nothing;
- a ``require()`` check: an API key or a session, unless the action it checks
  is in ``RESTRICTED``, the actions of the routes that refuse a credential.

``RESTRICTED`` is itself held to the code. Each of its routes is sent a real
key and a real session, which it must refuse or take as declared. And a route
that declares an API key may not live in a module that can refuse one: the two
errors that do so are looked for in the module's names. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from at_head import at_head
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession
from test_authz_coverage import Found, concrete, endpoints, routes

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.deps import checks_of
from boardtape.api.errors import HomeAssistantRequired, SessionRequired
from boardtape.api.v1.events import StreamPolicy
from boardtape.auth.authorize import (
    ACCOUNT_CHANGE_PASSWORD,
    ACCOUNT_END_OTHER_SESSIONS,
    ACCOUNT_FIRST_PASSWORD,
    ACCOUNT_READ,
    ACCOUNT_RESET_PASSWORD,
    ACCOUNT_SIGN_OUT,
    API_KEYS_CREATE,
    API_KEYS_READ,
    API_KEYS_REVOKE,
    Action,
)
from boardtape.auth.sessions import SESSION_COOKIE
from boardtape.auth.setup import create_administrator
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings
from boardtape.db.engine import create_engine

USERNAME = "synthetic-admin"
PASSWORD = "synthetic-password-0123"
NEW_PASSWORD = "synthetic-password-4567"

KEY_OR_SESSION = [{"apiKey": []}, {"session": []}]
SESSION = [{"session": []}]
HOME_ASSISTANT = [{"homeAssistant": []}]

#: The actions whose routes refuse a credential that ``require()`` lets in, and
#: what each takes instead. Reading ``api.v1.auth`` gives this list.
RESTRICTED: dict[Action, list[dict[str, list[str]]]] = {
    ACCOUNT_READ: SESSION,
    ACCOUNT_SIGN_OUT: SESSION,
    ACCOUNT_CHANGE_PASSWORD: SESSION,
    ACCOUNT_END_OTHER_SESSIONS: SESSION,
    API_KEYS_READ: SESSION,
    API_KEYS_CREATE: SESSION,
    API_KEYS_REVOKE: SESSION,
    # A session is only ever someone's who has a password, so it cannot set a first one.
    ACCOUNT_FIRST_PASSWORD: HOME_ASSISTANT,
    ACCOUNT_RESET_PASSWORD: HOME_ASSISTANT,
}

#: A body each restricted route accepts, so that its answer is about the credential.
BODIES: dict[Action, dict[str, str]] = {
    ACCOUNT_CHANGE_PASSWORD: {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    ACCOUNT_FIRST_PASSWORD: {"username": USERNAME, "new_password": NEW_PASSWORD},
    ACCOUNT_RESET_PASSWORD: {"new_password": NEW_PASSWORD},
    API_KEYS_CREATE: {"name": "synthetic other"},
}


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """An instance with one administrator."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    db = tmp_path / "data" / "boardtape.db"
    settings = Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}")
    )
    at_head(settings)

    async def add_administrator() -> None:
        engine = create_engine(settings.database_url)
        async with AsyncSession(engine) as session:
            await create_administrator(session, USERNAME, PASSWORD)
            await session.commit()
        await engine.dispose()

    asyncio.run(add_administrator())
    return create_app(settings)


@pytest.fixture
def browser(app: FastAPI) -> Iterator[TestClient]:
    """A client signed in with a session."""
    with TestClient(app, base_url="http://localhost") as client:
        form = {"username": USERNAME, "password": PASSWORD}
        assert client.post("/api/v1/auth/sign-in", json=form).status_code == 204
        yield client


@pytest.fixture
def script(app: FastAPI, browser: TestClient) -> TestClient:
    """A client with an API key and no session."""
    created = browser.post("/api/v1/auth/keys", json={"name": "synthetic script"})
    assert created.status_code == 201, created.text
    headers = {"Authorization": f"Bearer {created.json()['key']}"}
    return TestClient(app, base_url="http://localhost", headers=headers)


def operations(app: FastAPI) -> dict[tuple[str, str], dict[str, Any]]:
    """The schema's operations, by method and path."""
    return {
        (method.upper(), path): operation
        for path, methods in app.openapi()["paths"].items()
        for method, operation in methods.items()
    }


def documented(app: FastAPI) -> dict[tuple[str, str], Found]:
    """The route that serves each of the schema's operations."""
    served = {endpoint: route for route in routes(app) for endpoint in endpoints(route)}
    return {endpoint: served[endpoint] for endpoint in operations(app)}


def expected(route: Found) -> list[dict[str, list[str]]]:
    """What a route's guard says its operation must declare."""
    actions = checks_of(route.dependant)
    if not actions:
        return []
    restricted = [RESTRICTED[action] for action in actions if action in RESTRICTED]
    return restricted[0] if restricted else KEY_OR_SESSION


def mismatches(app: FastAPI) -> dict[tuple[str, str], Any]:
    declared = operations(app)
    return {
        endpoint: declared[endpoint].get("security")
        for endpoint, route in documented(app).items()
        if declared[endpoint].get("security") != expected(route)
    }


def test_every_operation_declares_what_its_guard_takes(app: FastAPI):
    assert mismatches(app) == {}


def test_the_declarations_are_the_same_inside_home_assistant(app: FastAPI, tmp_path: Path):
    settings = Settings(data_dir=tmp_path, home_assistant=HomeAssistantSettings(enabled=True))
    assert create_app(settings).openapi() == app.openapi()


def test_the_schemes_are_the_credentials_boardtape_reads(app: FastAPI):
    schemes = app.openapi()["components"]["securitySchemes"]
    assert (schemes["apiKey"]["type"], schemes["apiKey"]["scheme"]) == ("http", "bearer")
    session = schemes["session"]
    assert (session["type"], session["in"], session["name"]) == ("apiKey", "cookie", SESSION_COOKIE)
    used = {
        name
        for operation in operations(app).values()
        for alternative in operation["security"]
        for name in alternative
    }
    assert used == set(schemes)


def test_a_public_route_that_declares_nothing_is_caught(app: FastAPI):
    @app.get("/api/v1/unchecked")
    async def unchecked() -> None: ...

    assert mismatches(app) == {("GET", "/api/v1/unchecked"): KEY_OR_SESSION}


# ---- RESTRICTED, against the routes themselves ------------------------------------------


def restricted_routes(app: FastAPI) -> list[tuple[Action, str, str]]:
    """The action, method and path of each restricted operation; signing out comes last."""
    found = [
        (action, method, path)
        for (method, path), route in documented(app).items()
        for action in checks_of(route.dependant)
        if action in RESTRICTED
    ]
    assert {action for action, _, _ in found} == set(RESTRICTED)
    return sorted(found, key=lambda entry: entry[0] == ACCOUNT_SIGN_OUT)


def test_the_restricted_routes_refuse_a_key(app: FastAPI, script: TestClient):
    for action, method, path in restricted_routes(app):
        r = script.request(method, concrete(path), json=BODIES.get(action))
        code = (
            "auth.home_assistant_required"
            if action == ACCOUNT_RESET_PASSWORD
            else "auth.session_required"
        )
        assert (r.status_code, r.json()["code"]) == (403, code), path


def test_the_restricted_routes_take_a_session_only_where_they_declare_it(
    app: FastAPI, browser: TestClient, script: TestClient
):
    for action, method, path in restricted_routes(app):  # ``script`` made key 1, to revoke
        r = browser.request(method, concrete(path), json=BODIES.get(action))
        if RESTRICTED[action] == SESSION:
            assert r.is_success, (path, r.text)
        else:
            assert r.status_code in (403, 409), (path, r.text)


def test_no_route_that_declares_a_key_can_refuse_one(app: FastAPI):
    """Only a module that holds one of these errors can refuse a key that ``require()`` let in."""
    refusals = (SessionRequired, HomeAssistantRequired)
    for endpoint, route in documented(app).items():
        if expected(route) == KEY_OR_SESSION:
            assert isinstance(route.route, APIRoute)
            names = vars(sys.modules[route.route.endpoint.__module__]).values()
            assert not any(value in refusals for value in names if isinstance(value, type)), (
                endpoint
            )


def test_a_key_reads_what_declares_one(app: FastAPI, script: TestClient):
    """No ``GET`` that declares a key refuses one, whatever else it says of the synthetic ids."""
    app.state.event_stream_policy = StreamPolicy(max_age=dt.timedelta(milliseconds=50))
    reads = [
        path
        for (method, path), operation in operations(app).items()
        if method == "GET" and operation["security"] == KEY_OR_SESSION
    ]
    assert "/api/v1/events" in reads
    for path in reads:
        r = script.get(concrete(path))
        assert r.status_code not in (401, 403) and r.status_code < 500, (path, r.text)
