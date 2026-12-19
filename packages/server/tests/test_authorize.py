# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""authorize(), the actor sources and require() (AUTH-6, ADR-0003)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import pytest
from at_head import at_head
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.deps import DbSession, library_in_path, require, resolve_actor
from boardtape.api.errors import Forbidden, NotSignedIn
from boardtape.auth.authorize import (
    INSTANCE,
    Action,
    Actor,
    InLibrary,
    Instance,
    Via,
    authorize,
    is_permitted,
)
from boardtape.auth.keys import api_key_actor
from boardtape.auth.sessions import session_actor
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db.models import Role, User

INSTANCE_ACTION = Action("test.configure", Instance)
LIBRARY_ACTION = Action("test.curate", InLibrary)

ADMIN = Actor(user_id=1, role=Role.ADMIN, via=Via.SESSION, credential_id=10)
#: Not a user v0.1 can have; stands for the Phase 2 library roles.
VIEWER = Actor(user_id=2, role=Role.VIEWER, via=Via.API_KEY, credential_id=20)


def test_an_administrator_may_do_anything():
    assert is_permitted(ADMIN, INSTANCE_ACTION, INSTANCE)
    assert is_permitted(ADMIN, LIBRARY_ACTION, InLibrary(7))
    authorize(ADMIN, LIBRARY_ACTION, InLibrary(7))


def test_anyone_else_is_refused_until_phase_2():
    assert not is_permitted(VIEWER, INSTANCE_ACTION, INSTANCE)
    assert not is_permitted(VIEWER, LIBRARY_ACTION, InLibrary(7))
    with pytest.raises(Forbidden) as caught:
        authorize(VIEWER, LIBRARY_ACTION, InLibrary(7))
    assert (caught.value.status_code, caught.value.code) == (403, "auth.forbidden")


def test_an_action_on_the_wrong_kind_of_resource_is_a_bug():
    with pytest.raises(TypeError, match=r"test\.configure applies to Instance, not InLibrary"):
        authorize(ADMIN, INSTANCE_ACTION, InLibrary(7))
    with pytest.raises(TypeError, match=r"test\.curate applies to InLibrary, not Instance"):
        authorize(ADMIN, LIBRARY_ACTION, INSTANCE)


def test_an_actor_is_its_user_and_credential():
    user = User(id=3, username="synthetic-admin", role=Role.ADMIN)
    actor = Actor.of(user, Via.API_KEY, credential_id=30)
    assert actor == Actor(user_id=3, role="admin", via=Via.API_KEY, credential_id=30)
    assert actor.is_admin
    assert str(LIBRARY_ACTION) == "test.curate"


# At request time, on routes added to a real application.


class Source:
    """A fake actor source that records the calls it gets."""

    def __init__(self, actor: Actor | None = None, error: Exception | None = None) -> None:
        self.actor = actor
        self.error = error
        self.calls = 0

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        self.calls += 1
        assert isinstance(db, AsyncSession)
        if self.error is not None:
            raise self.error
        return self.actor


resources_loaded: list[InLibrary] = []


def recorded_library(library: Annotated[InLibrary, Depends(library_in_path)]) -> InLibrary:
    resources_loaded.append(library)
    return library


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    db = tmp_path / "data" / "boardtape.db"
    settings = Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}")
    )
    at_head(settings)
    app = create_app(settings)

    @app.get("/api/v1/configure", dependencies=[require(INSTANCE_ACTION)])
    async def configure() -> dict[str, str]:
        return {"done": "yes"}

    @app.post("/api/v1/libraries/{library_id}/curate")
    async def curate(
        library_id: int, actor: Annotated[Actor, require(LIBRARY_ACTION, recorded_library)]
    ) -> dict[str, int | str]:
        return {"library_id": library_id, "user_id": actor.user_id, "via": actor.via}

    @app.get("/api/v1/stream", dependencies=[require(INSTANCE_ACTION)])
    async def stream(request: Request, db: DbSession) -> dict[str, int | None]:
        """Like the event stream: checks again, later, that its actor is still signed in."""
        again = await resolve_actor(request, db)
        return {"user_id": again.user_id if again else None}

    resources_loaded.clear()
    return app


def client(app: FastAPI, *sources: Source) -> TestClient:
    app.state.actor_sources = sources
    return TestClient(app, base_url="http://localhost")


def test_a_request_without_a_credential_has_no_actor(app: FastAPI):
    assert app.state.actor_sources == (session_actor, api_key_actor)
    with TestClient(app, base_url="http://localhost") as c:
        r = c.get("/api/v1/configure")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == 'Bearer realm="Boardtape"'
    assert r.json() == {
        "code": "auth.unauthenticated",
        "message": "Sign in to do this.",
        "hint": "Sign in, or send a valid API key.",
        "retryable": False,
        "fields": [],
    }


def test_the_first_source_that_finds_an_actor_wins(app: FastAPI):
    first, second, third = Source(None), Source(ADMIN), Source(VIEWER)
    with client(app, first, second, third) as c:
        r = c.post("/api/v1/libraries/7/curate")
    assert r.status_code == 200
    assert r.json() == {"library_id": 7, "user_id": 1, "via": "session"}
    assert (first.calls, second.calls, third.calls) == (1, 1, 0)
    assert resources_loaded == [InLibrary(7)]


def test_a_source_can_refuse_a_bad_credential_outright(app: FastAPI):
    bad, fallback = Source(error=NotSignedIn("That API key is not valid.")), Source(ADMIN)
    with client(app, bad, fallback) as c:
        r = c.get("/api/v1/configure")
    assert (r.status_code, r.json()["message"]) == (401, "That API key is not valid.")
    assert fallback.calls == 0


def test_an_actor_that_may_not_is_refused(app: FastAPI):
    with client(app, Source(VIEWER)) as c:
        r = c.post("/api/v1/libraries/7/curate")
        assert (r.status_code, r.json()["code"]) == (403, "auth.forbidden")
        r = c.get("/api/v1/configure")
        assert (r.status_code, r.json()["code"]) == (403, "auth.forbidden")


def test_the_actor_is_found_before_the_resource_is_loaded(app: FastAPI):
    """A caller who is not signed in learns nothing about what exists."""
    with client(app, Source(None)) as c:
        r = c.post("/api/v1/libraries/7/curate", json={"ignored": True})
    assert r.status_code == 401
    assert resources_loaded == []


def test_the_actor_is_found_once_per_request(app: FastAPI):
    source = Source(ADMIN)

    @app.get("/api/v1/twice", dependencies=[require(INSTANCE_ACTION)])
    async def twice(actor: Annotated[Actor, require(INSTANCE_ACTION)]) -> None: ...

    with client(app, source) as c:
        r = c.get("/api/v1/twice")
        assert r.status_code == 200
    assert source.calls == 1


def test_a_route_can_find_its_actor_again(app: FastAPI):
    source = Source(ADMIN)
    with client(app, source) as c:
        assert c.get("/api/v1/stream").json() == {"user_id": 1}
        assert source.calls == 2  # once for require(), once more in the route
        source.actor = None
        assert c.get("/api/v1/stream").status_code == 401
