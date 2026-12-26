# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Signing in and out, the password, sessions, API keys and the audit log.

AUTH-1, AUTH-3, AUTH-5, AUTH-7 to AUTH-9, and ADR-0023 decisions 16 and 17,
through the routes of ``api.v1.auth`` and ``api.v1.audit`` on a migrated
SQLite database. All names and passwords are synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.ingress import SUPERVISOR_ADDRESS
from boardtape.auth import audit
from boardtape.auth.authorize import Actor, Via
from boardtape.auth.keys import KEY_PREFIX, hash_key
from boardtape.auth.passwords import verify_password
from boardtape.auth.sessions import SESSION_COOKIE
from boardtape.auth.setup import create_administrator
from boardtape.auth.throttle import FAILURE_LIMIT, STATE_KEY, SignInThrottle
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import ApiKey, AuditEntry, Role, Session, User
from boardtape.plugins.defaults import CREATE_DEFAULT

USERNAME = "synthetic-admin"
PASSWORD = "synthetic-password-0123"
NEW_PASSWORD = "synthetic-password-4567"


PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")


def make_settings(tmp_path: Path, url: str | None = None, **kw: Any) -> Settings:
    url = url or f"sqlite+aiosqlite:///{tmp_path / 'data' / 'boardtape.db'}"
    return Settings(data_dir=tmp_path / "data", database=DatabaseSettings(url=url), **kw)


@pytest.fixture(autouse=True)
def no_bundled_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")


def in_db[T](app: FastAPI, work: Callable[[AsyncSession], Any]) -> Any:
    """Run ``work`` on a session of its own, committed, as another process would.

    The app's job worker, scheduler and retention write while it runs. On
    SQLite a deferred transaction that has read cannot then write beside them:
    it fails at once with ``database is locked``. So the transaction begins
    ``IMMEDIATE``, as ``boardtape.cli.common.run_in_session``'s does.
    """

    async def run() -> Any:
        engine = create_engine(app.state.settings.database_url)
        try:
            async with engine.connect() as conn:
                await immediate(conn)  # SQLite: take the write lock before the first read
                async with AsyncSession(bind=conn, expire_on_commit=False) as db:
                    result = await work(db)
                    await db.commit()
                    return result
        finally:
            await engine.dispose()

    return asyncio.run(run())


def migrated_app(tmp_path: Path, url: str | None = None, **kw: Any) -> FastAPI:
    settings = make_settings(tmp_path, url, **kw)
    migrate.upgrade("head", settings)
    return create_app(settings)


async def empty(db: AsyncSession) -> None:
    """PostgreSQL is a shared database: start from no users, keys, sessions or entries."""
    for model in (AuditEntry, ApiKey, Session, User):
        await db.execute(delete(model))


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest) -> str | None:
    if request.param == "sqlite":
        return None
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
def app(tmp_path: Path, database_url: str | None) -> FastAPI:
    """An instance with one administrator, ``USERNAME``, made from the command line."""
    app = migrated_app(tmp_path, database_url)
    in_db(app, empty)
    in_db(app, lambda db: create_administrator(db, USERNAME, PASSWORD))
    return app


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url="http://localhost") as c:
        yield c


@pytest.fixture
def frozen_throttle(app: FastAPI) -> None:
    """Throttle on a clock that stands still: its first delay, a second, outlasts any stall."""
    setattr(app.state, STATE_KEY, SignInThrottle(clock=lambda: 0.0))


@pytest.fixture
def signed_in(client: TestClient) -> TestClient:
    r = client.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD})
    assert r.status_code == 204, r.text
    return client


def entries(app: FastAPI) -> list[AuditEntry]:
    """The app's audit entries, oldest first, but the default source instance's (SRC-9)."""

    async def load(db: AsyncSession) -> list[AuditEntry]:
        statement = select(AuditEntry).where(AuditEntry.action != CREATE_DEFAULT)
        return list(await db.scalars(statement.order_by(AuditEntry.id)))

    return in_db(app, load)


def actions(app: FastAPI) -> list[str]:
    return [entry.action for entry in entries(app)]


def sessions(app: FastAPI) -> list[Session]:
    async def load(db: AsyncSession) -> list[Session]:
        return list(await db.scalars(select(Session).order_by(Session.id)))

    return in_db(app, load)


def the_user(app: FastAPI) -> User:
    async def load(db: AsyncSession) -> User:
        user = await db.scalar(select(User).where(User.username == USERNAME))
        assert user is not None
        return user

    return in_db(app, load)


def other_browser(app: FastAPI) -> TestClient:
    c = TestClient(app, base_url="http://localhost")
    r = c.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD})
    assert r.status_code == 204
    return c


def new_key(client: TestClient, name: str = "synthetic script") -> dict[str, Any]:
    r = client.post("/api/v1/auth/keys", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


# ---- Signing in -------------------------------------------------------------------


def test_signing_in_sets_the_session_cookie_and_is_audited(app: FastAPI, client: TestClient):
    r = client.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD})
    assert r.status_code == 204
    assert r.content == b""
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"{SESSION_COOKIE}=")
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Path=/" in cookie
    assert len(sessions(app)) == 1
    found = entries(app)[-1]
    user = the_user(app)
    assert (found.action, found.actor_kind, found.actor_user_id) == (
        "account.sign_in",
        "user",
        user.id,
    )
    assert (found.target_type, found.target_id) == ("user", str(user.id))


def test_spaces_around_the_username_are_ignored(client: TestClient):
    r = client.post(
        "/api/v1/auth/sign-in", json={"username": f"  {USERNAME} ", "password": PASSWORD}
    )
    assert r.status_code == 204


@pytest.mark.parametrize(
    ("username", "password", "reason"),
    [
        (USERNAME, "synthetic-wrong-password", "wrong_password"),
        ("synthetic-nobody", PASSWORD, "unknown_user"),
        ("", PASSWORD, "unknown_user"),
    ],
)
def test_a_refused_sign_in_never_says_which_was_wrong(
    app: FastAPI, client: TestClient, username: str, password: str, reason: str
):
    r = client.post("/api/v1/auth/sign-in", json={"username": username, "password": password})
    assert r.status_code == 401
    assert r.json() == {
        "code": "auth.sign_in_refused",
        "message": "The username or password is not correct.",
        "hint": "Check both and try again.",
        "retryable": False,
        "fields": [],
    }
    assert r.headers["www-authenticate"].startswith("Bearer")
    assert SESSION_COOKIE not in client.cookies
    assert sessions(app) == []
    failed = entries(app)[-1]
    assert (failed.action, failed.actor_kind, failed.actor_user_id) == (
        "account.sign_in_failed",
        "anonymous",
        None,
    )
    assert failed.details == {"reason": reason}
    if reason == "unknown_user":
        assert failed.target_id is None  # the username typed is not kept
    else:
        assert failed.target_id == str(the_user(app).id)


def test_a_user_without_a_password_cannot_sign_in(app: FastAPI, client: TestClient):
    async def clear(db: AsyncSession) -> None:
        await db.execute(update(User).values(password_hash=None))

    in_db(app, clear)
    r = client.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD})
    assert r.status_code == 401
    assert entries(app)[-1].details == {"reason": "no_password"}


@pytest.mark.usefixtures("frozen_throttle")
def test_repeated_failures_are_slowed(client: TestClient):
    wrong = {"username": USERNAME, "password": "synthetic-wrong-password"}
    for _ in range(FAILURE_LIMIT):
        assert client.post("/api/v1/auth/sign-in", json=wrong).status_code == 401
    r = client.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD})
    assert r.status_code == 429
    assert r.json()["code"] == "auth.too_many_attempts"
    assert int(r.headers["retry-after"]) >= 1


def test_signing_in_again_replaces_this_browsers_session(app: FastAPI, signed_in: TestClient):
    first = signed_in.cookies[SESSION_COOKIE]
    r = signed_in.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD})
    assert r.status_code == 204
    assert signed_in.cookies[SESSION_COOKIE] != first
    assert len(sessions(app)) == 1


def test_sign_in_is_public_and_the_rest_need_a_credential(client: TestClient):
    for method, path in [
        ("GET", "/api/v1/auth/session"),
        ("POST", "/api/v1/auth/sign-out"),
        ("POST", "/api/v1/auth/password"),
        ("POST", "/api/v1/auth/end-other-sessions"),
        ("GET", "/api/v1/auth/keys"),
        ("POST", "/api/v1/auth/keys"),
        ("DELETE", "/api/v1/auth/keys/1"),
        ("GET", "/api/v1/audit-log"),
    ]:
        r = client.request(method, path)
        assert (r.status_code, r.json()["code"]) == (401, "auth.unauthenticated"), path


def test_a_missing_field_is_named(client: TestClient):
    r = client.post("/api/v1/auth/sign-in", json={"username": USERNAME})
    assert r.status_code == 422
    assert [(f["location"], f["field"]) for f in r.json()["fields"]] == [("body", "password")]


# ---- The session ------------------------------------------------------------------


def test_the_session_says_who_is_signed_in(app: FastAPI, signed_in: TestClient):
    r = signed_in.get("/api/v1/auth/session")
    assert r.status_code == 200
    assert r.json() == {
        "user_id": the_user(app).id,
        "username": USERNAME,
        "display_name": None,
        "via": "session",
        "has_password": True,
    }


def test_signing_out_ends_the_session(app: FastAPI, signed_in: TestClient):
    r = signed_in.post("/api/v1/auth/sign-out")
    assert r.status_code == 204
    assert 'boardtape_session=""' in r.headers["set-cookie"]
    assert "Max-Age=0" in r.headers["set-cookie"]
    assert sessions(app) == []
    assert actions(app)[-1] == "account.sign_out"
    assert signed_in.get("/api/v1/auth/session").status_code == 401


#: A token of the right shape that is no session here: another Boardtape's, under
#: the same host name on another port or path (#446).
OTHER_INSTANCE = "synthetic-other-instance-token-0123456789ab"


def both_cookies(client: TestClient, *, own_first: bool) -> dict[str, str]:
    """A ``Cookie`` header with this instance's session and another's, in that order or the
    other, as a browser sends them; the client's own jar is emptied so it adds nothing."""
    own = client.cookies[SESSION_COOKIE]
    client.cookies.clear()
    pair = [own, OTHER_INSTANCE] if own_first else [OTHER_INSTANCE, own]
    return {"cookie": "; ".join(f"{SESSION_COOKIE}={each}" for each in pair)}


@pytest.mark.parametrize("own_first", [True, False], ids=["own first", "other first"])
def test_another_instances_cookie_does_not_sign_this_one_out(signed_in: TestClient, own_first):
    """#446: the browser sends each instance's cookie under one host name to both."""
    r = signed_in.get("/api/v1/auth/session", headers=both_cookies(signed_in, own_first=own_first))
    assert r.status_code == 200, r.text
    assert r.json()["username"] == USERNAME


def test_signing_in_beside_another_instances_cookie_replaces_this_browsers_session(
    app: FastAPI, signed_in: TestClient
):
    r = signed_in.post(
        "/api/v1/auth/sign-in",
        json={"username": USERNAME, "password": PASSWORD},
        headers=both_cookies(signed_in, own_first=False),
    )
    assert r.status_code == 204
    assert len(sessions(app)) == 1


def test_signing_out_beside_another_instances_cookie_clears_this_ones_only(
    app: FastAPI, signed_in: TestClient
):
    r = signed_in.post("/api/v1/auth/sign-out", headers=both_cookies(signed_in, own_first=False))
    assert r.status_code == 204
    assert sessions(app) == []
    cleared = r.headers.get_list("set-cookie")
    assert len(cleared) == 1
    assert cleared[0].startswith('boardtape_session=""')
    assert "Path=/" in cleared[0] and "Max-Age=0" in cleared[0]


def test_signing_out_ends_only_this_session(app: FastAPI, signed_in: TestClient):
    other = other_browser(app)
    assert signed_in.post("/api/v1/auth/sign-out").status_code == 204
    assert other.get("/api/v1/auth/session").status_code == 200


def test_ending_other_sessions_keeps_this_one(app: FastAPI, signed_in: TestClient):
    others = [other_browser(app), other_browser(app)]
    r = signed_in.post("/api/v1/auth/end-other-sessions")
    assert (r.status_code, r.json()) == (200, {"ended": 2})
    assert signed_in.get("/api/v1/auth/session").status_code == 200
    for other in others:
        assert other.get("/api/v1/auth/session").status_code == 401
    last = entries(app)[-1]
    assert (last.action, last.details) == ("account.end_other_sessions", {"sessions_ended": 2})


# ---- The password -----------------------------------------------------------------


def test_changing_the_password_ends_the_other_sessions(app: FastAPI, signed_in: TestClient):
    other = other_browser(app)
    r = signed_in.post(
        "/api/v1/auth/password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert r.status_code == 204
    assert verify_password(NEW_PASSWORD, the_user(app).password_hash).ok
    assert signed_in.get("/api/v1/auth/session").status_code == 200
    assert other.get("/api/v1/auth/session").status_code == 401
    last = entries(app)[-1]
    assert (last.action, last.details) == ("account.change_password", {"sessions_ended": 1})
    signed_in.post("/api/v1/auth/sign-out")
    old = {"username": USERNAME, "password": PASSWORD}
    assert signed_in.post("/api/v1/auth/sign-in", json=old).status_code == 401
    new = {"username": USERNAME, "password": NEW_PASSWORD}
    assert signed_in.post("/api/v1/auth/sign-in", json=new).status_code == 204


def test_changing_the_password_needs_the_current_one(app: FastAPI, signed_in: TestClient):
    r = signed_in.post(
        "/api/v1/auth/password",
        json={"current_password": "synthetic-wrong-password", "new_password": NEW_PASSWORD},
    )
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "auth.current_password_incorrect"
    assert [f["field"] for f in body["fields"]] == ["current_password"]
    assert verify_password(PASSWORD, the_user(app).password_hash).ok


def test_a_password_is_not_reset_outside_home_assistant(app: FastAPI, signed_in: TestClient):
    """The reset without the current password is Home Assistant's alone (HA-10, ADR-0032)."""
    key = new_key(signed_in)["key"]
    body = {"new_password": NEW_PASSWORD}
    r = signed_in.post("/api/v1/auth/reset-password", json=body)
    assert (r.status_code, r.json()["code"]) == (403, "auth.home_assistant_required")
    with TestClient(app, base_url="http://localhost") as script:
        r = script.post("/api/v1/auth/reset-password", json=body, headers=bearer(key))
        assert (r.status_code, r.json()["code"]) == (403, "auth.home_assistant_required")
        r = script.post("/api/v1/auth/reset-password", json=body)
        assert (r.status_code, r.json()["code"]) == (401, "auth.unauthenticated")
    assert verify_password(PASSWORD, the_user(app).password_hash).ok
    assert len(sessions(app)) == 1


def test_a_new_password_must_follow_the_rule(app: FastAPI, signed_in: TestClient):
    r = signed_in.post(
        "/api/v1/auth/password", json={"current_password": PASSWORD, "new_password": "short"}
    )
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "auth.password_too_short"
    assert [f["field"] for f in body["fields"]] == ["new_password"]
    assert verify_password(PASSWORD, the_user(app).password_hash).ok


@pytest.mark.usefixtures("frozen_throttle")
def test_wrong_current_passwords_are_slowed(signed_in: TestClient):
    wrong = {"current_password": "synthetic-wrong-password", "new_password": NEW_PASSWORD}
    for _ in range(FAILURE_LIMIT):
        assert signed_in.post("/api/v1/auth/password", json=wrong).status_code == 422
    r = signed_in.post("/api/v1/auth/password", json=wrong)
    assert r.status_code == 429


# ---- API keys ---------------------------------------------------------------------


def test_a_key_is_shown_once_and_stored_as_a_hash(app: FastAPI, signed_in: TestClient):
    created = new_key(signed_in, "  synthetic script  ")
    key = created["key"]
    assert key.startswith(KEY_PREFIX) and len(key) == len(KEY_PREFIX) + 43
    assert created["name"] == "synthetic script"
    assert created["last_used_at"] is None

    async def load(db: AsyncSession) -> list[ApiKey]:
        return list(await db.scalars(select(ApiKey)))

    (row,) = in_db(app, load)
    assert row.key_hash == hash_key(key) and key not in row.key_hash
    assert row.user_id == row.created_by == the_user(app).id

    listed = signed_in.get("/api/v1/auth/keys").json()
    assert listed["next_cursor"] is None
    assert [set(item) for item in listed["items"]] == [{"id", "name", "created_at", "last_used_at"}]
    last = entries(app)[-1]
    assert (last.action, last.target_type, last.target_id, last.details) == (
        "api_keys.create",
        "api_key",
        str(created["id"]),
        {"name": "synthetic script"},
    )


def test_a_key_acts_as_its_user_and_records_its_use(app: FastAPI, signed_in: TestClient):
    created = new_key(signed_in)
    with TestClient(app, base_url="http://localhost") as script:
        r = script.get("/api/v1/audit-log", headers=bearer(created["key"]))
        assert r.status_code == 200
        r = script.get("/api/v1/audit-log", headers={"Authorization": f"bearer  {created['key']} "})
        assert r.status_code == 200
    listed = signed_in.get("/api/v1/auth/keys").json()["items"]
    assert listed[0]["last_used_at"] is not None


def test_a_key_never_works_on_the_session_routes(app: FastAPI, signed_in: TestClient):
    created = new_key(signed_in)
    with TestClient(app, base_url="http://localhost") as script:
        for method, path, body in [
            ("GET", "/api/v1/auth/session", None),
            ("POST", "/api/v1/auth/sign-out", None),
            (
                "POST",
                "/api/v1/auth/password",
                {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            ),
            ("POST", "/api/v1/auth/end-other-sessions", None),
            ("GET", "/api/v1/auth/keys", None),
            ("POST", "/api/v1/auth/keys", {"name": "synthetic"}),
            ("DELETE", f"/api/v1/auth/keys/{created['id']}", None),
        ]:
            r = script.request(method, path, json=body, headers=bearer(created["key"]))
            assert (r.status_code, r.json()["code"]) == (403, "auth.session_required"), path
    assert len(sessions(app)) == 1
    assert verify_password(PASSWORD, the_user(app).password_hash).ok


@pytest.mark.parametrize(
    "value",
    [
        "",
        "bt_",
        "bt_unknown-key-0123456789abcdef0123456789abcdef",
        "not-a-key",
        "bt_with a space",
        "bt_ünïcode-0123456789abcdef0123456789abcdef",
    ],
)
def test_a_bearer_value_that_is_not_a_key_is_refused(client: TestClient, value: str):
    # As bytes: httpx sends only ASCII text, and a client may send anything.
    r = client.get("/api/v1/audit-log", headers={"Authorization": f"Bearer {value}".encode()})
    assert (r.status_code, r.json()["code"]) == (401, "auth.unauthenticated")
    assert r.json()["message"] == "The API key is not valid."
    assert r.headers["www-authenticate"] == 'Bearer realm="Boardtape", error="invalid_token"'


def test_another_authorization_scheme_is_not_a_key(client: TestClient):
    r = client.get("/api/v1/audit-log", headers={"Authorization": "Basic c3ludGhldGljOng="})
    assert r.status_code == 401
    assert r.json()["message"] == "Sign in to do this."


def test_a_revoked_key_stops_working(app: FastAPI, signed_in: TestClient):
    created = new_key(signed_in)
    r = signed_in.delete(f"/api/v1/auth/keys/{created['id']}")
    assert r.status_code == 204
    assert signed_in.get("/api/v1/auth/keys").json()["items"] == []
    with TestClient(app, base_url="http://localhost") as script:
        assert script.get("/api/v1/audit-log", headers=bearer(created["key"])).status_code == 401
    assert actions(app)[-1] == "api_keys.revoke"
    assert signed_in.delete(f"/api/v1/auth/keys/{created['id']}").status_code == 404
    assert signed_in.delete("/api/v1/auth/keys/999").status_code == 404


def test_a_key_name_is_required(signed_in: TestClient):
    r = signed_in.post("/api/v1/auth/keys", json={"name": "   "})
    assert r.status_code == 422
    assert [f["field"] for f in r.json()["fields"]] == ["name"]


def test_keys_page_newest_first(signed_in: TestClient):
    ids = [new_key(signed_in, f"synthetic {n}")["id"] for n in range(3)]
    first = signed_in.get("/api/v1/auth/keys", params={"limit": 2}).json()
    assert [item["id"] for item in first["items"]] == ids[:0:-1]
    rest = signed_in.get("/api/v1/auth/keys", params={"cursor": first["next_cursor"]}).json()
    assert [item["id"] for item in rest["items"]] == [ids[0]]
    assert rest["next_cursor"] is None


def test_a_session_cookie_wins_over_a_bad_key(signed_in: TestClient):
    r = signed_in.get("/api/v1/auth/session", headers=bearer("bt_not-a-real-key"))
    assert r.status_code == 200


# ---- The audit log ----------------------------------------------------------------


def test_the_audit_log_is_newest_first_and_pages(app: FastAPI, signed_in: TestClient):
    signed_in.post("/api/v1/auth/end-other-sessions")
    created = new_key(signed_in)
    page = signed_in.get("/api/v1/audit-log", params={"limit": 2}).json()
    assert [item["action"] for item in page["items"]] == [
        "api_keys.create",
        "account.end_other_sessions",
    ]
    newest = page["items"][0]
    user = the_user(app)
    assert newest["actor_kind"] == "user"
    assert (newest["actor_user_id"], newest["actor_username"]) == (user.id, USERNAME)
    assert (newest["actor_api_key_id"], newest["actor_api_key_name"]) == (None, None)
    assert (newest["target_type"], newest["target_id"]) == ("api_key", str(created["id"]))
    rest = signed_in.get("/api/v1/audit-log", params={"cursor": page["next_cursor"]}).json()
    # Between them, the default source instance the server makes when it starts (SRC-9),
    # by the system; on the shared PostgreSQL database another test may have made one before.
    defaults = [item for item in rest["items"] if item["action"] == CREATE_DEFAULT]
    assert [item["actor_kind"] for item in defaults] in ([], ["system"])
    assert [item["action"] for item in rest["items"] if item not in defaults] == [
        "account.sign_in",
        "users.create_admin",
    ]
    assert rest["items"][-1]["actor_kind"] == "cli"
    assert rest["next_cursor"] is None


def test_the_audit_log_names_the_key_an_action_used(app: FastAPI, signed_in: TestClient):
    created = new_key(signed_in, "synthetic script")

    async def write(db: AsyncSession) -> None:
        user = await db.scalar(select(User).where(User.username == USERNAME))
        assert user is not None
        actor = Actor.of(user, Via.API_KEY, created["id"])
        await audit.record(db, actor, "test.something", audit.Target("thing", 7, library_id=None))

    in_db(app, write)
    newest = signed_in.get("/api/v1/audit-log").json()["items"][0]
    assert (newest["action"], newest["actor_api_key_id"], newest["actor_api_key_name"]) == (
        "test.something",
        created["id"],
        "synthetic script",
    )


# ---- The audit writer -------------------------------------------------------------


@pytest.mark.parametrize(
    "details",
    [
        {"password": "x"},
        {"new_Password": "x"},
        {"nested": {"setup_token": "x"}},
        {"items": [{"cookie": "x"}]},
        {"key_hash": "x"},
        {"client_secret": "x"},
    ],
)
def test_the_writer_refuses_details_that_name_a_secret(app: FastAPI, details: dict[str, Any]):
    async def write(db: AsyncSession) -> None:
        await audit.record(db, audit.SYSTEM, "test.something", details=details)

    with pytest.raises(ValueError, match="never holds a secret"):
        in_db(app, write)


def test_the_writer_refuses_details_that_are_not_json(app: FastAPI):
    async def write(db: AsyncSession) -> None:
        await audit.record(
            db, audit.SYSTEM, "test.something", details={"when": dt.datetime.now(dt.UTC)}
        )

    with pytest.raises(TypeError):
        in_db(app, write)


def test_creating_an_administrator_from_the_command_line_is_audited(app: FastAPI):
    (first,) = entries(app)
    assert (first.action, first.actor_kind, first.actor_user_id) == (
        "users.create_admin",
        "cli",
        None,
    )
    assert (first.target_type, first.target_id) == ("user", str(the_user(app).id))


@pytest.mark.usefixtures("not_set_up")
def test_setup_records_the_administrator_and_the_sign_in(tmp_path: Path):
    app = migrated_app(tmp_path)
    token = app.state.setup.issue_token()
    with TestClient(app, base_url="http://localhost") as c:
        r = c.post(
            "/api/v1/setup", json={"token": token, "username": USERNAME, "password": PASSWORD}
        )
        assert r.status_code == 201
        assert c.get("/api/v1/auth/session").json()["username"] == USERNAME
    made, signed_in = entries(app)
    user_id = str(r.json()["id"])
    assert (made.action, made.actor_kind, made.target_id) == (
        "users.create_admin",
        "setup",
        user_id,
    )
    assert (signed_in.action, signed_in.actor_kind, signed_in.target_id) == (
        "account.sign_in",
        "user",
        user_id,
    )


# ---- Through Home Assistant (ADR-0023 decisions 16 and 17) ------------------------------


def home_assistant_app(tmp_path: Path) -> FastAPI:
    app = migrated_app(tmp_path, home_assistant=HomeAssistantSettings(enabled=True))
    in_db(app, lambda db: create_administrator(db, USERNAME, PASSWORD))
    return app


INGRESS_HEADERS = {
    "X-Ingress-Path": "/api/hassio_ingress/Synthetic_Token-0123456789",
    "X-Forwarded-Prefix": "/api/hassio_ingress/Synthetic_Token-0123456789",
    "X-Remote-User-Id": "0123456789abcdef0123456789abcdef",
    "X-Remote-User-Name": "synthetic-ha-admin",
    "X-Remote-User-Display-Name": "Synthetic Admin",
    "X-Remote-User-Groups": "system-admin",
    "X-Hass-Source": "core.ingress",
}


def test_signing_in_through_ingress_has_a_coded_answer(tmp_path: Path):
    app = home_assistant_app(tmp_path)
    with TestClient(app, base_url="http://localhost", client=(SUPERVISOR_ADDRESS, 50000)) as c:
        r = c.post(
            "/api/v1/auth/sign-in",
            json={"username": USERNAME, "password": PASSWORD},
            headers=INGRESS_HEADERS,
        )
    assert (r.status_code, r.json()["code"]) == (409, "auth.through_home_assistant")
    assert "set-cookie" not in r.headers
    assert actions(app) == ["users.create_admin"]  # no sign-in, and no failed one


def test_a_key_is_ignored_through_ingress(tmp_path: Path):
    """Decision 13: an Ingress request is its Home Assistant user, whatever key it carries."""
    app = home_assistant_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as c:
        r = c.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD})
        assert r.status_code == 204
        key = new_key(c)["key"]
    with TestClient(app, base_url="http://localhost", client=(SUPERVISOR_ADDRESS, 50000)) as c:
        r = c.get("/api/v1/auth/session", headers={**INGRESS_HEADERS, **bearer(key)})
    assert r.status_code == 200, r.text
    assert (r.json()["username"], r.json()["via"]) == (None, "home_assistant")


@pytest.fixture
def through_home_assistant(app: FastAPI) -> Iterator[TestClient]:
    """A client whose requests come signed in by Home Assistant (as work package 2.10's source)."""
    user = the_user(app)

    async def home_assistant(request: Request, db: AsyncSession) -> Actor | None:
        del request, db
        return Actor(user_id=user.id, role=Role.ADMIN, via=Via.HOME_ASSISTANT)

    with TestClient(app, base_url="http://localhost") as c:
        app.state.actor_sources = (home_assistant,)
        yield c


def test_home_assistant_has_no_boardtape_session_to_change(through_home_assistant: TestClient):
    c = through_home_assistant
    r = c.get("/api/v1/auth/session")
    assert (r.status_code, r.json()["via"]) == (200, "home_assistant")
    for path in ["/api/v1/auth/sign-out", "/api/v1/auth/end-other-sessions"]:
        r = c.post(path)
        assert (r.status_code, r.json()["code"]) == (409, "auth.through_home_assistant"), path
    # The password changes through Home Assistant (ADR-0023 decision 26), giving
    # the current one; test_home_assistant_own_port covers the rest.
    body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    assert c.post("/api/v1/auth/password", json=body).status_code == 204


def test_home_assistant_can_manage_keys(through_home_assistant: TestClient):
    c = through_home_assistant
    created = new_key(c)
    assert [k["id"] for k in c.get("/api/v1/auth/keys").json()["items"]] == [created["id"]]
    assert c.delete(f"/api/v1/auth/keys/{created['id']}").status_code == 204
