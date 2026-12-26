# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""HA-10's own port (ADR-0023 decision 26, work package 7.18).

A second listener, in app mode only and off by default, that serves every
route under ``/boardtape/`` with Boardtape's own sign-in: identity headers are
never honoured on it, whatever the peer; the host check is the full one; the
session cookie's path is ``/boardtape/``. A user Home Assistant's sign-in made
sets a first username and password from inside Home Assistant to sign in
there, and resets a lost password there too (ADR-0032). Every token, id, name and
password below is synthetic.

The tests tell the two ports apart as the server does: by the port in the ASGI
``server``, which ``TestClient`` takes from its base URL and uvicorn from the
socket.
"""

import asyncio
import logging
import socket
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape import cli
from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.ingress import SUPERVISOR_ADDRESS
from boardtape.auth.keys import create_key
from boardtape.auth.sessions import SESSION_COOKIE
from boardtape.auth.setup import create_administrator
from boardtape.cli import serve
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings, ServerSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import AuditEntry, Session, User

OWN_PORT = 8124
TOKEN = "Synthetic_Token-0123456789"
PREFIX = f"/api/hassio_ingress/{TOKEN}"
USER_ID = "0123456789abcdef0123456789abcdef"
PASSWORD = "synthetic correct horse"
NEW_PASSWORD = "synthetic battery staple"

#: What the Supervisor sends with every Ingress request (as in test_ingress).
INGRESS_HEADERS = {
    "X-Ingress-Path": PREFIX,
    "X-Remote-User-Id": USER_ID,
    "X-Remote-User-Name": "synthetic-admin",
    "X-Remote-User-Display-Name": "Synthetic Admin",
    "X-Remote-User-Groups": "system-admin",
    "X-Hass-Source": "core.ingress",
    "X-Forwarded-Prefix": PREFIX,
}
HA_HEADERS = {name.lower() for name in INGRESS_HEADERS}

SESSION = "/api/v1/auth/session"
SIGN_IN = "/api/v1/auth/sign-in"
SIGN_OUT = "/api/v1/auth/sign-out"
FIRST_PASSWORD = "/api/v1/auth/first-password"
PASSWORD_ROUTE = "/api/v1/auth/password"
RESET_PASSWORD = "/api/v1/auth/reset-password"
HEALTH = "/api/v1/system/health"

BUILT_INDEX = """<!doctype html>
<html lang="en">
  <head>
    <script src="./cut-opener.js"></script>
    <script type="module" crossorigin src="./assets/app-1a2b3c.js"></script>
  </head>
  <body><div id="root"></div></body>
</html>
"""


# ---- The application ---------------------------------------------------------------


def make_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    port: int | None = OWN_PORT,
    dist: Path | None = None,
    **server: object,
) -> FastAPI:
    """App mode on a migrated database, with HA-10's port at ``port``, and an echo route."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    url = f"sqlite+aiosqlite:///{data / 'boardtape.db'}"
    asyncio.run(migrate.upgrade_async(url))
    app = create_app(
        Settings(
            data_dir=data,
            database=DatabaseSettings(url=url),
            home_assistant=HomeAssistantSettings(enabled=True, port=port),
            server=ServerSettings(**server),  # type: ignore[arg-type]
            **({"web": {"dist": dist}} if dist else {}),  # type: ignore[arg-type]
        )
    )
    app.state.test_url = url

    @app.get("/api/v1/test-echo")
    async def echo(request: Request) -> dict:
        return {
            "headers": [name for name, _ in request.headers.items()],
            "root_path": request.scope.get("root_path", ""),
            "url": str(request.url),
        }

    return app


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    return make_app(tmp_path, monkeypatch)


def on_own_port(app: FastAPI, peer: str = "192.0.2.10", host: str = "127.0.0.1") -> TestClient:
    """A client of HA-10's port, reached as ``host`` from ``peer``."""
    return TestClient(
        app,
        base_url=f"http://{host}:{OWN_PORT}",
        client=(peer, 50000),
        raise_server_exceptions=False,
    )


def through_ingress(app: FastAPI) -> TestClient:
    """A client of the Ingress port, from the Supervisor."""
    return TestClient(
        app,
        base_url="http://homeassistant.local:8123",
        client=(SUPERVISOR_ADDRESS, 50000),
        raise_server_exceptions=False,
    )


def in_db(app: FastAPI, work):
    async def run():
        engine = create_engine(app.state.test_url)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as db:
                result = await work(db)
                await db.commit()
                return result
        finally:
            await engine.dispose()

    return asyncio.run(run())


def add_admin(app: FastAPI, username: str = "synthetic-admin") -> int:
    async def work(db: AsyncSession) -> int:
        return (await create_administrator(db, username, PASSWORD)).id

    return in_db(app, work)


def users(app: FastAPI) -> list[User]:
    async def work(db: AsyncSession) -> list[User]:
        return list((await db.scalars(select(User).order_by(User.id))).all())

    return in_db(app, work)


def sessions(app: FastAPI) -> list[Session]:
    async def work(db: AsyncSession) -> list[Session]:
        return list((await db.scalars(select(Session))).all())

    return in_db(app, work)


def audit_actions(app: FastAPI) -> list[AuditEntry]:
    async def work(db: AsyncSession) -> list[AuditEntry]:
        return list((await db.scalars(select(AuditEntry).order_by(AuditEntry.id))).all())

    return in_db(app, work)


def assert_error(r, status: int, code: str) -> None:
    assert r.status_code == status, r.text
    assert r.json()["code"] == code


def csp(response) -> dict[str, str]:
    policy = response.headers["content-security-policy"]
    return dict(part.strip().split(" ", 1) for part in policy.split(";"))


def sign_in(c: TestClient, username: str = "synthetic-admin", password: str = PASSWORD):
    return c.post(f"/boardtape{SIGN_IN}", json={"username": username, "password": password})


# ---- The setting ---------------------------------------------------------------------


def test_the_own_port_is_off_by_default():
    assert Settings().home_assistant.port is None


def test_the_own_port_from_the_environment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BOARDTAPE__HOME_ASSISTANT__ENABLED", "true")
    monkeypatch.setenv("BOARDTAPE__HOME_ASSISTANT__PORT", "8124")
    assert Settings().home_assistant.port == 8124


def test_the_own_port_needs_app_mode(tmp_path: Path):
    with pytest.raises(ValidationError, match=r"needs home_assistant\.enabled on"):
        Settings(data_dir=tmp_path, home_assistant=HomeAssistantSettings(port=OWN_PORT))


def test_the_own_port_is_not_the_server_port(tmp_path: Path):
    with pytest.raises(ValidationError, match=r"must differ from server\.port"):
        Settings(
            data_dir=tmp_path,
            server=ServerSettings(port=OWN_PORT),
            home_assistant=HomeAssistantSettings(enabled=True, port=OWN_PORT),
        )


@pytest.mark.parametrize("port", [0, -1, 65536])
def test_the_own_port_is_a_real_port(tmp_path: Path, port: int):
    with pytest.raises(ValidationError):
        HomeAssistantSettings(enabled=True, port=port)


def test_without_the_own_port_its_number_is_an_ordinary_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Off, a request on that port number is not served under /boardtape/."""
    app = make_app(tmp_path, monkeypatch, port=None)
    with on_own_port(app) as c:
        assert c.get(HEALTH).status_code == 200
        assert c.get(f"/boardtape{HEALTH}").status_code == 404


# ---- Identity headers are never honoured on the own port -------------------------------


@pytest.mark.parametrize("peer", [SUPERVISOR_ADDRESS, "192.0.2.10", "127.0.0.1"])
def test_identity_headers_are_never_honoured_on_the_own_port(app: FastAPI, peer: str):
    with on_own_port(app, peer=peer) as c:
        assert_error(
            c.get(f"/boardtape{SESSION}", headers=INGRESS_HEADERS), 401, "auth.unauthenticated"
        )
        echo = c.get("/boardtape/api/v1/test-echo", headers=INGRESS_HEADERS)
    assert not HA_HEADERS & set(echo.json()["headers"]), echo.json()["headers"]
    assert echo.json()["root_path"] == "/boardtape"
    assert csp(echo)["frame-ancestors"] == "'none'"
    assert echo.headers["x-frame-options"] == "DENY"
    assert users(app) == []


def test_ingress_still_works_on_the_ingress_port(app: FastAPI):
    with through_ingress(app) as c:
        r = c.get(SESSION, headers=INGRESS_HEADERS)
        echo = c.get("/api/v1/test-echo", headers=INGRESS_HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["via"] == "home_assistant"
    assert r.json()["has_password"] is False
    assert echo.json()["root_path"] == PREFIX
    assert csp(echo)["frame-ancestors"] == "'self'"


def test_the_ingress_port_has_no_boardtape_prefix(app: FastAPI):
    with through_ingress(app) as c:
        assert c.get(f"/boardtape{HEALTH}", headers=INGRESS_HEADERS).status_code == 404


# ---- Everything under /boardtape/ ------------------------------------------------------


def test_the_own_port_serves_everything_under_boardtape(app: FastAPI):
    with on_own_port(app) as c:
        assert c.get(f"/boardtape{HEALTH}").status_code == 200
        echo = c.get("/boardtape/api/v1/test-echo").json()
    assert echo["root_path"] == "/boardtape"
    assert echo["url"] == f"http://127.0.0.1:{OWN_PORT}/boardtape/api/v1/test-echo"


@pytest.mark.parametrize(
    "path", ["/", HEALTH, "/api/v1/auth/session", "/boardtapes/x", "/x/boardtape/"]
)
def test_the_own_port_answers_nothing_outside_boardtape(app: FastAPI, path: str):
    with on_own_port(app) as c:
        r = c.get(path, follow_redirects=False)
    assert_error(r, 404, "http.not_found")
    assert csp(r)["frame-ancestors"] == "'none'"


def test_boardtape_alone_redirects_into_the_prefix(app: FastAPI):
    with on_own_port(app) as c:
        r = c.get("/boardtape?x=1", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/boardtape/?x=1"


def test_the_ui_is_served_under_boardtape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(BUILT_INDEX)
    (dist / "assets" / "app-1a2b3c.js").write_text("console.log(1)")
    (dist / "cut-opener.js").write_text("window.opener = null;")
    app = make_app(tmp_path, monkeypatch, dist=dist)
    with on_own_port(app) as c:
        page = c.get("/boardtape/archive")
        asset = c.get("/boardtape/assets/app-1a2b3c.js")
    assert page.status_code == 200
    assert '<meta name="boardtape-prefix" content="/boardtape">' in page.text
    assert 'src="/boardtape/assets/app-1a2b3c.js"' in page.text
    assert 'src="/boardtape/cut-opener.js"' in page.text
    assert asset.status_code == 200
    assert csp(page)["frame-ancestors"] == "'none'"


# ---- The full host check ---------------------------------------------------------------


@pytest.mark.parametrize("peer", [SUPERVISOR_ADDRESS, "192.0.2.10"])
def test_the_own_port_keeps_the_full_host_check(app: FastAPI, peer: str):
    """Home Assistant's name is refused, as any name not allowed, Ingress headers or not."""
    with on_own_port(app, peer=peer, host="homeassistant.local") as c:
        assert_error(c.get(f"/boardtape{HEALTH}"), 400, "request.host_not_allowed")
        assert_error(
            c.get(f"/boardtape{HEALTH}", headers=INGRESS_HEADERS), 400, "request.host_not_allowed"
        )
        # Before the prefix: a refused name learns nothing of the paths.
        assert_error(c.get("/", follow_redirects=False), 400, "request.host_not_allowed")
        assert_error(c.get("/boardtape", follow_redirects=False), 400, "request.host_not_allowed")


def test_a_refused_name_is_told_of_the_apps_option_not_of_settings_it_cannot_set(
    app: FastAPI, caplog: pytest.LogCaptureFixture
):
    """HA-2, HA-10 (#544): the app's user has one place for these names, and it has a name."""
    with (
        caplog.at_level(logging.WARNING, logger="boardtape.api.guards"),
        on_own_port(app, host="homeassistant.local") as c,
    ):
        r = c.get(f"/boardtape{HEALTH}")
    assert_error(r, 400, "request.host_not_allowed")
    hint = r.json()["hint"]
    assert "Host names for the own port" in hint
    assert "Configuration tab" in hint and "Home Assistant" in hint
    (line,) = [m for m in caplog.messages if "refused a request for Host" in m]
    assert "homeassistant.local" in line
    assert "Host names for the own port" in line
    # Neither can be set in the app, and neither is shown there under that name.
    for said in (hint, line):
        assert "server.allowed_hosts" not in said
        assert "server.base_url" not in said


def test_the_own_port_answers_an_allowed_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app = make_app(tmp_path, monkeypatch, allowed_hosts=["homeassistant.local"])
    with on_own_port(app, host="homeassistant.local") as c:
        assert c.get(f"/boardtape{HEALTH}").status_code == 200


# ---- Boardtape's own sign-in, and the cookie's path ---------------------------------------


def test_signing_in_on_the_own_port_sets_a_cookie_under_boardtape(app: FastAPI):
    add_admin(app)
    with on_own_port(app) as c:
        r = sign_in(c)
        assert r.status_code == 204, r.text
        cookie = r.headers["set-cookie"]
        assert f"{SESSION_COOKIE}=" in cookie
        assert "Path=/boardtape/" in cookie
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie
        session = c.get(f"/boardtape{SESSION}")
    assert session.status_code == 200, session.text
    assert session.json()["via"] == "session"
    assert session.json()["has_password"] is True


def test_signing_out_on_the_own_port_clears_the_cookie_under_boardtape(app: FastAPI):
    add_admin(app)
    with on_own_port(app) as c:
        assert sign_in(c).status_code == 204
        r = c.post("/boardtape/api/v1/auth/sign-out")
    assert r.status_code == 204, r.text
    assert "Path=/boardtape/" in r.headers["set-cookie"]


def test_an_api_key_works_on_the_own_port(app: FastAPI):
    user_id = add_admin(app)

    async def work(db: AsyncSession) -> str:
        key, _ = await create_key(db, user_id, "synthetic key")
        return key

    key = in_db(app, work)
    with on_own_port(app) as c:
        r = c.get("/boardtape/api/v1/jobs", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200, r.text


def test_the_own_port_has_no_setup(app: FastAPI):
    """App mode: no setup, so an empty instance just has no one to sign in (decision 17)."""
    with on_own_port(app) as c:
        assert_error(c.get(f"/boardtape{SESSION}"), 401, "auth.unauthenticated")
        assert c.get("/boardtape/api/v1/setup").status_code == 404


# ---- A first password, set inside Home Assistant ------------------------------------------


def first_password(c: TestClient, username: str = "synthetic-port", password: str = PASSWORD):
    return c.post(
        FIRST_PASSWORD,
        headers=INGRESS_HEADERS,
        json={"username": username, "new_password": password},
    )


def test_a_first_password_set_inside_home_assistant_signs_in_on_the_own_port(app: FastAPI):
    with through_ingress(app) as c:
        r = first_password(c, username="  synthetic-port  ")
        assert r.status_code == 204, r.text
        session = c.get(SESSION, headers=INGRESS_HEADERS).json()
    assert session["has_password"] is True
    assert session["username"] == "synthetic-port"
    [user] = users(app)
    assert user.home_assistant_user_id == USER_ID
    assert user.password_hash and user.password_hash.startswith("$argon2id$")
    with on_own_port(app) as c:
        assert sign_in(c, "synthetic-port").status_code == 204
        assert c.get(f"/boardtape{SESSION}").json()["user_id"] == user.id
    entry = next(e for e in audit_actions(app) if e.action == "account.first_password")
    assert entry.actor_user_id == user.id
    assert PASSWORD not in repr(entry.details)


def test_a_first_password_needs_no_current_one_but_follows_the_rule(app: FastAPI):
    with through_ingress(app) as c:
        r = first_password(c, password="short")
    assert r.status_code == 422, r.text
    assert r.json()["fields"][0]["field"] == "new_password"
    assert users(app)[0].password_hash is None


def test_a_first_password_is_refused_once_there_is_one(app: FastAPI):
    with through_ingress(app) as c:
        assert first_password(c).status_code == 204
        assert_error(first_password(c, "another-name"), 409, "auth.password_already_set")
    assert users(app)[0].username == "synthetic-port"


def test_a_first_password_needs_a_username_of_its_own(app: FastAPI):
    add_admin(app, username="taken-name")
    with through_ingress(app) as c:
        r = first_password(c, username="taken-name")
        assert_error(r, 422, "auth.username_taken")
        assert r.json()["fields"][0]["field"] == "username"
        assert first_password(c, username="   ").status_code == 422


def test_a_first_password_is_not_for_a_session_or_a_key(app: FastAPI):
    user_id = add_admin(app)

    async def work(db: AsyncSession) -> str:
        key, _ = await create_key(db, user_id, "synthetic key")
        return key

    key = in_db(app, work)
    body = {"username": "synthetic-other", "new_password": NEW_PASSWORD}
    with on_own_port(app) as c:
        r = c.post(
            f"/boardtape{FIRST_PASSWORD}", json=body, headers={"Authorization": f"Bearer {key}"}
        )
        assert_error(r, 403, "auth.session_required")
        assert sign_in(c).status_code == 204
        assert_error(
            c.post(f"/boardtape{FIRST_PASSWORD}", json=body), 409, "auth.password_already_set"
        )


def test_a_first_password_needs_a_sign_in(app: FastAPI):
    with on_own_port(app) as c:
        r = c.post(
            f"/boardtape{FIRST_PASSWORD}",
            json={"username": "synthetic-port", "new_password": PASSWORD},
            headers=INGRESS_HEADERS,
        )
    assert_error(r, 401, "auth.unauthenticated")
    assert users(app) == []


# ---- Changing it inside Home Assistant -------------------------------------------------


def test_changing_the_password_inside_home_assistant_ends_every_session(app: FastAPI):
    with through_ingress(app) as c:
        assert first_password(c).status_code == 204
    with on_own_port(app) as c:
        assert sign_in(c, "synthetic-port").status_code == 204
    assert len(sessions(app)) == 1
    with through_ingress(app) as c:
        wrong = c.post(
            PASSWORD_ROUTE,
            headers=INGRESS_HEADERS,
            json={"current_password": "not the password", "new_password": NEW_PASSWORD},
        )
        assert_error(wrong, 422, "auth.current_password_incorrect")
        r = c.post(
            PASSWORD_ROUTE,
            headers=INGRESS_HEADERS,
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        )
    assert r.status_code == 204, r.text
    assert sessions(app) == []
    with on_own_port(app) as c:
        assert sign_in(c, "synthetic-port", NEW_PASSWORD).status_code == 204


def test_changing_a_password_there_is_none_of(app: FastAPI):
    with through_ingress(app) as c:
        r = c.post(
            PASSWORD_ROUTE,
            headers=INGRESS_HEADERS,
            json={"current_password": "", "new_password": NEW_PASSWORD},
        )
    assert_error(r, 409, "auth.no_password")


# ---- Resetting a lost one through Home Assistant (ADR-0032) -------------------------------


def reset_password(c: TestClient, password: str = NEW_PASSWORD):
    return c.post(RESET_PASSWORD, headers=INGRESS_HEADERS, json={"new_password": password})


def add_key(app: FastAPI, user_id: int) -> str:
    async def work(db: AsyncSession) -> str:
        key, _ = await create_key(db, user_id, "synthetic key")
        return key

    return in_db(app, work)


def with_a_password_and_a_session(app: FastAPI) -> User:
    """The Home Assistant user, with a password, signed in on the own port."""
    with through_ingress(app) as c:
        assert first_password(c).status_code == 204
    with on_own_port(app) as c:
        assert sign_in(c, "synthetic-port").status_code == 204
    [user] = users(app)
    assert len(sessions(app)) == 1
    return user


def assert_nothing_was_reset(app: FastAPI, user: User) -> None:
    assert next(u for u in users(app) if u.id == user.id).password_hash == user.password_hash
    assert len([s for s in sessions(app) if s.user_id == user.id]) == 1
    assert "account.reset_password" not in [e.action for e in audit_actions(app)]


def test_a_reset_through_home_assistant_needs_no_current_password(app: FastAPI):
    before = with_a_password_and_a_session(app)
    with through_ingress(app) as c:
        r = reset_password(c)
        assert r.status_code == 204, r.text
        assert "set-cookie" not in r.headers
    [user] = users(app)
    assert user.username == before.username
    with on_own_port(app) as c:
        assert_error(sign_in(c, "synthetic-port", PASSWORD), 401, "auth.sign_in_refused")
        assert sign_in(c, "synthetic-port", NEW_PASSWORD).status_code == 204
        assert c.get(f"/boardtape{SESSION}").json()["user_id"] == user.id


def test_a_reset_ends_every_session_of_that_user_and_no_one_elses(app: FastAPI):
    user = with_a_password_and_a_session(app)
    other = add_admin(app, username="synthetic-other")
    with on_own_port(app) as c:
        assert sign_in(c, "synthetic-other").status_code == 204
    # A second browser of the user's, still open while the password is reset.
    with on_own_port(app) as browser:
        assert sign_in(browser, "synthetic-port").status_code == 204
        with through_ingress(app) as c:
            assert reset_password(c).status_code == 204
        assert_error(browser.get(f"/boardtape{SESSION}"), 401, "auth.unauthenticated")
    assert [s.user_id for s in sessions(app)] == [other]
    assert user.id != other


def test_a_reset_leaves_the_api_keys_working(app: FastAPI):
    user = with_a_password_and_a_session(app)
    bearer = {"Authorization": f"Bearer {add_key(app, user.id)}"}
    with through_ingress(app) as c:
        assert reset_password(c).status_code == 204
    with on_own_port(app) as c:
        r = c.get("/boardtape/api/v1/libraries", headers=bearer)
        assert r.status_code == 200, r.text


def test_a_reset_has_an_audit_entry_of_its_own(app: FastAPI):
    user = with_a_password_and_a_session(app)
    with through_ingress(app) as c:
        assert reset_password(c).status_code == 204
    entries = audit_actions(app)
    [entry] = [e for e in entries if e.action == "account.reset_password"]
    assert (entry.actor_kind, entry.actor_user_id) == ("user", user.id)
    assert entry.actor_api_key_id is None
    assert (entry.target_type, entry.target_id) == ("user", str(user.id))
    assert entry.details == {"sessions_ended": 1}
    assert "account.change_password" not in [e.action for e in entries]


def test_a_reset_follows_the_password_rule(app: FastAPI):
    user = with_a_password_and_a_session(app)
    with through_ingress(app) as c:
        for refused in ("too few", "x" * 1025):
            r = reset_password(c, refused)
            assert r.status_code == 422, r.text
            assert r.json()["fields"][0]["field"] == "new_password"
            assert refused not in r.text
    assert_nothing_was_reset(app, user)


def test_a_reset_is_refused_to_a_session_and_to_a_key(app: FastAPI):
    user = with_a_password_and_a_session(app)
    bearer = {"Authorization": f"Bearer {add_key(app, user.id)}"}
    body = {"new_password": NEW_PASSWORD}
    with on_own_port(app) as c:
        r = c.post(f"/boardtape{RESET_PASSWORD}", json=body, headers=bearer)
        assert_error(r, 403, "auth.home_assistant_required")
        # Home Assistant's headers beside the key change nothing on this port.
        r = c.post(f"/boardtape{RESET_PASSWORD}", json=body, headers={**INGRESS_HEADERS, **bearer})
        assert_error(r, 403, "auth.home_assistant_required")
    assert_nothing_was_reset(app, user)
    with on_own_port(app) as c:
        assert sign_in(c, "synthetic-port").status_code == 204
        r = c.post(f"/boardtape{RESET_PASSWORD}", json=body)
        assert_error(r, 403, "auth.home_assistant_required")
        r = c.post(f"/boardtape{RESET_PASSWORD}", json=body, headers=INGRESS_HEADERS)
        assert_error(r, 403, "auth.home_assistant_required")
        assert c.get(f"/boardtape{SESSION}").status_code == 200
        assert c.post(f"/boardtape{SIGN_OUT}").status_code == 204
    assert_nothing_was_reset(app, user)


def test_a_reset_needs_a_sign_in(app: FastAPI):
    user = with_a_password_and_a_session(app)
    with on_own_port(app, peer=SUPERVISOR_ADDRESS) as c:
        r = c.post(
            f"/boardtape{RESET_PASSWORD}",
            json={"new_password": NEW_PASSWORD},
            headers=INGRESS_HEADERS,
        )
    assert_error(r, 401, "auth.unauthenticated")
    assert_nothing_was_reset(app, user)


def test_a_reset_is_for_home_assistant_administrators(app: FastAPI):
    user = with_a_password_and_a_session(app)
    headers = {**INGRESS_HEADERS, "X-Remote-User-Groups": "system-users"}
    with through_ingress(app) as c:
        r = c.post(RESET_PASSWORD, json={"new_password": NEW_PASSWORD}, headers=headers)
    assert r.status_code == 403, r.text
    assert_nothing_was_reset(app, user)


def test_a_reset_is_not_for_a_user_without_a_password(app: FastAPI):
    with through_ingress(app) as c:
        assert_error(reset_password(c), 409, "auth.no_password")
    assert users(app)[0].password_hash is None


def test_after_a_reset_a_change_still_needs_the_current_password(app: FastAPI):
    with_a_password_and_a_session(app)
    body = {"current_password": PASSWORD, "new_password": "synthetic third password"}
    with through_ingress(app) as c:
        assert reset_password(c).status_code == 204
        r = c.post(PASSWORD_ROUTE, headers=INGRESS_HEADERS, json=body)
        assert_error(r, 422, "auth.current_password_incorrect")
    with on_own_port(app) as c:
        assert sign_in(c, "synthetic-port", NEW_PASSWORD).status_code == 204
        r = c.post(f"/boardtape{PASSWORD_ROUTE}", json=body)
        assert_error(r, 422, "auth.current_password_incorrect")


def test_signing_in_and_out_inside_home_assistant_is_still_refused(app: FastAPI):
    with through_ingress(app) as c:
        assert first_password(c).status_code == 204
        r = c.post(
            SIGN_IN,
            headers=INGRESS_HEADERS,
            json={"username": "synthetic-port", "password": PASSWORD},
        )
        assert_error(r, 409, "auth.through_home_assistant")
        assert "set-cookie" not in r.headers
        r = c.post("/api/v1/auth/end-other-sessions", headers=INGRESS_HEADERS)
        assert_error(r, 409, "auth.through_home_assistant")


# ---- serve: two sockets, one server ------------------------------------------------------


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_serve_listens_on_both_ports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    own = free_port()
    app = make_app(tmp_path, monkeypatch, port=own)
    bound: list[tuple[str, int]] = []

    def run(self: uvicorn.Server, sockets: list[socket.socket] | None = None) -> None:
        assert sockets is not None
        bound.extend(sock.getsockname()[:2] for sock in sockets)
        for sock in sockets:
            sock.close()
        self.started = True

    monkeypatch.setattr(uvicorn.Server, "run", run)
    options = serve.server_options(app.state.settings, "127.0.0.1", 0)
    cli.run_server(app, options)
    assert len(bound) == 2
    assert bound[0][0] == "127.0.0.1" and bound[0][1] not in (0, own)
    assert bound[1] == ("127.0.0.1", own)


def test_serve_listens_once_without_the_own_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app = make_app(tmp_path, monkeypatch, port=None)
    seen: list[object] = []

    def run(self: uvicorn.Server, sockets: list[socket.socket] | None = None) -> None:
        seen.append(sockets)
        self.started = True

    monkeypatch.setattr(uvicorn.Server, "run", run)
    cli.run_server(app, serve.server_options(app.state.settings, "127.0.0.1", 0))
    assert seen == [None]


def test_serve_fails_when_the_own_port_is_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        app = make_app(tmp_path, monkeypatch, port=taken.getsockname()[1])
        monkeypatch.setattr(uvicorn.Server, "run", lambda *a, **k: pytest.fail("the server ran"))
        with pytest.raises(SystemExit) as exit_:
            cli.run_server(app, serve.server_options(app.state.settings, "127.0.0.1", 0))
    assert exit_.value.code == serve.STARTUP_FAILURE
