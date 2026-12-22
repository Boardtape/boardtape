# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Home Assistant's sign-in on Ingress requests (ADR-0023 decisions 13 to 18).

HA-8, HA-9, PD-11, PD-12 and SEC-1: requests from the Supervisor's address
and from elsewhere, with and without the identity headers; administrators
only; one Boardtape user per Home Assistant user; no session or setup inside
Home Assistant; and the host check for Ingress requests. Every token, id and
name below is synthetic.

The DNS-rebinding check of decision 18 (a page on a name that resolves to
Home Assistant gets no answer through it) needs a real Supervisor and is run
by hand on the development VM (#63); here only Boardtape's side is tested.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from starlette.types import Message, Scope

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.deps import actor_sources, require, resolve_actor
from boardtape.api.errors import HomeAssistantAdminRequired
from boardtape.api.ingress import SCOPE_KEY, SUPERVISOR_ADDRESS, Ingress
from boardtape.auth import audit, home_assistant
from boardtape.auth.authorize import Action, Actor, Instance, Via
from boardtape.auth.home_assistant import (
    DISPLAY_NAME_LENGTH,
    HomeAssistantIdentity,
    clean_display_name,
    find_or_create_user,
    groups_of,
    home_assistant_actor,
    identity_of,
)
from boardtape.auth.keys import api_key_actor, create_key
from boardtape.auth.sessions import SESSION_COOKIE, create_session, session_actor
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import AuditEntry, Role, Session, User
from boardtape.plugins.defaults import CREATE_DEFAULT

TOKEN = "Synthetic_Token-0123456789"
PREFIX = f"/api/hassio_ingress/{TOKEN}"
USER_ID = "0123456789abcdef0123456789abcdef"
OTHER_USER_ID = "fedcba9876543210fedcba9876543210"
ELSEWHERE = "192.0.2.10"

#: What the Supervisor sends with every Ingress request (the spike's list).
INGRESS_HEADERS = {
    "X-Ingress-Path": PREFIX,
    "X-Remote-User-Id": USER_ID,
    "X-Remote-User-Name": "synthetic-admin",
    "X-Remote-User-Display-Name": "Synthetic Admin",
    "X-Remote-User-Groups": "system-admin",
    "X-Hass-Source": "core.ingress",
    "X-Forwarded-Prefix": PREFIX,
}

WHOAMI = Action("test.whoami", Instance)


def headers(**changes: str | None) -> dict[str, str]:
    """``INGRESS_HEADERS`` with some changed (``None`` removes one); ``_`` is ``-``."""
    result = dict(INGRESS_HEADERS)
    for name, value in changes.items():
        name = name.replace("_", "-")
        if value is None:
            result.pop(name)
        else:
            result[name] = value
    return result


NON_ADMIN = headers(X_Remote_User_Groups="system-users")


# ---- The application ---------------------------------------------------------------


def make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, enabled: bool = True) -> FastAPI:
    """The application on a database that migration 0001 made, with two test routes."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    url = f"sqlite+aiosqlite:///{data / 'boardtape.db'}"
    asyncio.run(migrate.upgrade_async(url))
    app = create_app(
        Settings(
            data_dir=data,
            database=DatabaseSettings(url=url),
            home_assistant=HomeAssistantSettings(enabled=enabled),
        )
    )
    app.state.test_url = url

    @app.get("/api/v1/test-whoami")
    async def whoami(actor: Annotated[Actor, require(WHOAMI)]) -> dict[str, Any]:
        return {
            "user_id": actor.user_id,
            "role": actor.role,
            "via": actor.via,
            "credential_id": actor.credential_id,
        }

    @app.get("/api/v1/test-open")
    async def open_route() -> dict[str, str]:
        return {}

    return app


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    return make_app(tmp_path, monkeypatch)


def client(app: FastAPI, peer: str = SUPERVISOR_ADDRESS, host: str = "localhost") -> TestClient:
    return TestClient(
        app, base_url=f"http://{host}", client=(peer, 50000), raise_server_exceptions=False
    )


def in_db(app: FastAPI, work):
    """Run ``work(db)`` on the app's database, outside any request, and commit."""

    async def run():
        engine = create_engine(app.state.test_url)
        try:
            async with engine.connect() as conn:
                await immediate(conn)  # SQLite: read, then write, beside the app's writers
                async with AsyncSession(bind=conn, expire_on_commit=False) as db:
                    result = await work(db)
                    await db.commit()
                    return result
        finally:
            await engine.dispose()

    return asyncio.run(run())


def users(app: FastAPI) -> list[User]:
    async def work(db: AsyncSession) -> list[User]:
        return list((await db.scalars(select(User).order_by(User.id))).all())

    return in_db(app, work)


def password_user_with_session(app: FastAPI) -> tuple[str, int]:
    """A Boardtape user with a password and a live session: the token and the user id."""

    async def work(db: AsyncSession) -> tuple[str, int]:
        user = User(username="admin-one", password_hash="$argon2id$synthetic")
        db.add(user)
        await db.flush()
        token, _ = await create_session(db, user.id)
        return token, user.id

    return in_db(app, work)


def assert_error(r, status: int, code: str) -> None:
    assert r.status_code == status, r.text
    assert r.json()["code"] == code


# ---- Where the source sits -------------------------------------------------------


def test_app_mode_puts_home_assistant_first(tmp_path: Path):
    on = Settings(data_dir=tmp_path, home_assistant=HomeAssistantSettings(enabled=True))
    assert actor_sources(on) == (home_assistant_actor, session_actor, api_key_actor)


def test_a_standalone_install_has_no_home_assistant_source(tmp_path: Path):
    off = Settings(data_dir=tmp_path, home_assistant=HomeAssistantSettings(enabled=False))
    assert home_assistant_actor not in actor_sources(off)


# ---- From the Supervisor's address, with the identity headers (HA-8, PD-11) --------


def test_a_first_visit_creates_the_boardtape_user(app: FastAPI):
    with client(app) as c:
        r = c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS)
    assert r.status_code == 200, r.text
    [user] = users(app)
    assert r.json() == {
        "user_id": user.id,
        "role": Role.ADMIN,
        "via": Via.HOME_ASSISTANT,
        "credential_id": None,
    }
    assert user.home_assistant_user_id == USER_ID
    assert user.display_name == "Synthetic Admin"
    assert user.role == Role.ADMIN
    assert user.username is None and user.password_hash is None


def audit_entries(app: FastAPI) -> list[AuditEntry]:
    """The app's audit entries, oldest first, but the default source instance's (SRC-9)."""

    async def work(db: AsyncSession) -> list[AuditEntry]:
        statement = select(AuditEntry).where(AuditEntry.action != CREATE_DEFAULT)
        return list((await db.scalars(statement.order_by(AuditEntry.id))).all())

    return in_db(app, work)


def test_creating_the_user_is_audited_once(app: FastAPI):
    """Decision 15, AUTH-8: one entry, with the new user as the actor; later visits add none."""
    with client(app) as c:
        c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS)
        c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS)
        c.get("/api/v1/test-whoami", headers=headers(X_Remote_User_Display_Name="Renamed Admin"))
    [user] = users(app)
    [entry] = audit_entries(app)
    assert (entry.actor_kind, entry.actor_user_id, entry.actor_api_key_id) == (
        "user",
        user.id,
        None,
    )
    assert entry.action == audit.ADMIN_CREATE
    assert (entry.target_type, entry.target_id) == ("user", str(user.id))
    assert entry.details == {"via": "home_assistant"}


def test_a_refused_visit_is_not_audited_as_a_creation(app: FastAPI):
    with client(app) as c:
        c.get("/api/v1/test-whoami", headers=NON_ADMIN)
    assert [e.action for e in audit_entries(app)] == []


def test_a_later_visit_finds_the_same_user(app: FastAPI):
    with client(app) as c:
        first = c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS).json()
        later = c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS).json()
    assert first["user_id"] == later["user_id"]
    assert len(users(app)) == 1


def test_the_display_name_follows_home_assistant(app: FastAPI):
    with client(app) as c:
        c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS)
        c.get("/api/v1/test-whoami", headers=headers(X_Remote_User_Display_Name="Renamed Admin"))
        [user] = users(app)
        assert user.display_name == "Renamed Admin"
        # A request without the header keeps the name it has.
        c.get("/api/v1/test-whoami", headers=headers(X_Remote_User_Display_Name=None))
    [user] = users(app)
    assert user.display_name == "Renamed Admin"


def test_each_home_assistant_user_is_its_own_boardtape_user(app: FastAPI):
    with client(app) as c:
        one = c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS).json()
        two = c.get("/api/v1/test-whoami", headers=headers(X_Remote_User_Id=OTHER_USER_ID)).json()
    assert one["user_id"] != two["user_id"]
    assert {u.home_assistant_user_id for u in users(app)} == {USER_ID, OTHER_USER_ID}


def test_a_first_visit_without_a_display_name(app: FastAPI):
    with client(app) as c:
        r = c.get("/api/v1/test-whoami", headers=headers(X_Remote_User_Display_Name=None))
    assert r.status_code == 200, r.text
    [user] = users(app)
    assert user.display_name is None and user.home_assistant_user_id == USER_ID


def test_two_first_visits_at_once_make_one_user(app: FastAPI):
    """The UI loads several things at once; the loser of the insert finds the winner's row."""

    async def visit() -> Actor | None:
        engine = create_engine(app.state.test_url)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as db:
                return await home_assistant_actor(ingress_request(app), db)
        finally:
            await engine.dispose()

    async def both() -> list[Actor | None]:
        return list(await asyncio.gather(visit(), visit(), visit()))

    actors = asyncio.run(both())
    assert len({a.user_id for a in actors if a is not None}) == 1
    assert len(users(app)) == 1


def test_a_lost_insert_reads_the_winners_row(app: FastAPI, monkeypatch: pytest.MonkeyPatch):
    """The unique column decides a race: the loser's insert fails, and it finds the row."""
    with client(app) as c:
        first = c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS).json()
    real = home_assistant._linked
    misses = [True]

    async def miss_once(db: AsyncSession, home_assistant_user_id: str) -> User | None:
        if misses and misses.pop():
            return None  # as if the other request had not committed yet
        return await real(db, home_assistant_user_id)

    monkeypatch.setattr(home_assistant, "_linked", miss_once)
    with client(app) as c:
        again = c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS)
    assert again.status_code == 200, again.text
    assert again.json()["user_id"] == first["user_id"]
    assert len(users(app)) == 1


# ---- The same, on each database -------------------------------------------------------

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")


@pytest.fixture(params=["sqlite", "postgresql"])
async def engine(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "sqlite":
        url = f"sqlite+aiosqlite:///{tmp_path / 'boardtape.db'}"
    elif PG_URL.startswith("postgresql"):
        url = PG_URL
    else:
        pytest.skip("no Postgres test database")
    engine = create_engine(url)
    ours = User.home_assistant_user_id.in_([USER_ID, OTHER_USER_ID])
    try:
        await migrate.upgrade_async(engine)
        async with engine.begin() as conn:  # PostgreSQL: a shared database
            await conn.execute(delete(User).where(ours))
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.execute(delete(User).where(ours))
        await engine.dispose()


def identity(name: str | None = "Synthetic Admin") -> HomeAssistantIdentity:
    return HomeAssistantIdentity(user_id=USER_ID, display_name=name, is_admin=True)


async def test_find_or_create_on_each_database(engine: AsyncEngine):
    async with AsyncSession(engine, expire_on_commit=False) as db:
        created = await find_or_create_user(db, identity())
        found = await find_or_create_user(db, identity())
        renamed = await find_or_create_user(db, identity("Renamed Admin"))
        kept = await find_or_create_user(db, identity(None))
    assert created.id == found.id == renamed.id == kept.id
    assert (created.role, created.username, created.password_hash) == (Role.ADMIN, None, None)
    assert kept.display_name == "Renamed Admin"


async def test_concurrent_first_visits_on_each_database(engine: AsyncEngine):
    async def visit() -> int:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            return (await find_or_create_user(db, identity())).id

    ids = await asyncio.gather(*(visit() for _ in range(5)))
    assert len(set(ids)) == 1
    async with AsyncSession(engine) as db:
        count = await db.scalar(
            select(func.count()).select_from(User).where(User.home_assistant_user_id == USER_ID)
        )
    assert count == 1
    async with AsyncSession(engine) as db:
        entries = await db.scalar(
            select(func.count())
            .select_from(AuditEntry)
            .where(AuditEntry.action == audit.ADMIN_CREATE, AuditEntry.target_id == str(ids[0]))
        )
    assert entries == 1, "only the request that won the insert writes the entry"


# ---- Administrators only (decision 14, PD-12) ----------------------------------------


@pytest.mark.parametrize(
    "groups",
    [
        "system-users",
        "system-read-only",
        "",
        "system-admins",
        "not-system-admin",
        "SYSTEM-ADMIN",
        None,
    ],
)
def test_a_non_administrator_is_refused_by_the_api(app: FastAPI, groups: str | None):
    with client(app) as c:
        r = c.get("/api/v1/test-whoami", headers=headers(X_Remote_User_Groups=groups))
        # Refused before any route, so even one with no check of its own.
        assert_error(
            c.get("/api/v1/test-open", headers=headers(X_Remote_User_Groups=groups)),
            403,
            "auth.home_assistant_admin_required",
        )
    assert_error(r, 403, "auth.home_assistant_admin_required")
    assert "administrators" in r.json()["message"]
    assert users(app) == [], "no Boardtape user for a refused Home Assistant user"


def test_a_non_administrator_gets_a_page(app: FastAPI):
    with client(app) as c:
        r = c.get("/", headers=NON_ADMIN)
    assert r.status_code == 403
    assert r.headers["content-type"].startswith("text/html")
    assert "Only Home Assistant administrators can open Boardtape." in r.text
    assert r.headers["cache-control"] == "no-store"
    assert "<script" not in r.text and "style" not in r.text  # the CSP allows neither inline
    assert "synthetic" not in r.text.lower(), "the page echoes nothing from the request"


@pytest.mark.parametrize(
    "groups", ["system-admin", "system-users,system-admin", " system-users , system-admin "]
)
def test_the_groups_are_a_comma_separated_list(app: FastAPI, groups: str):
    with client(app) as c:
        r = c.get("/api/v1/test-whoami", headers=headers(X_Remote_User_Groups=groups))
    assert r.status_code == 200, r.text


def test_a_repeated_groups_header_is_refused(app: FastAPI):
    pairs = [*NON_ADMIN.items(), ("X-Remote-User-Groups", "system-admin")]
    with client(app) as c:
        r = c.get("/api/v1/test-whoami", headers=pairs)
    assert_error(r, 403, "auth.home_assistant_admin_required")


def test_the_source_refuses_a_non_administrator_too(app: FastAPI):
    """The second line, for a request that reaches it without the guard (resolve_actor)."""

    async def run() -> None:
        engine = create_engine(app.state.test_url)
        try:
            async with AsyncSession(engine) as db:
                await home_assistant_actor(ingress_request(app, NON_ADMIN), db)
        finally:
            await engine.dispose()

    with pytest.raises(HomeAssistantAdminRequired):
        asyncio.run(run())


# ---- From elsewhere, or without the identity headers (HA-9) --------------------------


def test_identity_headers_from_another_peer_sign_no_one_in(app: FastAPI):
    with client(app, peer=ELSEWHERE) as c:
        assert_error(
            c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS), 401, "auth.unauthenticated"
        )
        # Nor is a non-administrator refused: the headers are simply not there.
        assert c.get("/api/v1/test-open", headers=NON_ADMIN).status_code == 200
    assert users(app) == []


def test_the_supervisors_address_without_the_headers_signs_no_one_in(app: FastAPI):
    with client(app) as c:
        r = c.get("/api/v1/test-whoami")
    assert_error(r, 401, "auth.unauthenticated")
    assert users(app) == []


@pytest.mark.parametrize(
    "prefix_headers",
    [
        pytest.param({"X-Ingress-Path": None}, id="x-forwarded-prefix alone (2027.12)"),
        pytest.param({}, id="both prefix headers (2026.12)"),
    ],
)
def test_the_prefix_from_x_forwarded_prefix_signs_in(app: FastAPI, prefix_headers: dict):
    """ADR-0029: the prefix is ``X-Forwarded-Prefix``; ``X-Ingress-Path`` is optional."""
    with client(app) as c:
        r = c.get("/api/v1/test-whoami", headers=headers(**prefix_headers))
    assert r.status_code == 200, r.text
    assert r.json()["via"] == Via.HOME_ASSISTANT


@pytest.mark.parametrize(
    "prefix_headers",
    [
        pytest.param({"X-Forwarded-Prefix": None}, id="x-ingress-path alone (before 2026.12)"),
        pytest.param(
            {"X-Ingress-Path": "/api/hassio_ingress/Other_Token-0123456789"},
            id="two different prefixes",
        ),
    ],
)
def test_a_prefix_home_assistant_would_not_send_signs_no_one_in(app: FastAPI, prefix_headers: dict):
    with client(app) as c:
        r = c.get("/api/v1/test-whoami", headers=headers(**prefix_headers))
    assert_error(r, 401, "auth.unauthenticated")
    assert users(app) == []


@pytest.mark.parametrize("missing", ["X-Forwarded-Prefix", "X-Remote-User-Id"])
def test_half_the_headers_from_the_supervisor_sign_no_one_in(app: FastAPI, missing: str):
    with client(app) as c:
        r = c.get("/api/v1/test-whoami", headers=headers(**{missing: None}))
    assert_error(r, 401, "auth.unauthenticated")
    assert users(app) == []


def test_outside_app_mode_the_headers_sign_no_one_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = make_app(tmp_path, monkeypatch, enabled=False)
    with client(app) as c:
        assert_error(
            c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS), 401, "auth.unauthenticated"
        )
        assert c.get("/api/v1/test-open", headers=NON_ADMIN).status_code == 200
    assert users(app) == []


def test_outside_home_assistant_a_session_still_signs_in(app: FastAPI):
    """App mode changes nothing for a request that is not an Ingress request (PD-11)."""
    token, user_id = password_user_with_session(app)
    with client(app, peer=ELSEWHERE) as c:
        c.cookies.set(SESSION_COOKIE, token)
        r = c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS)
    assert r.status_code == 200, r.text
    assert (r.json()["user_id"], r.json()["via"]) == (user_id, Via.SESSION)


# ---- No Boardtape session or setup inside Home Assistant (decisions 13, 16, 17) ------


def test_the_session_route_answers_through_home_assistant(app: FastAPI):
    """What the UI reads inside Home Assistant (work package 2.4's route): via home_assistant."""
    with client(app) as c:
        r = c.get("/api/v1/auth/session", headers=INGRESS_HEADERS)
        signed_out = c.post("/api/v1/auth/sign-out", headers=INGRESS_HEADERS)
    assert r.status_code == 200, r.text
    [user] = users(app)
    assert r.json() == {
        "user_id": user.id,
        "username": None,
        "display_name": "Synthetic Admin",
        "via": "home_assistant",
        "has_password": False,
    }
    assert_error(signed_out, 409, "auth.through_home_assistant")


def test_an_ingress_request_ignores_a_session_cookie(app: FastAPI):
    token, password_user = password_user_with_session(app)
    with client(app) as c:
        c.cookies.set(SESSION_COOKIE, token)
        r = c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS)
        refused = c.get("/api/v1/test-whoami", headers=NON_ADMIN)
    assert r.status_code == 200, r.text
    assert r.json()["via"] == Via.HOME_ASSISTANT
    assert r.json()["user_id"] != password_user
    # A refused Home Assistant user is not let in by the cookie either.
    assert_error(refused, 403, "auth.home_assistant_admin_required")


def test_an_ingress_request_ignores_an_api_key(app: FastAPI):
    """Decision 13: a live key, or one that is not, changes nothing through Ingress."""

    async def work(db: AsyncSession) -> tuple[str, int]:
        user = User(username="admin-one", password_hash="$argon2id$synthetic")
        db.add(user)
        await db.flush()
        key, _ = await create_key(db, user.id, "synthetic key")
        return key, user.id

    key, key_user = in_db(app, work)
    with client(app) as c:
        live = c.get(
            "/api/v1/test-whoami", headers={**INGRESS_HEADERS, "Authorization": f"Bearer {key}"}
        )
        bogus = c.get(
            "/api/v1/test-whoami", headers={**INGRESS_HEADERS, "Authorization": "Bearer bt_nope"}
        )
    for r in (live, bogus):
        assert r.status_code == 200, r.text
        assert r.json()["via"] == Via.HOME_ASSISTANT
        assert r.json()["user_id"] != key_user


def test_an_ingress_response_sets_no_cookie(app: FastAPI):
    with client(app) as c:
        r = c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS)
    assert r.status_code == 200
    assert "set-cookie" not in r.headers

    async def no_sessions(db: AsyncSession) -> int:
        return (await db.execute(select(func.count()).select_from(Session))).scalar_one()

    assert in_db(app, no_sessions) == 0


@pytest.mark.usefixtures("not_set_up")
def test_no_setup_inside_home_assistant(app: FastAPI):
    """A fresh install: the first administrator signs in through Home Assistant (HA-8)."""
    with client(app) as c:
        assert_error(c.get("/api/v1/setup", headers=INGRESS_HEADERS), 404, "http.not_found")
        r = c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS)
    assert r.status_code == 200, r.text


def test_resolve_actor_rechecks_through_home_assistant(app: FastAPI):
    """The event stream re-checks its actor with resolve_actor (HA-8); it must find this one."""

    async def run(request_headers: dict[str, str]) -> Actor | None:
        engine = create_engine(app.state.test_url)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as db:
                return await resolve_actor(ingress_request(app, request_headers), db)
        finally:
            await engine.dispose()

    with client(app):  # sets app.state up as serving does
        actor = asyncio.run(run(INGRESS_HEADERS))
        assert actor is not None and actor.via == Via.HOME_ASSISTANT
        assert asyncio.run(run(INGRESS_HEADERS)) == actor


# ---- The host check for Ingress requests (decision 18, SEC-1) ------------------------


@pytest.mark.parametrize(
    "host",
    [
        "homeassistant.local:8123",
        "ha.example.org",
        "synthetic-home.example.net:443",
        "192.0.2.20:8123",
        "[2001:db8::20]:8123",
    ],
)
def test_an_ingress_request_is_answered_under_any_well_formed_name(app: FastAPI, host: str):
    with client(app, host=host) as c:
        assert c.get("/api/v1/test-whoami", headers=INGRESS_HEADERS).status_code == 200
        assert c.get("/api/v1/test-open", headers=INGRESS_HEADERS).status_code == 200


@pytest.mark.parametrize("peer", [ELSEWHERE, SUPERVISOR_ADDRESS])
def test_every_other_request_keeps_the_full_host_check(app: FastAPI, peer: str):
    """Not an Ingress request (another peer, or the Supervisor's without the headers)."""
    with client(app, peer=peer, host="homeassistant.local:8123") as c:
        assert_error(c.get("/api/v1/test-open"), 400, "request.host_not_allowed")
        assert_error(
            c.get("/api/v1/test-open", headers=headers(X_Forwarded_Prefix=None)),
            400,
            "request.host_not_allowed",
        )
        if peer != SUPERVISOR_ADDRESS:
            assert_error(
                c.get("/api/v1/test-open", headers=INGRESS_HEADERS),
                400,
                "request.host_not_allowed",
            )


def test_outside_app_mode_the_full_host_check_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = make_app(tmp_path, monkeypatch, enabled=False)
    with client(app, host="homeassistant.local:8123") as c:
        r = c.get("/api/v1/test-open", headers=INGRESS_HEADERS)
    assert_error(r, 400, "request.host_not_allowed")


MALFORMED_HOSTS: list[list[bytes]] = [
    [],
    [b"ha.example.org", b"ha.example.org"],
    [b"ha.example.org", b"other.example.org"],
    [b"[2001:db8::20"],
    [b"[not-an-address]"],
    [b"ha.example.org:port"],
    [b"ha.example.org:99999"],
    [b"ha.example.org:8123:1"],
    [b":8123"],
    [b""],
]


@pytest.mark.parametrize("hosts", MALFORMED_HOSTS, ids=repr)
def test_an_ingress_request_with_a_malformed_host_is_refused(app: FastAPI, hosts: list[bytes]):
    status, body = asyncio.run(raw_ingress_get(app, hosts))
    assert status == 400
    assert b'"request.host_malformed"' in body


def test_the_host_check_runs_before_the_administrator_check(app: FastAPI):
    status, body = asyncio.run(raw_ingress_get(app, [b"a:b:c"], NON_ADMIN))
    assert (status, b'"request.host_malformed"' in body) == (400, True)


# ---- The identity headers, parsed -----------------------------------------------------


def test_identity_of_a_request_that_is_not_ingress_is_none():
    scope = {"type": "http", "headers": [(b"x-remote-user-id", USER_ID.encode())]}
    assert identity_of(scope) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        (b"", None),
        (b"   ", None),
        (b"Synthetic Admin", "Synthetic Admin"),
        ("Synth\u00e9tique \u00c5dmin".encode(), "Synth\u00e9tique \u00c5dmin"),
        (b"  Two   spaces\tand a tab  ", "Two spaces and a tab"),
        (b"Bell\x07 and\x1b escape", "Bell and escape"),
        ("Zero\u200bwidth".encode(), "Zerowidth"),
        (b"\xff\xfeNot UTF-8", "\ufffd\ufffdNot UTF-8"),
        (b"<script>alert(1)</script>", "<script>alert(1)</script>"),  # text, escaped on display
    ],
)
def test_the_display_name_is_cleaned(raw: bytes | None, expected: str | None):
    assert clean_display_name(raw) == expected


def test_the_display_name_is_cut_to_255_characters():
    name = clean_display_name(("\u00e9" * 300).encode())
    assert name == "\u00e9" * DISPLAY_NAME_LENGTH
    assert len(clean_display_name(b"a" * 254 + b" b" * 10) or "") <= DISPLAY_NAME_LENGTH


def test_the_groups_header_parses():
    assert groups_of(None) == frozenset()
    assert groups_of(b"system-admin") == {"system-admin"}
    assert groups_of(b" a , ,b,") == {"a", "b"}


def test_a_non_ascii_display_name_is_stored(app: FastAPI):
    name = "Synth\u00e9tique \u00c5dmin"
    pairs = [(k, v) for k, v in INGRESS_HEADERS.items() if k != "X-Remote-User-Display-Name"] + [
        ("X-Remote-User-Display-Name", name.encode())
    ]
    with client(app) as c:
        assert c.get("/api/v1/test-whoami", headers=pairs).status_code == 200
    [user] = users(app)
    assert user.display_name == name


# ---- Helpers ----------------------------------------------------------------------------


def ingress_request(app: FastAPI, request_headers: dict[str, str] = INGRESS_HEADERS) -> Request:
    """A request as ``IngressGate`` leaves an Ingress request, for calling a source directly."""
    scope: Scope = {
        "type": "http",
        "method": "GET",
        "path": f"{PREFIX}/api/v1/events",
        "root_path": PREFIX,
        "headers": [(k.lower().encode(), v.encode()) for k, v in request_headers.items()],
        "client": (SUPERVISOR_ADDRESS, 50000),
        "app": app,
        SCOPE_KEY: Ingress(prefix=PREFIX),
    }
    return Request(scope)


async def raw_ingress_get(
    app: FastAPI, hosts: list[bytes], request_headers: dict[str, str] = INGRESS_HEADERS
) -> tuple[int, bytes]:
    """A GET through the whole stack with exactly the ``Host`` headers given."""
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/v1/test-open",
        "raw_path": b"/api/v1/test-open",
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", h) for h in hosts]
        + [(k.lower().encode(), v.encode()) for k, v in request_headers.items()],
        "client": (SUPERVISOR_ADDRESS, 50000),
        "server": ("testserver", 80),
    }
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], body
