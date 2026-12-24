# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The tracklist preview and submission routes (work package 5.6).

ING-8, ING-10, ING-11, ING-12, SEC-4 and API-5. The app is driven over ASGI
with ``httpx``, with a fake actor source in place of a session. Its library is
a temporary folder with the local storage driver, its source the SDK's
``FakeSource``, and its setlist importer the built-in 1001tracklists one,
which reads the bookmarklet's export, and the manual one, which reads a CUE
sheet, both with no instance. Nothing here uses the
network. Tests run on SQLite, and on PostgreSQL when
``BOARDTAPE_TEST_DATABASE_URL`` names one. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, ClassVar, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from pipeline_harness import CLOSING, WARM_UP, ThumbnailSource, World, clear, make_world
from sqlalchemy import Table, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.api.errors import RequestTooLarge
from boardtape.api.guards import MAX_BODY_BYTES
from boardtape.api.v1 import ingest_tracklists as module
from boardtape.auth.authorize import Actor, Via
from boardtape.builtin.setlist_1001tl import TracklistImporter
from boardtape.builtin.setlist_1001tl.parser import MAX_TEXT_CHARS, MAX_TRACKS
from boardtape.builtin.setlist_manual import ManualImporter
from boardtape.builtin.storage_local import LocalStorage
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Base,
    Job,
    JobStatus,
    Performance,
    Recording,
    Role,
    Tracklist,
    TracklistOrigin,
    User,
)
from boardtape.pipeline import tracklists as tracklists_module
from boardtape.pipeline.core import write_session
from boardtape.pipeline.tracklists import (
    IMPORT,
    SOURCE_PROVIDER,
    ImportRequest,
    choose_tracklist,
    import_spec,
    run_import,
    store_tracklists,
)
from boardtape.plugins.instances import PluginInstances
from boardtape.plugins.registry import LoadedPlugin
from boardtape.secrets import SecretsKey
from boardtape_sdk import (
    EntryTime,
    ImportPayload,
    JobContext,
    SetlistCandidate,
    SetlistEntry,
    TrackRef,
)
from boardtape_sdk.testing import FakeJobContext, FakeSetlists

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-tracklist-admin"
FIXTURES = Path(__file__).parent / "fixtures" / "tracklists"
MiB = 1024 * 1024


# ---------------------------------------------------------------- importers


class LockProbe(FakeSetlists):
    """Reads ``application/x-lock-probe`` drafts, after taking the write lock itself (rule 12).

    If the route held a writing transaction while the importer ran, the lock
    would not come within the probe's time.
    """

    engine: ClassVar[AsyncEngine | None] = None

    def accepts(self, payload: ImportPayload) -> bool:
        return payload.media_type == "application/x-lock-probe"

    async def import_(self, payload: ImportPayload, ctx: JobContext) -> list[SetlistCandidate]:
        assert self.engine is not None
        async with asyncio.timeout(2), write_session(self.engine):
            pass
        return await super().import_(payload.model_copy(update={"media_type": "text/plain"}), ctx)


class Broken(FakeSetlists):
    """Reads ``application/x-broken`` drafts by failing, as a buggy plugin might."""

    def accepts(self, payload: ImportPayload) -> bool:
        return payload.media_type == "application/x-broken"

    async def import_(self, payload: ImportPayload, ctx: JobContext) -> list[SetlistCandidate]:
        raise RuntimeError("synthetic failure")


class Slow(FakeSetlists):
    """Reads ``application/x-slow`` drafts, too slowly."""

    def accepts(self, payload: ImportPayload) -> bool:
        return payload.media_type == "application/x-slow"

    async def import_(self, payload: ImportPayload, ctx: JobContext) -> list[SetlistCandidate]:
        await asyncio.sleep(10)
        return []


PLUGINS = [
    LoadedPlugin("boardtape.sources", "fake", ThumbnailSource, "boardtape-sdk"),
    LoadedPlugin("boardtape.storage", "local", LocalStorage, "boardtape", first_party=True),
    LoadedPlugin(
        "boardtape.setlists", "1001tracklists", TracklistImporter, "boardtape", first_party=True
    ),
    LoadedPlugin("boardtape.setlists", "manual", ManualImporter, "boardtape", first_party=True),
    LoadedPlugin("boardtape.setlists", "lock_probe", LockProbe, "boardtape", first_party=True),
    LoadedPlugin("boardtape.setlists", "broken", Broken, "boardtape", first_party=True),
    LoadedPlugin("boardtape.setlists", "slow", Slow, "boardtape", first_party=True),
]


# ---------------------------------------------------------------- documents


def short_set() -> dict[str, Any]:
    """The short synthetic set: six rows, one ``w/``, one with no time, one at 0:09."""
    return json.loads((FIXTURES / "short_set.json").read_text())


def export(rows: int = 2, **header: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schema": "superset.tracklist/1",
        "youtube_id": "SyntheticF6",
        "set_title": "Synthetic Draft Set",
        "dj": "DJ Synthetic",
        "tracks": [
            {
                "number": f"{i + 1:02d}",
                "artist": f"Synthetic Artist {i}",
                "title": f"Synthetic Title {i}",
                "timestamp": f"0:{i:02d}",
            }
            for i in range(rows)
        ],
    }
    doc.update(header)
    return doc


def encoded(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def padded(doc: dict[str, Any], size: int) -> bytes:
    """``doc`` as JSON of exactly ``size`` bytes, padded with spaces."""
    raw = json.dumps(doc).encode()
    assert len(raw) <= size
    return raw + b" " * (size - len(raw))


def draft(doc: dict[str, Any] | bytes, **fields: Any) -> dict[str, Any]:
    raw = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
    return {"content": encoded(raw), **fields}


# ---------------------------------------------------------------- fixtures


class ActorSource:
    def __init__(self, actor: Actor | None) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'tracklists.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url, pool_size=4, max_overflow=2, pool_timeout=5)
    try:
        await migrate.upgrade_async(engine)
        await clear(engine)
        LockProbe.engine = engine
        yield engine
        await clear(engine)
    finally:
        LockProbe.engine = None
        await engine.dispose()


@pytest.fixture
async def instances() -> AsyncIterator[PluginInstances]:
    async with httpx.AsyncClient() as http:
        manager = PluginInstances(PLUGINS, SecretsKey.generate(), http)
        yield manager
        await manager.aclose()


@pytest.fixture
async def world(engine: AsyncEngine, instances: PluginInstances, tmp_path: Path) -> World:
    return await make_world(engine, instances, tmp_path / "library", tmp_path / "work")


@pytest.fixture
async def actor(engine: AsyncEngine) -> Actor:
    users = cast(Table, User.__table__)
    async with engine.begin() as conn:
        await conn.execute(delete(users).where(users.c.username == USERNAME))
        user_id = (
            await conn.execute(
                insert(users).values(username=USERNAME, role=Role.ADMIN).returning(users.c.id)
            )
        ).scalar_one()
    return Actor(user_id=user_id, role=Role.ADMIN, via=Via.SESSION, credential_id=7)


@pytest.fixture
def signed_in() -> bool:
    return True


@pytest.fixture
def app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World, actor: Actor, signed_in: bool
) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
        )
    )
    app.state.engine = world.engine
    app.state.actor_sources = (ActorSource(actor if signed_in else None),)
    app.state.plugin_instances = world.instances
    app.state.job_backend = world.backend
    app.state.pipeline = world.pipeline
    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


def base(world: World) -> str:
    return f"/api/v1/libraries/{world.library_id}/ingest/tracklists"


async def preview(client: httpx.AsyncClient, world: World, body: Any) -> httpx.Response:
    return await client.post(f"{base(world)}/preview", json=body)


async def submit(client: httpx.AsyncClient, world: World, body: Any) -> httpx.Response:
    return await client.post(base(world), json=body)


async def rows_in_every_table(engine: AsyncEngine) -> dict[str, int]:
    async with AsyncSession(engine) as db:
        return {
            table.name: int(await db.scalar(select(func.count()).select_from(table)) or 0)
            for table in Base.metadata.sorted_tables
        }


async def imports(engine: AsyncEngine) -> list[Job]:
    async with AsyncSession(engine) as db:
        return list(await db.scalars(select(Job).where(Job.kind == IMPORT).order_by(Job.id)))


def refused(r: httpx.Response, code: str) -> dict[str, Any]:
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["code"] == code, body
    return body


# ---------------------------------------------------------------- the preview (ING-8, ING-11)


async def test_a_preview_shows_every_row_and_what_the_plan_does_with_it(
    client: httpx.AsyncClient, world: World
):
    r = await preview(client, world, draft(short_set()))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["library_id"] == world.library_id
    assert body["importer"] == "1001tracklists"
    [tracklist] = body["tracklists"]
    assert tracklist["provider"] == "1001tracklists"
    assert tracklist["title"] == "Short Synthetic Set"
    assert tracklist["performer"] == "DJ Synthetic"
    assert tracklist["recording"] == {
        "source": "youtube",
        "kind": "item",
        "id": "SyntheticE5",
        "url": None,
    }
    assert (tracklist["row_count"], tracklist["timed"]) == (6, True)
    timed = [r for r in tracklist["rows"] if r["start_ms"] is not None]
    assert tracklist["timed_rows"] == len(timed) > 0
    rows = tracklist["rows"]
    assert [(r["position"], r["status"], r["chapter"]) for r in rows] == [
        (0, "chapter", 1),
        (1, "chapter", 2),
        (2, "merged", 2),
        (3, "skipped", None),
        (4, "chapter", 3),
        (5, "chapter", 4),
    ]
    assert (rows[0]["artist"], rows[0]["title"], rows[0]["timecode"]) == (
        "Alpha Synth",
        "First",
        "0:00",
    )
    assert (rows[2]["merged_into"], rows[2]["merged_because"]) == (1, "with")
    assert rows[3]["skip_reason"] == "no timestamp"
    plan = tracklist["plan"]
    assert (plan["available"], plan["reason"], plan["duration_ms"]) == (True, None, None)
    assert [(c["number"], c["start_ms"]) for c in plan["chapters"]] == [
        (1, 0),
        (2, 2000),
        (3, 4000),
        (4, 9000),
    ]
    assert plan["chapters"][1]["title"] == "Second w/ Gamma Synth - Layer"


async def test_a_preview_checks_the_plan_against_the_recording_once_its_length_is_known(
    client: httpx.AsyncClient, world: World
):
    performance_id = await world.add(CLOSING)
    async with AsyncSession(world.engine) as db:
        await db.execute(
            update(Recording)
            .where(Recording.performance_id == performance_id)
            .values(duration_ms=9000)
        )
        await db.commit()
    r = await preview(client, world, draft(short_set(), performance_id=performance_id))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["target"]["performance"]["id"] == performance_id
    [tracklist] = body["tracklists"]
    assert tracklist["plan"]["duration_ms"] == 9000
    late = tracklist["rows"][5]
    assert late["status"] == "skipped"
    assert late["skip_reason"].startswith("beyond end")
    assert len(tracklist["plan"]["chapters"]) == 3


async def test_a_row_whose_timecode_cannot_be_read_is_skipped_and_says_so(
    client: httpx.AsyncClient, world: World
):
    doc = export(3)
    doc["tracks"][1]["timestamp"] = "1:xx"
    r = await preview(client, world, draft(doc))
    assert r.status_code == 200, r.text
    row = r.json()["tracklists"][0]["rows"][1]
    assert row["status"] == "skipped"
    assert row["skip_reason"] == "unparseable timestamp '1:xx'"
    assert row["warnings"] == ["Its timecode '1:xx' could not be read."]


async def test_a_tracklist_with_no_times_gives_no_chapters(client: httpx.AsyncClient, world: World):
    doc = export(2)
    for track in doc["tracks"]:
        track["timestamp"] = None
    r = await preview(client, world, draft(doc))
    assert r.status_code == 200, r.text
    tracklist = r.json()["tracklists"][0]
    assert tracklist["timed"] is False
    assert tracklist["timed_rows"] == 0
    assert tracklist["plan"]["available"] is False
    assert "no usable timestamps" in tracklist["plan"]["reason"]
    assert [row["skip_reason"] for row in tracklist["rows"]] == ["no timestamp"] * 2


async def test_a_preview_writes_no_row_and_queues_nothing(client: httpx.AsyncClient, world: World):
    performance_id = await world.add(WARM_UP)
    before = await rows_in_every_table(world.engine)
    for body in (
        draft(short_set()),
        draft(short_set(), performance_id=performance_id),
        draft(short_set(), url=f"https://fake.invalid/item/{CLOSING}"),
        draft(export(MAX_TRACKS + 1)),
    ):
        r = await preview(client, world, body)
        assert r.status_code in (200, 422), r.text
    assert await rows_in_every_table(world.engine) == before


async def test_a_preview_can_send_the_document_as_json(client: httpx.AsyncClient, world: World):
    r = await preview(client, world, {"data": short_set()})
    assert r.status_code == 200, r.text
    assert r.json()["tracklists"][0]["row_count"] == 6


#: The short set as a CUE sheet: track 03 has no INDEX, and 04 one that cannot be read.
SHORT_SHEET = f"""REM SOURCE "fake"
REM SOURCE_ID "{CLOSING}"
PERFORMER "DJ Synthetic"
TITLE "Short Synthetic Sheet"
FILE "short.m4a" WAVE
  TRACK 01 AUDIO
    PERFORMER "Alpha Synth"
    TITLE "First"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    PERFORMER "Beta Synth"
    TITLE "Second"
    INDEX 01 00:02:00
  TRACK 03 AUDIO
    PERFORMER "Delta Synth"
    TITLE "Unknown"
  TRACK 04 AUDIO
    PERFORMER "Epsilon Synth"
    TITLE "Third"
    INDEX 01 00:04:99
  TRACK 05 AUDIO
    PERFORMER "Zeta Synth"
    TITLE "Late"
    INDEX 01 00:09:00
""".encode()


async def test_a_cue_sheet_has_the_same_preview(client: httpx.AsyncClient, world: World):
    """ING-14: a CUE file, through the manual provider, previews as a JSON tracklist does."""
    performance_id = await world.add(CLOSING)
    r = await preview(client, world, draft(SHORT_SHEET, filename="short.cue"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["importer"] == "manual"
    assert body["target"]["performance"]["id"] == performance_id
    [tracklist] = body["tracklists"]
    assert (tracklist["provider"], tracklist["title"], tracklist["performer"]) == (
        "manual",
        "Short Synthetic Sheet",
        "DJ Synthetic",
    )
    assert tracklist["recording"]["id"] == CLOSING
    assert (tracklist["row_count"], tracklist["timed"]) == (5, True)
    rows = tracklist["rows"]
    assert [(r["number"], r["status"], r["chapter"], r["timecode"]) for r in rows] == [
        ("01", "chapter", 1, "00:00:00"),
        ("02", "chapter", 2, "00:02:00"),
        ("03", "skipped", None, None),
        ("04", "skipped", None, "00:04:99"),
        ("05", "chapter", 3, "00:09:00"),
    ]
    assert rows[2]["skip_reason"] == "no timestamp"
    assert rows[3]["skip_reason"] == "unparseable timestamp '00:04:99'"
    plan = tracklist["plan"]
    assert plan["available"] is True
    assert [(c["number"], c["start_ms"], c["performer"], c["title"]) for c in plan["chapters"]] == [
        (1, 0, "Alpha Synth", "First"),
        (2, 2000, "Beta Synth", "Second"),
        (3, 9000, "Zeta Synth", "Late"),
    ]

    r = await submit(client, world, draft(SHORT_SHEET, filename="short.cue"))
    assert r.status_code == 202, r.text
    assert r.json()["target"]["performance"]["id"] == performance_id


async def test_a_broken_cue_sheet_is_refused_with_the_rule_it_broke(
    client: httpx.AsyncClient, world: World
):
    sheet = SHORT_SHEET + b'FILE "second.m4a" WAVE\n'
    r = await preview(client, world, draft(sheet, filename="short.cue"))
    body = refused(r, "setlist.invalid")
    assert "second audio file" in body["message"], body
    assert body["hint"] == "Import a sheet with one FILE line, for the whole recording."


async def test_the_preview_says_which_performance_the_draft_is_for(
    client: httpx.AsyncClient, world: World
):
    r = await preview(client, world, draft(short_set()))
    assert r.json()["target"] == {
        "performance": None,
        "adds_recording": None,
        "reason": "The recording the tracklist names is not in the library.",
    }
    r = await preview(client, world, draft(short_set(), url=f"https://fake.invalid/item/{CLOSING}"))
    target = r.json()["target"]
    assert (target["performance"], target["reason"]) == (None, None)
    assert target["adds_recording"]["id"] == CLOSING
    performance_id = await world.add(CLOSING)
    r = await preview(client, world, draft(short_set(), url=f"https://fake.invalid/item/{CLOSING}"))
    assert r.json()["target"]["performance"]["id"] == performance_id
    r = await preview(client, world, draft(short_set(), performance_id=performance_id + 1000))
    missing = performance_id + 1000
    assert r.json()["target"]["reason"] == f"Performance {missing} is not in this library."


async def test_no_transaction_is_held_while_the_importer_runs(
    client: httpx.AsyncClient, world: World
):
    """Rule 12: the probe takes the write lock while it reads, which it could not if held."""
    body = {
        "content": encoded(b"0:00 Synthetic One - First Tune\n"),
        "media_type": "application/x-lock-probe",
    }
    r = await preview(client, world, body)
    assert r.status_code == 200, r.text
    performance_id = await world.add(CLOSING)
    r = await submit(client, world, {**body, "performance_id": performance_id})
    assert r.status_code == 202, r.text


# ---------------------------------------------------------------- refusals (ING-10)


@pytest.mark.parametrize(
    ("doc", "code"),
    [
        (export(MAX_TRACKS + 1), "tracklist.too_many_rows"),
        (export(2, set_title="x" * (MAX_TEXT_CHARS + 1)), "tracklist.field_too_long"),
        ({"schema": "something.else/1", "tracks": []}, "tracklist.not_an_export"),
        ({"tracks": [{"artist": "Synthetic"}]}, "tracklist.not_an_export"),
        (b"0:00 Synthetic One - First Tune\n", "tracklist.not_an_export"),
        (b"\xff\xfe\x00not text", "tracklist.not_an_export"),
        (json.dumps(export(4)).encode()[:-40], "tracklist.damaged"),
        (export(2, youtube_id="not-an-id"), "tracklist.invalid"),
    ],
    ids=[
        "too-many-rows",
        "field-too-long",
        "other-schema",
        "no-schema",
        "plain-text",
        "binary",
        "cut-short",
        "bad-recording-id",
    ],
)
async def test_a_refused_draft_says_which_limit_or_rule_it_broke(
    client: httpx.AsyncClient, world: World, doc: dict[str, Any] | bytes, code: str
):
    for send in (preview, submit):
        body = refused(await send(client, world, draft(doc)), code)
        assert body["message"]
        assert body["hint"]
        assert body["fields"][0]["field"] == "content"
        assert "downloaded" not in body["message"]
    assert await imports(world.engine) == []


async def test_a_refusal_names_the_limit(client: httpx.AsyncClient, world: World):
    r = await preview(client, world, draft(export(MAX_TRACKS + 1)))
    body = refused(r, "tracklist.too_many_rows")
    assert body["message"].startswith("The tracklist has too many rows.")
    assert f"{MAX_TRACKS + 1} rows (limit {MAX_TRACKS})" in body["message"]


async def test_an_importer_that_fails_refuses_the_draft(client: httpx.AsyncClient, world: World):
    body = {"content": encoded(b"anything"), "media_type": "application/x-broken"}
    refused(await preview(client, world, body), "tracklist.import_failed")


async def test_an_importer_that_takes_too_long_is_given_up(
    client: httpx.AsyncClient, world: World, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(module, "IMPORT_TIMEOUT", 0.05)
    r = await preview(client, world, {"content": encoded(b"x"), "media_type": "application/x-slow"})
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "tracklist.importer_timeout"
    assert r.json()["retryable"] is True


@pytest.mark.parametrize(
    "body",
    [{}, {"content": None, "data": None}, {"content": "not base64!"}],
    ids=["empty", "nothing", "not-base64"],
)
async def test_a_draft_must_hold_a_document(
    client: httpx.AsyncClient, world: World, body: dict[str, Any]
):
    refused(await preview(client, world, body), "request.invalid")


async def test_a_library_that_does_not_exist(client: httpx.AsyncClient, world: World):
    r = await client.post(
        f"/api/v1/libraries/{world.library_id + 1000}/ingest/tracklists/preview",
        json=draft(short_set()),
    )
    assert r.status_code == 404, r.text


@pytest.mark.parametrize("signed_in", [False])
async def test_both_routes_need_a_signed_in_actor(client: httpx.AsyncClient, world: World):
    assert (await preview(client, world, draft(short_set()))).status_code == 401
    assert (await submit(client, world, draft(short_set()))).status_code == 401


# ---------------------------------------------------------------- size (SEC-4)


async def test_a_two_mebibyte_document_is_accepted(client: httpx.AsyncClient, world: World):
    performance_id = await world.add(CLOSING)
    raw = padded(short_set(), module.MAX_DOCUMENT_BYTES)
    assert len(raw) == 2 * MiB
    body = draft(raw, performance_id=performance_id)
    assert len(json.dumps(body)) > MAX_BODY_BYTES  # past the global limit
    r = await preview(client, world, body)
    assert r.status_code == 200, r.text
    r = await submit(client, world, body)
    assert r.status_code == 202, r.text


async def test_a_larger_document_is_refused_as_too_large(client: httpx.AsyncClient, world: World):
    performance_id = await world.add(CLOSING)
    body = draft(padded(short_set(), 2 * MiB + 1), performance_id=performance_id)
    assert len(json.dumps(body)) <= module.BODY_LIMIT_BYTES  # it reaches the route
    for send in (preview, submit):
        found = refused(await send(client, world, body), "tracklist.too_large")
        assert found["message"].startswith("The tracklist is too large.")
        assert "2,097,153 bytes" in found["message"]
    body = {"data": short_set() | {"padding": "x" * (2 * MiB)}, "performance_id": performance_id}
    found = refused(await preview(client, world, body), "tracklist.too_large")
    assert found["fields"][0]["field"] == "data"
    assert await imports(world.engine) == []


async def test_a_body_over_three_mebibytes_gets_413(client: httpx.AsyncClient, world: World):
    assert 3 * MiB == module.BODY_LIMIT_BYTES
    body = draft(b" " * (module.BODY_LIMIT_BYTES))
    assert len(json.dumps(body)) > module.BODY_LIMIT_BYTES
    for path in (base(world), f"{base(world)}/preview"):
        r = await client.post(path, json=body)
        assert r.status_code == 413, r.text
        assert r.json()["code"] == RequestTooLarge.code


async def test_the_global_limit_still_applies_elsewhere(client: httpx.AsyncClient, world: World):
    body = {"url": "https://fake.invalid/item/" + "x" * (2 * MiB)}
    for path in (
        f"/api/v1/libraries/{world.library_id}/ingest/previews",
        "/api/v1/ingest/recognise",
        f"/api/v1/libraries/{world.library_id}/ingest/tracklistsx",
    ):
        r = await client.post(path, json=body)
        assert r.status_code == 413, (path, r.text)
        assert r.json()["code"] == RequestTooLarge.code


# ---------------------------------------------------------------- submission (ING-11, ING-12)


async def test_a_submission_queues_the_import(client: httpx.AsyncClient, world: World):
    performance_id = await world.add(CLOSING)
    r = await submit(client, world, draft(short_set(), performance_id=performance_id))
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["queued"] is True
    assert body["job"]["kind"] == IMPORT
    assert body["job"]["status"] == JobStatus.QUEUED
    assert body["job"]["library_id"] == world.library_id
    assert body["target"]["performance"]["id"] == performance_id
    [job] = await imports(world.engine)
    assert job.id == body["job"]["id"]
    assert job.payload["performance_id"] == performance_id
    assert job.payload["payload"]["content"] == encoded(json.dumps(short_set()).encode())
    async with AsyncSession(world.engine) as db:
        assert await db.scalar(select(func.count()).select_from(Tracklist)) == 0


async def test_a_submission_sent_twice_queues_one_import(client: httpx.AsyncClient, world: World):
    performance_id = await world.add(CLOSING)
    body = draft(short_set(), performance_id=performance_id)
    first = (await submit(client, world, body)).json()
    second = (await submit(client, world, body)).json()
    assert second["job"]["id"] == first["job"]["id"]
    assert (first["queued"], second["queued"]) == (True, False)
    assert len(await imports(world.engine)) == 1


async def test_a_submission_after_its_import_succeeded_queues_nothing(
    client: httpx.AsyncClient, world: World
):
    performance_id = await world.add(CLOSING)
    body = draft(short_set(), performance_id=performance_id)
    first = (await submit(client, world, body)).json()
    await finish(world, first["job"]["id"], JobStatus.SUCCEEDED, performance_id)
    again = (await submit(client, world, body)).json()
    assert again["job"]["id"] == first["job"]["id"]
    assert again["job"]["status"] == JobStatus.SUCCEEDED
    assert again["queued"] is False
    assert len(await imports(world.engine)) == 1


async def test_a_submission_whose_import_failed_is_queued_again(
    client: httpx.AsyncClient, world: World
):
    performance_id = await world.add(CLOSING)
    body = draft(short_set(), performance_id=performance_id)
    first = (await submit(client, world, body)).json()
    await finish(world, first["job"]["id"], JobStatus.FAILED, None)
    again = (await submit(client, world, body)).json()
    assert again["job"]["id"] != first["job"]["id"]
    assert again["queued"] is True
    assert len(await imports(world.engine)) == 2


async def test_another_draft_is_another_import(client: httpx.AsyncClient, world: World):
    performance_id = await world.add(CLOSING)
    first = (await submit(client, world, draft(short_set(), performance_id=performance_id))).json()
    other = copy.deepcopy(short_set())
    other["set_title"] = "Another Synthetic Set"
    second = (await submit(client, world, draft(other, performance_id=performance_id))).json()
    assert second["job"]["id"] != first["job"]["id"]


async def test_a_submission_with_no_performance_is_refused_and_queues_nothing(
    client: httpx.AsyncClient, world: World
):
    body = refused(await submit(client, world, draft(short_set())), "tracklist.no_performance")
    assert body["message"] == "The recording the tracklist names is not in the library."
    assert body["fields"][0]["field"] == "performance_id"
    assert await imports(world.engine) == []


async def test_a_submission_for_a_recording_not_yet_in_the_library_queues_the_import(
    client: httpx.AsyncClient, world: World
):
    """PD-5: the import adds the recording; the submission only queues it."""
    url = f"https://fake.invalid/item/{CLOSING}"
    r = await submit(client, world, draft(short_set(), url=url))
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["target"]["adds_recording"]["id"] == CLOSING
    assert body["target"]["performance"] is None
    assert [j.payload["url"] for j in await imports(world.engine)] == [url]


# ------------------------------------------------------------ boardtape.tracklist/1 (5.1, ING-9)


def source_neutral(*media: dict[str, Any]) -> dict[str, Any]:
    """``export()``'s set as ``boardtape.tracklist/1``, naming its recording in ``media``."""
    doc = export(2)
    del doc["youtube_id"]
    return {**doc, "schema": "boardtape.tracklist/1", "media": list(media)}


async def run_queued(world: World, job_id: int) -> dict[str, Any]:
    """Run a queued import's handler here, once, as the worker would."""
    async with AsyncSession(world.engine) as db:
        job = await db.get(Job, job_id)
        assert job is not None
        request = ImportRequest.model_validate(job.payload)
    enqueued = await world.backend.enqueue(import_spec(request, library_id=world.library_id))
    workdir = world.work_dir / f"job-{enqueued.job.id}"
    workdir.mkdir(parents=True, exist_ok=True)
    return await run_import(world.pipeline.services, enqueued.job, FakeJobContext(workdir=workdir))


async def test_a_source_neutral_draft_finds_its_recording_on_any_source(
    client: httpx.AsyncClient, world: World
):
    """ADR-0010: ``media`` names the recording by source and id, YouTube or not."""
    performance_id = await world.add(CLOSING)
    medium = {"source": "fake", "id": CLOSING, "url": f"https://fake.invalid/item/{CLOSING}"}
    r = await preview(client, world, draft(source_neutral(medium)))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["importer"] == "1001tracklists"
    assert body["tracklists"][0]["recording"] == {**medium, "kind": "item"}
    assert body["target"]["performance"]["id"] == performance_id
    r = await submit(client, world, {"data": source_neutral(medium)})
    assert r.status_code == 202, r.text
    assert r.json()["target"]["performance"]["id"] == performance_id


async def test_a_draft_that_names_no_recording_is_accepted_and_imports_with_none(
    client: httpx.AsyncClient, world: World
):
    """ING-9: accepted; the operator picks the performance, and the import names no recording."""
    r = await preview(client, world, draft(source_neutral()))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tracklists"][0]["recording"] is None
    assert body["target"] == {
        "performance": None,
        "adds_recording": None,
        "reason": "The tracklist does not say which recording it is for.",
    }
    refused(await submit(client, world, draft(source_neutral())), "tracklist.no_performance")
    performance_id = await world.add(CLOSING)
    r = await submit(client, world, draft(source_neutral(), performance_id=performance_id))
    assert r.status_code == 202, r.text
    result = await run_queued(world, r.json()["job"]["id"])
    assert (result["performance_id"], result["added"]) == (performance_id, 1)
    async with AsyncSession(world.engine) as db:
        [stored] = list(await db.scalars(select(Tracklist)))
    assert stored.provider == "1001tracklists"
    assert stored.candidate["recording"] is None
    assert stored.performance_id == performance_id


async def test_a_superset_export_still_imports_as_before(client: httpx.AsyncClient, world: World):
    """The prototype's schema still names its recording with ``youtube_id``."""
    performance_id = await world.add(CLOSING)
    r = await submit(client, world, draft(export(2), performance_id=performance_id))
    assert r.status_code == 202, r.text
    result = await run_queued(world, r.json()["job"]["id"])
    assert result["added"] == 1
    async with AsyncSession(world.engine) as db:
        [stored] = list(await db.scalars(select(Tracklist)))
    assert stored.candidate["recording"] == {
        "source": "youtube",
        "kind": "item",
        "id": "SyntheticF6",
        "url": None,
    }


async def test_a_damaged_medium_is_refused_as_invalid(client: httpx.AsyncClient, world: World):
    body = refused(
        await preview(client, world, draft(source_neutral({"source": "Not A Plugin", "id": "x"}))),
        "tracklist.invalid",
    )
    assert "media[0].source must be a source plugin's id" in body["message"].lower()


async def finish(world: World, job_id: int, status: str, performance_id: int | None) -> None:
    """Mark a job finished, as the worker would."""
    async with AsyncSession(world.engine) as db:
        await db.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(
                status=status,
                finished_at=func.now(),
                result={"performance_id": performance_id} if performance_id else None,
            )
        )
        await db.commit()


# ---------------------------------------------------------------- fewer chapters (SET-2)


@pytest.fixture
def republished(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The performances the import job asked to republish, in order."""
    asked: list[int] = []
    original = getattr(tracklists_module, "request_republish")  # noqa: B009

    async def spy(*args: Any, performance_id: int, **kwargs: Any) -> Any:
        asked.append(performance_id)
        return await original(*args, performance_id=performance_id, **kwargs)

    monkeypatch.setattr(tracklists_module, "request_republish", spy)
    return asked


def one_timed_row(rows: int = 16) -> dict[str, Any]:
    """``export(rows)`` with a time on its first row only: it gives one chapter."""
    doc = export(rows, set_title="Synthetic Sparse Set")
    for track in doc["tracks"][1:]:
        track["timestamp"] = None
    return doc


async def with_source_chapters(world: World, performance_id: int, count: int = 14) -> int:
    """Store ``count`` timed chapters read from the recording, as YouTube's would be. Its id."""
    candidate = SetlistCandidate(
        provider=SOURCE_PROVIDER,
        title="Synthetic Chaptered Set",
        entries=tuple(
            SetlistEntry(position=i, track=TrackRef(artist=f"Chaptered {i}", title=f"Part {i}"))
            for i in range(count)
        ),
        times=tuple(
            EntryTime(position=i, start_ms=i * 1000, raw=f"0:{i:02d}") for i in range(count)
        ),
    )
    async with write_session(world.engine) as db:
        stored = await store_tracklists(
            db,
            performance_id=performance_id,
            recording_id=None,
            candidates=[candidate],
            origin=TracklistOrigin.SOURCE_CHAPTERS,
        )
    assert stored.active_id is not None
    return stored.active_id


async def active_of(world: World, performance_id: int) -> tuple[int | None, bool]:
    """The performance's active tracklist, and whether the operator chose it."""
    async with AsyncSession(world.engine) as db:
        active = await db.scalar(
            select(Tracklist.id).where(
                Tracklist.performance_id == performance_id, Tracklist.is_active.is_(True)
            )
        )
        performance = await db.get(Performance, performance_id)
        assert performance is not None
        return active, performance.tracklist_chosen


async def test_a_preview_says_when_the_import_gives_fewer_chapters(
    client: httpx.AsyncClient, world: World
):
    """SET-2: both counts, as plans against the same recording length, and the active one."""
    performance_id = await world.add(CLOSING)
    chapters_id = await with_source_chapters(world, performance_id)
    r = await preview(client, world, draft(one_timed_row(), performance_id=performance_id))
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["tracklists"][0]["plan"]["chapters"]) == 1
    assert body["fewer_chapters"] == {
        "import_chapters": 1,
        "active_chapters": 14,
        "active_tracklist_id": chapters_id,
        "active_origin": "source_chapters",
        "active_provider": "youtube",
    }


async def test_no_question_when_the_import_gives_as_many_chapters_or_more(
    client: httpx.AsyncClient, world: World
):
    performance_id = await world.add(CLOSING)
    await with_source_chapters(world, performance_id, count=2)
    for doc in (export(2), export(3)):
        r = await preview(client, world, draft(doc, performance_id=performance_id))
        assert r.json()["fewer_chapters"] is None, r.text


async def test_no_question_without_an_active_tracklist(client: httpx.AsyncClient, world: World):
    performance_id = await world.add(CLOSING)
    r = await preview(client, world, draft(one_timed_row(), performance_id=performance_id))
    assert r.json()["fewer_chapters"] is None
    r = await submit(client, world, draft(one_timed_row(), performance_id=performance_id))
    assert r.status_code == 202, r.text


async def test_no_question_once_the_operator_chose_a_tracklist(
    client: httpx.AsyncClient, world: World, republished: list[int]
):
    """PD-6: the import does not replace an operator's choice, so there is nothing to ask."""
    performance_id = await world.add(CLOSING)
    chapters_id = await with_source_chapters(world, performance_id)
    async with write_session(world.engine) as db:
        await choose_tracklist(db, performance_id, chapters_id)
    body = draft(one_timed_row(), performance_id=performance_id)
    assert (await preview(client, world, body)).json()["fewer_chapters"] is None
    r = await submit(client, world, body)
    assert r.status_code == 202, r.text
    result = await run_queued(world, r.json()["job"]["id"])
    assert result["active_tracklist_id"] == chapters_id
    assert republished == []
    assert await active_of(world, performance_id) == (chapters_id, True)


async def test_an_unanswered_submission_is_refused_and_queues_nothing(
    client: httpx.AsyncClient, world: World
):
    """ING-11: the server asks again at confirm."""
    performance_id = await world.add(CLOSING)
    await with_source_chapters(world, performance_id)
    r = await submit(client, world, draft(one_timed_row(), performance_id=performance_id))
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["code"] == "tracklist.fewer_chapters"
    assert body["message"] == (
        "This tracklist gives 1 chapter, and the performance's active tracklist gives 14 chapters."
    )
    assert await imports(world.engine) == []


async def test_keeping_the_active_tracklist_stores_the_import_inactive_with_no_republish(
    client: httpx.AsyncClient, world: World, republished: list[int]
):
    performance_id = await world.add(CLOSING)
    chapters_id = await with_source_chapters(world, performance_id)
    answer = {"choice": "keep_active", "active_tracklist_id": chapters_id}
    r = await submit(
        client,
        world,
        draft(one_timed_row(), performance_id=performance_id, fewer_chapters=answer),
    )
    assert r.status_code == 202, r.text
    [job] = await imports(world.engine)
    assert job.payload["fewer_chapters"] == "keep_active"
    result = await run_queued(world, job.id)
    assert result["added"] == 1
    assert result["active_tracklist_id"] == chapters_id
    assert republished == []
    # Either answer is the operator's choice (PD-6): a later import leaves it.
    assert await active_of(world, performance_id) == (chapters_id, True)
    async with AsyncSession(world.engine) as db:
        imported = await db.get(Tracklist, result["tracklist_ids"][0])
    assert imported is not None and not imported.is_active


async def test_using_the_import_makes_it_active_and_republishes(
    client: httpx.AsyncClient, world: World, republished: list[int]
):
    performance_id = await world.add(CLOSING)
    chapters_id = await with_source_chapters(world, performance_id)
    answer = {"choice": "use_import", "active_tracklist_id": chapters_id}
    r = await submit(
        client,
        world,
        draft(one_timed_row(), performance_id=performance_id, fewer_chapters=answer),
    )
    assert r.status_code == 202, r.text
    result = await run_queued(world, r.json()["job"]["id"])
    [imported_id] = result["tracklist_ids"]
    assert result["active_tracklist_id"] == imported_id
    assert republished == [performance_id]
    assert await active_of(world, performance_id) == (imported_id, True)


async def test_an_import_with_as_many_chapters_becomes_active_with_no_question(
    client: httpx.AsyncClient, world: World, republished: list[int]
):
    performance_id = await world.add(CLOSING)
    await with_source_chapters(world, performance_id, count=2)
    r = await submit(client, world, draft(export(2), performance_id=performance_id))
    assert r.status_code == 202, r.text
    result = await run_queued(world, r.json()["job"]["id"])
    [imported_id] = result["tracklist_ids"]
    assert result["active_tracklist_id"] == imported_id
    assert republished == [performance_id]
    assert await active_of(world, performance_id) == (imported_id, False)


async def test_an_answer_about_another_active_tracklist_is_refused(
    client: httpx.AsyncClient, world: World
):
    """The active tracklist changed between the preview and the confirm: preview again."""
    performance_id = await world.add(CLOSING)
    chapters_id = await with_source_chapters(world, performance_id)
    answer = {"choice": "keep_active", "active_tracklist_id": chapters_id + 1000}
    r = await submit(
        client,
        world,
        draft(one_timed_row(), performance_id=performance_id, fewer_chapters=answer),
    )
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "tracklist.active_changed"
    assert await imports(world.engine) == []


async def test_an_answered_submission_sent_again_returns_the_same_job(
    client: httpx.AsyncClient, world: World
):
    """ING-12: once its import ran, the active tracklist differs, and it is the same job still."""
    performance_id = await world.add(CLOSING)
    chapters_id = await with_source_chapters(world, performance_id)
    answer = {"choice": "use_import", "active_tracklist_id": chapters_id}
    body = draft(one_timed_row(), performance_id=performance_id, fewer_chapters=answer)
    first = (await submit(client, world, body)).json()
    await run_queued(world, first["job"]["id"])
    await finish(world, first["job"]["id"], JobStatus.SUCCEEDED, performance_id)
    again = await submit(client, world, body)
    assert again.status_code == 202, again.text
    assert (again.json()["job"]["id"], again.json()["queued"]) == (first["job"]["id"], False)


async def test_an_unanswered_import_keeps_its_dedupe_key():
    """A request with no answer is keyed as before there were answers."""
    request = ImportRequest(payload=ImportPayload(content=b"synthetic"), performance_id=7)
    answered = request.model_copy(update={"fewer_chapters": "keep_active"})
    plain = import_spec(request, library_id=1).dedupe_key
    assert plain != import_spec(answered, library_id=1).dedupe_key
    stored = request.model_dump(mode="json", exclude={"fewer_chapters"})
    digest = hashlib.sha256(
        json.dumps(stored, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert plain == f"{IMPORT}:library:1:{digest}"
