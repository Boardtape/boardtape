# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Server-side sessions and the session cookie (AUTH-4, AUTH-5).

The session tests run on a SQLite database that migration 0001 made, so they
use the real ``sessions`` table. Usernames are synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
from collections.abc import AsyncIterator
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Annotated

import pytest
from at_head import at_head
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as StarletteRequest
from starlette.responses import Response as StarletteResponse

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.deps import require
from boardtape.api.ingress import SCOPE_KEY, Ingress
from boardtape.auth.authorize import Action, Actor, Instance, Via
from boardtape.auth.sessions import (
    LAST_USE_RESOLUTION,
    MAX_SESSION_COOKIES,
    SESSION_COOKIE,
    SESSION_IDLE_TIMEOUT,
    SESSION_LIFETIME,
    clear_session_cookie,
    cookie_path,
    create_session,
    end_session,
    end_sessions,
    hash_token,
    purge_ended_sessions,
    resolve_session,
    session_actor,
    session_tokens,
    set_session_cookie,
)
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, ServerSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import Session, User

T0 = dt.datetime(2026, 3, 1, 12, 0, tzinfo=dt.UTC)
DAY = dt.timedelta(days=1)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncSession]:
    url = f"sqlite+aiosqlite:///{tmp_path / 'boardtape.db'}"
    await migrate.upgrade_async(url)
    engine = create_engine(url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            yield session
    finally:
        await engine.dispose()


async def add_user(db: AsyncSession, username: str) -> User:
    user = User(username=username, password_hash="$argon2id$synthetic")
    db.add(user)
    await db.flush()
    return user


@pytest.fixture
async def user(db: AsyncSession) -> User:
    return await add_user(db, "admin-one")


async def count_sessions(db: AsyncSession) -> int:
    return (await db.execute(select(func.count()).select_from(Session))).scalar_one()


# ---- Rows ------------------------------------------------------------------------


async def test_a_session_stores_only_the_tokens_hash(db: AsyncSession, user: User):
    token, session = await create_session(db, user.id, now=T0)
    await db.commit()
    assert len(token) == 43 and token.replace("-", "").replace("_", "").isalnum()
    assert session.id is not None
    assert session.token_hash == hashlib.sha256(token.encode()).hexdigest() == hash_token(token)
    assert token not in session.token_hash
    stored = (await db.execute(select(Session))).scalar_one()
    assert (stored.created_at, stored.last_used_at) == (T0, T0)
    assert stored.expires_at == T0 + SESSION_LIFETIME == T0 + 30 * DAY


async def test_tokens_are_unique(db: AsyncSession, user: User):
    tokens = {(await create_session(db, user.id))[0] for _ in range(20)}
    assert len(tokens) == 20


async def test_a_token_finds_its_session_and_user(db: AsyncSession, user: User):
    token, session = await create_session(db, user.id, now=T0)
    found = await resolve_session(db, token, now=T0 + dt.timedelta(seconds=5))
    assert found is not None
    assert found.session.id == session.id
    assert found.user.id == user.id and found.user.username == "admin-one"


@pytest.mark.parametrize(
    "token", [None, "", "short", "a" * 129, "not a token at all, with spaces!!", "ä" * 43]
)
async def test_a_missing_or_malformed_token_finds_nothing(
    db: AsyncSession, user: User, token: str | None
):
    await create_session(db, user.id, now=T0)
    assert await resolve_session(db, token, now=T0) is None


async def test_an_unknown_token_finds_nothing(db: AsyncSession, user: User):
    token, _ = await create_session(db, user.id, now=T0)
    other = ("A" if token[0] != "A" else "B") + token[1:]
    assert await resolve_session(db, other, now=T0) is None


async def test_naive_times_are_refused(db: AsyncSession, user: User):
    with pytest.raises(ValueError, match="aware"):
        await create_session(db, user.id, now=dt.datetime(2026, 3, 1))


# ---- AUTH-4: 30 days, or 7 days without use --------------------------------------


async def test_a_session_ends_seven_days_after_its_last_use(db: AsyncSession, user: User):
    token, _ = await create_session(db, user.id, now=T0)
    almost = T0 + SESSION_IDLE_TIMEOUT - dt.timedelta(seconds=1)
    assert await resolve_session(db, token, now=almost) is not None

    token, _ = await create_session(db, user.id, now=T0)
    assert await resolve_session(db, token, now=T0 + 7 * DAY) is None
    assert await count_sessions(db) == 1, "the ended session's row is deleted"


async def test_idleness_is_measured_from_the_last_use(db: AsyncSession, user: User):
    token, _ = await create_session(db, user.id, now=T0)
    assert await resolve_session(db, token, now=T0 + 6 * DAY) is not None
    assert await resolve_session(db, token, now=T0 + 12 * DAY) is not None
    assert await resolve_session(db, token, now=T0 + 19 * DAY + dt.timedelta(seconds=1)) is None


async def test_a_session_ends_thirty_days_after_it_began_however_much_it_is_used(
    db: AsyncSession, user: User
):
    token, _ = await create_session(db, user.id, now=T0)
    for day in range(1, 30):
        assert await resolve_session(db, token, now=T0 + day * DAY) is not None, day
    last = T0 + SESSION_LIFETIME - dt.timedelta(seconds=1)
    assert await resolve_session(db, token, now=last) is not None
    assert await resolve_session(db, token, now=T0 + SESSION_LIFETIME) is None
    assert await count_sessions(db) == 0


async def test_the_last_use_is_recorded_at_most_once_a_minute(db: AsyncSession, user: User):
    token, session = await create_session(db, user.id, now=T0)
    soon = T0 + LAST_USE_RESOLUTION
    await resolve_session(db, token, now=soon)
    assert session.last_used_at == T0
    later = T0 + LAST_USE_RESOLUTION + dt.timedelta(seconds=1)
    await resolve_session(db, token, now=later)
    await db.commit()
    stored = (await db.execute(select(Session.last_used_at))).scalar_one()
    assert stored == later
    assert session.expires_at == T0 + SESSION_LIFETIME, "use never extends the absolute end"


async def test_ended_sessions_are_purged(db: AsyncSession, user: User):
    await create_session(db, user.id, now=T0 - 31 * DAY)  # past its absolute end
    idle, _ = await create_session(db, user.id, now=T0 - 8 * DAY)  # idle for 8 days
    live, _ = await create_session(db, user.id, now=T0 - DAY)
    assert await purge_ended_sessions(db, now=T0) == 2
    assert await count_sessions(db) == 1
    assert await resolve_session(db, live, now=T0) is not None
    assert await resolve_session(db, idle, now=T0) is None


# ---- AUTH-5: signing out, and ending the other sessions --------------------------


async def test_signing_out_ends_that_session_only(db: AsyncSession, user: User):
    mine, session = await create_session(db, user.id, now=T0)
    other, _ = await create_session(db, user.id, now=T0)
    assert await end_session(db, session.id)
    assert not await end_session(db, session.id)
    assert await resolve_session(db, mine, now=T0) is None
    assert await resolve_session(db, other, now=T0) is not None


async def test_ending_the_other_sessions_keeps_the_current_one(db: AsyncSession, user: User):
    someone_else = await add_user(db, "admin-two")
    current, session = await create_session(db, user.id, now=T0)
    others = [(await create_session(db, user.id, now=T0))[0] for _ in range(3)]
    theirs, _ = await create_session(db, someone_else.id, now=T0)

    assert await end_sessions(db, user.id, except_id=session.id) == 3
    await db.commit()
    assert await resolve_session(db, current, now=T0) is not None
    for token in others:
        assert await resolve_session(db, token, now=T0) is None
    assert await resolve_session(db, theirs, now=T0) is not None


async def test_a_reset_with_no_current_session_ends_them_all(db: AsyncSession, user: User):
    tokens = [(await create_session(db, user.id, now=T0))[0] for _ in range(2)]
    assert await end_sessions(db, user.id) == 2
    for token in tokens:
        assert await resolve_session(db, token, now=T0) is None


# ---- The cookie ------------------------------------------------------------------

TOKEN = "synthetic-session-token-0123456789abcdefghij"


def request_for(
    scheme: str = "http",
    host: str = "localhost",
    root_path: str = "",
    cookie: str | None = None,
    settings: Settings | None = None,
) -> StarletteRequest:
    """A bare request, without an app unless ``settings`` is given."""
    headers = [(b"host", host.encode())]
    if cookie is not None:
        headers.append((b"cookie", cookie.encode()))
    scope = {
        "type": "http",
        "method": "GET",
        "scheme": scheme,
        "server": (host, 443 if scheme == "https" else 80),
        "path": f"{root_path}/api/v1/auth",
        "root_path": root_path,
        "query_string": b"",
        "headers": headers,
    }
    if settings is not None:
        app = FastAPI()
        app.state.settings = settings
        scope["app"] = app
    return StarletteRequest(scope)


def cookie_of(response: StarletteResponse) -> tuple[str, dict[str, str | bool]]:
    """The one Set-Cookie on ``response``: its value and its attributes, names lower case."""
    headers = response.headers.getlist("set-cookie")
    assert len(headers) == 1, headers
    jar = SimpleCookie()
    jar.load(headers[0])
    morsel = jar[SESSION_COOKIE]
    attributes = {k: v for k, v in morsel.items() if v}
    raw = headers[0].lower()
    attributes["secure"] = "; secure" in raw
    attributes["httponly"] = "; httponly" in raw
    return morsel.value, attributes


def set_on(request: StarletteRequest) -> tuple[str, dict[str, str | bool]]:
    response = StarletteResponse()
    set_session_cookie(response, request, TOKEN, T0 + SESSION_LIFETIME, now=T0)
    return cookie_of(response)


def test_over_http_the_cookie_is_http_only_lax_and_not_secure():
    value, attrs = set_on(request_for("http"))
    assert value == TOKEN
    assert attrs["httponly"] is True
    assert attrs["samesite"] == "lax"
    assert attrs["secure"] is False
    assert attrs["path"] == "/"
    assert attrs["max-age"] == str(30 * 24 * 3600)
    assert "domain" not in attrs


def test_over_https_the_cookie_is_also_secure():
    value, attrs = set_on(request_for("https"))
    assert value == TOKEN
    assert attrs["secure"] is True
    assert attrs["httponly"] is True
    assert attrs["samesite"] == "lax"
    assert attrs["path"] == "/"


def test_an_https_base_url_makes_the_cookie_secure_for_its_host():
    """A TLS proxy whose X-Forwarded-Proto is not trusted still gets a Secure cookie."""
    settings = Settings(server=ServerSettings(base_url="https://boardtape.example"))
    _, attrs = set_on(request_for("http", host="boardtape.example", settings=settings))
    assert attrs["secure"] is True
    _, attrs = set_on(request_for("http", host="BOARDTAPE.example:8443", settings=settings))
    assert attrs["secure"] is True
    # The same instance reached over plain HTTP on another name is not HTTPS.
    _, attrs = set_on(request_for("http", host="localhost", settings=settings))
    assert attrs["secure"] is False


def test_an_http_base_url_does_not_make_the_cookie_secure():
    settings = Settings(server=ServerSettings(base_url="http://boardtape.example"))
    _, attrs = set_on(request_for("http", host="boardtape.example", settings=settings))
    assert attrs["secure"] is False


def test_the_cookie_is_scoped_to_the_path_prefix():
    request = request_for("https", root_path="/boardtape")
    assert cookie_path(request) == "/boardtape/"
    _, attrs = set_on(request)
    assert attrs["path"] == "/boardtape/"


def test_the_cookie_lasts_until_the_session_ends():
    response = StarletteResponse()
    expires = T0 + SESSION_LIFETIME
    set_session_cookie(response, request_for(), TOKEN, expires, now=expires - DAY)
    assert cookie_of(response)[1]["max-age"] == str(24 * 3600)


def test_signing_out_clears_the_cookie_with_the_same_scope():
    response = StarletteResponse()
    clear_session_cookie(response, request_for("https", root_path="/boardtape"))
    value, attrs = cookie_of(response)
    assert value == ""
    assert attrs["max-age"] == "0"
    assert attrs["path"] == "/boardtape/"
    assert attrs["secure"] is True and attrs["httponly"] is True
    assert attrs["samesite"] == "lax"


#: A token of the right shape that no session of this instance has: another
#: Boardtape's, under the same host name (#446).
STRANGER = "synthetic-other-instance-token-0123456789ab"


def test_the_token_is_read_from_the_cookie():
    assert session_tokens(request_for(cookie=f"{SESSION_COOKIE}={TOKEN}; other=1")) == (TOKEN,)
    assert session_tokens(request_for(cookie=f"{SESSION_COOKIE}=")) == ()
    assert session_tokens(request_for(cookie="other=1")) == ()
    assert session_tokens(request_for()) == ()


def test_every_session_cookie_is_read_in_the_order_sent():
    """#446: a browser sends each instance's cookie under one host name; keep them all."""
    cookie = (
        f"{SESSION_COOKIE}={TOKEN}; other=1; {SESSION_COOKIE} = {STRANGER} ;"
        f" {SESSION_COOKIE}={TOKEN}; {SESSION_COOKIE}=not a token; {SESSION_COOKIE}"
    )
    assert session_tokens(request_for(cookie=cookie)) == (TOKEN, STRANGER)
    reversed_cookie = f"{SESSION_COOKIE}={STRANGER}; {SESSION_COOKIE}={TOKEN}"
    assert session_tokens(request_for(cookie=reversed_cookie)) == (STRANGER, TOKEN)


def test_session_cookies_in_two_headers_are_both_read():
    request = request_for(cookie=f"{SESSION_COOKIE}={STRANGER}")
    request.scope["headers"].append((b"cookie", f"{SESSION_COOKIE}={TOKEN}".encode()))
    assert session_tokens(request) == (STRANGER, TOKEN)


def test_at_most_so_many_session_cookies_are_read():
    many = [f"synthetic-session-token-{n:04d}-0123456789abcdefghij" for n in range(20)]
    cookie = "; ".join(f"{SESSION_COOKIE}={each}" for each in many)
    assert session_tokens(request_for(cookie=cookie)) == tuple(many[:MAX_SESSION_COOKIES])


def ingress_request(cookie: str | None = None) -> StarletteRequest:
    request = request_for(root_path="/api/hassio_ingress/synthetic", cookie=cookie)
    request.scope[SCOPE_KEY] = Ingress(prefix="/api/hassio_ingress/synthetic")
    return request


def test_no_boardtape_session_through_ingress():
    """ADR-0023 decisions 13 and 16: no cookie is set, and one sent is ignored."""
    request = ingress_request(cookie=f"{SESSION_COOKIE}={TOKEN}")
    assert session_tokens(request) == ()
    response = StarletteResponse()
    with pytest.raises(RuntimeError, match="Ingress"):
        set_session_cookie(response, request, TOKEN, T0 + SESSION_LIFETIME, now=T0)
    clear_session_cookie(response, request)
    assert "set-cookie" not in response.headers


# ---- Through the application -----------------------------------------------------


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    db = tmp_path / "data" / "boardtape.db"
    settings = Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}")
    )
    at_head(settings)
    app = create_app(settings)

    @app.get("/api/v1/test-sign-in")
    async def sign_in(request: Request, response: Response) -> dict[str, str]:
        set_session_cookie(response, request, TOKEN, dt.datetime.now(dt.UTC) + SESSION_LIFETIME)
        return {}

    @app.get("/api/v1/test-token")
    async def token(request: Request) -> dict[str, str | None]:
        tokens = session_tokens(request)
        return {"token": tokens[0] if tokens else None}

    return app


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_the_app_sets_the_cookie_and_reads_it_back(app: FastAPI, scheme: str):
    with TestClient(app, base_url=f"{scheme}://localhost") as client:
        r = client.get("/api/v1/test-sign-in")
        assert r.status_code == 200, r.text
        header = r.headers["set-cookie"].lower()
        assert "httponly" in header and "samesite=lax" in header and "path=/" in header
        assert ("secure" in header) is (scheme == "https")
        assert client.get("/api/v1/test-token").json() == {"token": TOKEN}


# ---- The actor source (api.deps.actor_sources) -----------------------------------

WHOAMI = Action("test.whoami", Instance)


@pytest.fixture
def signed_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """The application, on a database that migration 0001 made, with a checked GET route."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    url = f"sqlite+aiosqlite:///{tmp_path / 'data' / 'boardtape.db'}"
    (tmp_path / "data").mkdir()
    asyncio.run(migrate.upgrade_async(url))
    app = create_app(Settings(data_dir=tmp_path / "data", database=DatabaseSettings(url=url)))
    app.state.test_url = url

    @app.get("/api/v1/test-whoami")
    async def whoami(actor: Annotated[Actor, require(WHOAMI)]) -> dict[str, int | str | None]:
        return {"user_id": actor.user_id, "via": actor.via, "credential_id": actor.credential_id}

    return app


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


def start_session(app: FastAPI, at: dt.datetime) -> tuple[str, int, int]:
    """A user and a session for them that began, and was last used, ``at``."""

    async def work(db: AsyncSession) -> tuple[str, int, int]:
        user = await add_user(db, "admin-one")
        token, session = await create_session(db, user.id, now=at)
        return token, session.id, user.id

    return in_db(app, work)


def last_used(app: FastAPI, session_id: int) -> dt.datetime | None:
    async def work(db: AsyncSession) -> dt.datetime | None:
        return await db.scalar(select(Session.last_used_at).where(Session.id == session_id))

    return in_db(app, work)


def test_the_session_source_is_wired_first(signed_app: FastAPI):
    assert signed_app.state.actor_sources[0] is session_actor


def test_a_session_cookie_signs_the_request_in(signed_app: FastAPI):
    token, session_id, user_id = start_session(signed_app, dt.datetime.now(dt.UTC))
    with TestClient(signed_app, base_url="http://localhost") as client:
        client.cookies.set(SESSION_COOKIE, token)
        r = client.get("/api/v1/test-whoami")
    assert r.status_code == 200, r.text
    assert r.json() == {"user_id": user_id, "via": Via.SESSION, "credential_id": session_id}


def test_a_get_records_the_last_use(signed_app: FastAPI):
    """get_db does not commit; the source must, or a GET-only session would end in 7 days."""
    began = dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)
    token, session_id, _ = start_session(signed_app, began)
    with TestClient(signed_app, base_url="http://localhost") as client:
        client.cookies.set(SESSION_COOKIE, token)
        assert client.get("/api/v1/test-whoami").status_code == 200
    used = last_used(signed_app, session_id)
    assert used is not None
    assert used - began > dt.timedelta(minutes=59)


def test_an_ended_session_is_not_signed_in_and_its_row_is_deleted(signed_app: FastAPI):
    began = dt.datetime.now(dt.UTC) - SESSION_IDLE_TIMEOUT - DAY
    token, session_id, _ = start_session(signed_app, began)
    with TestClient(signed_app, base_url="http://localhost") as client:
        client.cookies.set(SESSION_COOKIE, token)
        r = client.get("/api/v1/test-whoami")
    assert (r.status_code, r.json()["code"]) == (401, "auth.unauthenticated")
    assert last_used(signed_app, session_id) is None, "the deletion was committed"


@pytest.mark.parametrize("cookie", [None, "", TOKEN])
def test_no_session_no_actor(signed_app: FastAPI, cookie: str | None):
    with TestClient(signed_app, base_url="http://localhost") as client:
        if cookie is not None:
            client.cookies.set(SESSION_COOKIE, cookie)
        r = client.get("/api/v1/test-whoami")
    assert (r.status_code, r.json()["code"]) == (401, "auth.unauthenticated")


@pytest.mark.parametrize("order", ["its own first", "the other first"])
def test_another_instances_cookie_does_not_hide_this_ones(signed_app: FastAPI, order: str):
    """#446: another Boardtape under the same host name sends its cookie too."""
    token, session_id, user_id = start_session(signed_app, dt.datetime.now(dt.UTC))
    pair = [token, STRANGER] if order == "its own first" else [STRANGER, token]
    cookie = "; ".join(f"{SESSION_COOKIE}={each}" for each in pair)
    with TestClient(signed_app, base_url="http://localhost") as client:
        r = client.get("/api/v1/test-whoami", headers={"cookie": cookie})
    assert r.status_code == 200, r.text
    assert r.json() == {"user_id": user_id, "via": Via.SESSION, "credential_id": session_id}


def test_the_first_session_that_has_not_ended_is_the_one(signed_app: FastAPI):
    """An ended session sent first does not hide a live one; its row is deleted."""
    now = dt.datetime.now(dt.UTC)

    async def work(db: AsyncSession) -> tuple[str, int, str, int]:
        user = await add_user(db, "admin-one")
        old, ended = await create_session(db, user.id, now=now - SESSION_IDLE_TIMEOUT - DAY)
        new, live = await create_session(db, user.id, now=now)
        return old, ended.id, new, live.id

    old, ended_id, new, live_id = in_db(signed_app, work)
    cookie = f"{SESSION_COOKIE}={STRANGER}; {SESSION_COOKIE}={old}; {SESSION_COOKIE}={new}"
    with TestClient(signed_app, base_url="http://localhost") as client:
        r = client.get("/api/v1/test-whoami", headers={"cookie": cookie})
    assert r.status_code == 200, r.text
    assert r.json()["credential_id"] == live_id
    assert last_used(signed_app, ended_id) is None, "the ended session's row was deleted"


def test_resolving_several_tokens_finds_the_first_live_session(signed_app: FastAPI):
    now = dt.datetime.now(dt.UTC)

    async def work(db: AsyncSession) -> tuple[int | None, int, bool]:
        user = await add_user(db, "admin-one")
        old, ended = await create_session(db, user.id, now=now - SESSION_LIFETIME - DAY)
        first, one = await create_session(db, user.id, now=now)
        second, _ = await create_session(db, user.id, now=now)
        found = await resolve_session(db, [STRANGER, old, first, second], now=now)
        gone = await db.get(Session, ended.id) is None
        return (found.session.id if found else None), one.id, gone

    found, first_id, gone = in_db(signed_app, work)
    assert found == first_id
    assert gone, "the ended session was deleted"
