# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Every route checks authorization, or is on the public list (AUTH-6, SEC-3).

The test builds the application in every configuration that changes its
routes, walks all of them, whatever their kind, and fails on a route that has
no ``boardtape.api.deps.require()`` check and is not in ``PUBLIC_ROUTES``.
Then it sends each checked route a request with no credential, and expects
``401 auth.unauthenticated``.

``PUBLIC_ROUTES`` is the one list of routes open to anyone. AUTH-6 allows
four kinds and no others: health, static assets, sign-in and setup
(``Public``). Adding an entry is a security change: the pull request says
which route and why. A route that does need to be public and is none of the
four kinds is a requirement change request against AUTH-6, not a new kind
here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import pytest
from at_head import at_head
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi import routing as fastapi_routing
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse
from starlette.routing import BaseRoute

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.deps import CurrentActor, checks_of, require
from boardtape.auth.authorize import Action, Actor, Instance
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, HomeAssistantSettings


class Public(StrEnum):
    """The kinds of route AUTH-6 lets anyone reach. Do not add a kind."""

    HEALTH = "health"
    STATIC_ASSET = "static asset"
    SIGN_IN = "sign-in"
    SETUP = "setup"


#: (method, path) -> why anyone may reach it. Keep it short; see the module docstring.
PUBLIC_ROUTES: dict[tuple[str, str], Public] = {
    ("GET", "/api/v1/system/health"): Public.HEALTH,
    # The API's description, the same for every caller; it holds no data.
    ("GET", "/api/v1/openapi.json"): Public.STATIC_ASSET,
    # The opt-in Swagger UI page (server.api_docs), a fixed page that loads the above.
    ("GET", "/api/docs"): Public.STATIC_ASSET,
    # The placeholder page served when no web UI is built; a built UI is the
    # router's default handler, not a route, and serves only files.
    ("GET", "/"): Public.STATIC_ASSET,
    ("GET", "/ingest"): Public.STATIC_ASSET,
    # First-run setup, open only until an administrator exists and never in app
    # mode (SETUP-1 to SETUP-5, ADR-0023 decision 17); the setup token is its check.
    ("GET", "/api/v1/setup"): Public.SETUP,
    ("POST", "/api/v1/setup"): Public.SETUP,
    # Signing in with a username and password (AUTH-1); throttled (AUTH-3).
    ("POST", "/api/v1/auth/sign-in"): Public.SIGN_IN,
}


def make_settings(tmp_path: Path, **kw) -> Settings:
    db = tmp_path / "data" / "boardtape.db"
    settings = Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}"), **kw
    )
    at_head(settings)
    return settings


def local_client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url="http://localhost")


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>Boardtape</title>")
    return dist


@pytest.fixture
def apps(tmp_path: Path, dist: Path, monkeypatch: pytest.MonkeyPatch) -> list[FastAPI]:
    """The application in each configuration that adds or removes routes."""
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    docs = {"server": {"api_docs": True}}
    return [
        create_app(make_settings(tmp_path)),  # placeholder UI, no docs page
        create_app(make_settings(tmp_path, **docs)),  # placeholder UI and the docs page
        create_app(make_settings(tmp_path, web={"dist": dist}, **docs)),  # a built UI
        create_app(
            make_settings(tmp_path, home_assistant=HomeAssistantSettings(enabled=True), **docs)
        ),
    ]


@dataclass(frozen=True)
class Found:
    """One route as FastAPI serves it: its full path, methods and dependencies."""

    route: BaseRoute
    path: str | None
    methods: set[str] | None
    dependant: Dependant | None


def routes(app: FastAPI) -> list[Found]:
    """Every route of the app as FastAPI serves it, those in included routers too.

    FastAPI 0.135, the lowest version pyproject.toml allows, copies an included
    router's routes into ``app.routes``, each with the router's prefix and
    dependencies. Later versions keep the router as one entry there, and
    ``fastapi.routing.iter_route_contexts`` gives what it serves. Either way
    this is every route, with the dependencies FastAPI runs for it.
    """
    contexts = getattr(fastapi_routing, "iter_route_contexts", None)
    if contexts is None:
        found = [(route, route) for route in app.routes]
    else:
        found = [(context.original_route, context) for context in contexts(app.routes)]
    return [
        Found(
            route=route,
            path=getattr(served, "path", None),
            methods=getattr(served, "methods", None),
            dependant=getattr(served, "dependant", None),
        )
        for route, served in found
    ]


def is_checked(route: Found) -> bool:
    return isinstance(route.route, APIRoute) and bool(checks_of(route.dependant))


def endpoints(route: Found) -> list[tuple[str, str]]:
    """The (method, path) pairs a route answers; ("WEBSOCKET", path) for a websocket."""
    path = route.path or repr(route.route)
    if route.methods:
        return sorted((method, path) for method in route.methods)
    kind = type(route.route).__name__
    return [("WEBSOCKET" if "WebSocket" in kind else "ANY", path)]


def problems(app: FastAPI, public: dict[tuple[str, str], Public]) -> list[str]:
    """What is wrong with the app's routes: one line per route that breaks the rule."""
    found: list[str] = []
    for route in routes(app):
        checked = is_checked(route)
        for method, path in endpoints(route):
            listed = (method, path) in public
            if checked and listed:
                found.append(f"{method} {path}: checked, so take it off the public list")
            elif not checked and not listed:
                kind = type(route.route).__name__
                found.append(f"{method} {path} ({kind}): no require() check and not public")
    return found


def all_endpoints(apps: Iterable[FastAPI]) -> set[tuple[str, str]]:
    return {endpoint for app in apps for route in routes(app) for endpoint in endpoints(route)}


def checked_routes(apps: Iterable[FastAPI]) -> Iterator[tuple[FastAPI, Found]]:
    for app in apps:
        for route in routes(app):
            if is_checked(route):
                yield app, route


def concrete(path: str) -> str:
    """A path with each parameter filled in."""
    return re.sub(r"\{[^}]+\}", "1", path)


def test_every_route_is_checked_or_public(apps: list[FastAPI]):
    for app in apps:
        assert problems(app, PUBLIC_ROUTES) == []


def test_every_public_route_still_exists(apps: list[FastAPI]):
    stale = set(PUBLIC_ROUTES) - all_endpoints(apps)
    assert not stale, f"on the public list but no longer a route: {sorted(stale)}"


def test_every_checked_route_refuses_a_request_without_an_actor(apps: list[FastAPI]):
    for app, route in checked_routes(apps):
        with local_client(app) as client:
            for method, path in endpoints(route):
                r = client.request(method, concrete(path))
                assert (r.status_code, r.json()["code"]) == (401, "auth.unauthenticated"), (
                    method,
                    path,
                )


# The rest shows that the checks above catch what they are for, on routes
# added to a real application for the purpose.

READ = Action("test.read", Instance)


async def nested(actor: Annotated[Actor, require(READ)]) -> Actor:
    """A route's own dependency that checks (module level, so its annotation resolves)."""
    return actor


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    return create_app(make_settings(tmp_path))


def test_a_route_added_without_a_check_fails(app: FastAPI):
    assert problems(app, PUBLIC_ROUTES) == []

    @app.get("/api/v1/unchecked")
    async def unchecked() -> dict[str, str]:
        return {}

    assert problems(app, PUBLIC_ROUTES) == [
        "GET /api/v1/unchecked (APIRoute): no require() check and not public"
    ]


def test_a_route_in_an_included_router_without_a_check_fails(app: FastAPI):
    router = APIRouter(prefix="/things")

    @router.post("/{thing_id}")
    async def update(thing_id: int) -> None: ...

    @router.delete("/{thing_id}", dependencies=[require(READ)])
    async def delete(thing_id: int) -> None: ...

    app.include_router(router, prefix="/api/v1")
    assert problems(app, PUBLIC_ROUTES) == [
        "POST /api/v1/things/{thing_id} (APIRoute): no require() check and not public"
    ]


def test_a_route_that_only_needs_a_signed_in_actor_fails(app: FastAPI):
    """Being signed in is not being authorized."""

    @app.get("/api/v1/signed-in-only")
    async def signed_in_only(actor: CurrentActor) -> None: ...

    @app.get("/api/v1/signed-in-only-too", dependencies=[Depends(lambda: None)])
    async def signed_in_only_too() -> None: ...

    assert len(problems(app, PUBLIC_ROUTES)) == 2


def test_a_check_counts_however_the_route_takes_it(app: FastAPI):
    @app.get("/api/v1/in-dependencies", dependencies=[require(READ)])
    async def in_dependencies() -> None: ...

    @app.get("/api/v1/as-parameter")
    async def as_parameter(actor: Annotated[Actor, require(READ)]) -> None: ...

    @app.get("/api/v1/nested")
    async def in_a_dependency(actor: Annotated[Actor, Depends(nested)]) -> None: ...

    assert problems(app, PUBLIC_ROUTES) == []


def test_routes_that_cannot_hold_a_check_fail(app: FastAPI):
    async def plain(request: Request) -> PlainTextResponse:
        return PlainTextResponse("")

    app.add_route("/api/v1/starlette", plain)
    app.mount("/api/v1/mounted", FastAPI())

    @app.websocket("/api/v1/socket")
    async def socket(websocket) -> None: ...

    found = problems(app, PUBLIC_ROUTES)
    assert found == [
        "GET /api/v1/starlette (Route): no require() check and not public",
        "HEAD /api/v1/starlette (Route): no require() check and not public",
        "ANY /api/v1/mounted (Mount): no require() check and not public",
        "WEBSOCKET /api/v1/socket (APIWebSocketRoute): no require() check and not public",
    ]


def test_a_public_route_that_gains_a_check_must_leave_the_list(app: FastAPI):
    @app.get("/api/v1/was-public", dependencies=[require(READ)])
    async def was_public() -> None: ...

    public = {**PUBLIC_ROUTES, ("GET", "/api/v1/was-public"): Public.SETUP}
    assert problems(app, public) == [
        "GET /api/v1/was-public: checked, so take it off the public list"
    ]


def test_the_refusal_check_reaches_added_routes(app: FastAPI):
    already = {route.path for _, route in checked_routes([app])}

    @app.post("/api/v1/libraries/{library_id}/things", dependencies=[require(READ)])
    async def add(library_id: int, body: dict[str, int]) -> None: ...

    added = [route.path for _, route in checked_routes([app]) if route.path not in already]
    assert added == ["/api/v1/libraries/{library_id}/things"]
    test_every_checked_route_refuses_a_request_without_an_actor([app])
