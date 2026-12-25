# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The tracklist routes: the list, the switch (5.2), and the chapter editor's (5.7).

SET-1, SET-2, PD-6 and PIPE-4 through the API, and the editor's SET-4 to
SET-8: a tracklist read with its rows and plan, an edit's preview and its
problems, and a saved edit. The app is driven over ASGI with ``httpx`` and a
fake actor source, over the pipeline harness's library; no worker runs, so a
republish is seen as the jobs it queues, except in the one test that
publishes an untimed edit (SET-8), which needs ffmpeg and ffprobe. Tests run
on SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL`` names one.
All data is synthetic.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from pipeline_harness import (
    CLOSING,
    PLUGINS,
    WARM_UP,
    World,
    clear,
    library_files,
    make_instances,
    make_worker,
    make_world,
    wait_for,
)
from sqlalchemy import Table, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import Actor, Via
from boardtape.builtin.setlist_manual.cue import parse_cue
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    AuditEntry,
    Job,
    JobStatus,
    Performance,
    PerformanceState,
    Recording,
    Role,
    Tracklist,
    TracklistOrigin,
    User,
)
from boardtape.media.probe import probe
from boardtape.pipeline.core import PLAN, PUBLISH, RENDER, write_session
from boardtape.pipeline.tracklists import store_tracklists
from boardtape.plugins.instances import PluginInstances
from boardtape_sdk import EntryTime, SetlistCandidate, SetlistEntry, TimingSource, TrackRef

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-tracklist-admin"


class ActorSource:
    def __init__(self, actor: Actor | None) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'tracklists-api.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url)
    try:
        await migrate.upgrade_async(engine)
        await clear(engine)
        yield engine
        await clear(engine)
    finally:
        await engine.dispose()


@pytest.fixture
async def instances() -> AsyncIterator[PluginInstances]:
    async with httpx.AsyncClient() as http:
        manager = make_instances(http, PLUGINS)
        yield manager
        await manager.aclose()


@pytest.fixture
async def world(engine: AsyncEngine, instances: PluginInstances, tmp_path: Path) -> World:
    return await make_world(engine, instances, tmp_path / "library", tmp_path / "work")


@pytest.fixture
async def admin(engine: AsyncEngine) -> Actor:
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
def actor(admin: Actor) -> Actor | None:
    return admin


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World, actor: Actor | None):
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
        )
    )
    app.state.engine = world.engine
    app.state.actor_sources = (ActorSource(actor),)
    app.state.plugin_instances = world.instances
    app.state.job_backend = world.backend
    app.state.pipeline = world.pipeline
    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


# ---------------------------------------------------------------- helpers


def synthetic(title: str, *, timed: bool = True) -> SetlistCandidate:
    return SetlistCandidate(
        provider="synthetic",
        entries=(
            SetlistEntry(position=0, track=TrackRef(artist="Synthetic One", title=title)),
            SetlistEntry(position=1, track=TrackRef(artist="Synthetic Two", title="Closer")),
        ),
        times=(EntryTime(position=0, start_ms=0), EntryTime(position=1, start_ms=4000))
        if timed
        else (),
    )


async def store(world: World, performance_id: int, title: str, origin: str, **kw: Any) -> int:
    return await store_candidate(world, performance_id, synthetic(title, **kw), origin)


async def store_candidate(
    world: World, performance_id: int, candidate: SetlistCandidate, origin: str
) -> int:
    async with write_session(world.engine) as db:
        stored = await store_tracklists(
            db,
            performance_id=performance_id,
            recording_id=None,
            candidates=[candidate],
            origin=origin,
        )
    return stored.tracklist_ids[0]


async def finished_chain(world: World, performance_id: int) -> None:
    """Plan, render and publish succeeded, as after a first publish: no worker runs here.

    The working copy that publish was made from is in place, too.
    """
    await world.keep_working_copy(performance_id)
    async with world.engine.begin() as conn:
        for kind in (PLAN, RENDER, PUBLISH):
            await conn.execute(
                insert(Job).values(
                    kind=kind,
                    status=JobStatus.SUCCEEDED,
                    library_id=world.library_id,
                    performance_id=performance_id,
                    payload={},
                    finished_at=dt.datetime.now(dt.UTC),
                )
            )


def tracklists_url(performance_id: int) -> str:
    return f"/api/v1/performances/{performance_id}/tracklists"


def activate_url(performance_id: int, tracklist_id: int) -> str:
    return f"{tracklists_url(performance_id)}/{tracklist_id}/activate"


def tracklist_url(performance_id: int, tracklist_id: int) -> str:
    return f"{tracklists_url(performance_id)}/{tracklist_id}"


def edits_url(performance_id: int, tracklist_id: int) -> str:
    return f"{tracklist_url(performance_id, tracklist_id)}/edits"


def preview_url(performance_id: int, tracklist_id: int) -> str:
    return f"{edits_url(performance_id, tracklist_id)}/preview"


async def set_length(world: World, performance_id: int, duration_ms: int) -> None:
    """The recording's length, as the probe would have found it: no worker runs here."""
    async with world.engine.begin() as conn:
        await conn.execute(
            update(Recording)
            .where(Recording.performance_id == performance_id)
            .values(duration_ms=duration_ms)
        )


async def tracklist_count(world: World, performance_id: int) -> int:
    async with AsyncSession(world.engine) as db:
        count = await db.scalar(
            select(func.count()).where(Tracklist.performance_id == performance_id)
        )
    return count or 0


async def stored_candidate(world: World, tracklist_id: int) -> SetlistCandidate:
    async with AsyncSession(world.engine) as db:
        tracklist = await db.get(Tracklist, tracklist_id)
    assert tracklist is not None
    return SetlistCandidate.model_validate(tracklist.candidate)


async def queued(world: World, performance_id: int) -> list[str]:
    async with AsyncSession(world.engine) as db:
        rows = await db.scalars(
            select(Job.kind)
            .where(Job.performance_id == performance_id, Job.status == JobStatus.QUEUED)
            .order_by(Job.id)
        )
        return list(rows)


# ---------------------------------------------------------------- the list (SET-1)


async def test_the_list_shows_each_tracklist_the_active_one_first(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    chapters = await store(world, performance_id, "Chapters", TracklistOrigin.SOURCE_CHAPTERS)
    imported = await store(world, performance_id, "Imported", TracklistOrigin.IMPORT, timed=False)
    description = await store(
        world, performance_id, "Description", TracklistOrigin.SOURCE_DESCRIPTION
    )

    r = await client.get(tracklists_url(performance_id))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["performance_id"] == performance_id
    assert body["tracklist_chosen"] is False
    listed = body["tracklists"]
    assert [t["id"] for t in listed] == [imported, description, chapters]
    first = listed[0]
    assert first["is_active"] is True and first["origin"] == "import"
    assert (first["provider"], first["row_count"], first["timed"]) == ("synthetic", 2, False)
    assert first["created_at"]
    assert [t["is_active"] for t in listed] == [True, False, False]


async def test_the_list_of_a_missing_performance_is_not_found(client: httpx.AsyncClient):
    r = await client.get(tracklists_url(987654))
    assert r.status_code == 404
    assert r.json()["code"] == "http.not_found"


async def test_a_performance_with_no_tracklist_lists_none(world: World, client: httpx.AsyncClient):
    performance_id = await world.add(WARM_UP)
    r = await client.get(tracklists_url(performance_id))
    assert r.status_code == 200
    assert r.json()["tracklists"] == []


# ---------------------------------------------------------------- the switch (SET-2, PD-6)


async def test_switching_makes_the_operator_s_choice_active_and_republishes(
    world: World, client: httpx.AsyncClient, admin: Actor
):
    performance_id = await world.add(CLOSING)
    await finished_chain(world, performance_id)
    chapters = await store(world, performance_id, "Chapters", TracklistOrigin.SOURCE_CHAPTERS)
    imported = await store(world, performance_id, "Imported", TracklistOrigin.IMPORT)

    r = await client.post(activate_url(performance_id, chapters))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tracklist_chosen"] is True
    assert [(t["id"], t["is_active"]) for t in body["tracklists"]] == [
        (chapters, True),
        (imported, False),
    ]
    assert body["republish"]["kind"] == PLAN
    assert body["republish"]["status"] == "queued"
    assert (await queued(world, performance_id))[-3:] == [PLAN, RENDER, PUBLISH]

    async with AsyncSession(world.engine) as db:
        performance = await db.get(Performance, performance_id)
        entry = await db.scalar(select(AuditEntry).order_by(AuditEntry.id.desc()).limit(1))
    assert performance is not None and performance.tracklist_chosen
    assert entry is not None and entry.action == "tracklists.activate"
    assert entry.target_type == "tracklist" and entry.target_id == str(chapters)

    # A later import does not replace the operator's choice (PD-6).
    later = await store(world, performance_id, "Imported later", TracklistOrigin.IMPORT)
    listed = (await client.get(tracklists_url(performance_id))).json()["tracklists"]
    assert (listed[0]["id"], listed[0]["is_active"]) == (chapters, True)
    assert later in [t["id"] for t in listed]


async def test_switching_to_another_tracklist_twice_queues_one_republish(
    world: World, client: httpx.AsyncClient
):
    """API-5: the second switch finds the choice made, and queues nothing more."""
    performance_id = await world.add(CLOSING)
    await finished_chain(world, performance_id)
    chapters = await store(world, performance_id, "Chapters", TracklistOrigin.SOURCE_CHAPTERS)
    await store(world, performance_id, "Imported", TracklistOrigin.IMPORT)

    first = await client.post(activate_url(performance_id, chapters))
    assert first.status_code == 200, first.text
    assert first.json()["republish"]["kind"] == PLAN
    waiting = await queued(world, performance_id)

    again = await client.post(activate_url(performance_id, chapters))
    assert again.status_code == 200, again.text
    assert again.json()["republish"] is None
    assert again.json()["tracklists"] == first.json()["tracklists"]
    assert await queued(world, performance_id) == waiting


async def test_switching_to_the_active_tracklist_records_the_choice_and_queues_nothing(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    await finished_chain(world, performance_id)
    imported = await store(world, performance_id, "Imported", TracklistOrigin.IMPORT)
    before = await queued(world, performance_id)

    for _ in range(2):  # idempotent
        r = await client.post(activate_url(performance_id, imported))
        assert r.status_code == 200, r.text
        assert r.json()["republish"] is None
        assert r.json()["tracklist_chosen"] is True
    assert await queued(world, performance_id) == before


async def test_switching_to_another_performance_s_tracklist_is_not_found(
    world: World, client: httpx.AsyncClient
):
    one, two = await world.add(CLOSING), await world.add(WARM_UP)
    theirs = await store(world, two, "Theirs", TracklistOrigin.IMPORT)
    r = await client.post(activate_url(one, theirs))
    assert r.status_code == 404
    assert r.json()["code"] == "http.not_found"
    r = await client.post(activate_url(987654, theirs))
    assert r.status_code == 404


@pytest.mark.parametrize("actor", [None])
async def test_the_routes_need_a_signed_in_actor(world: World, client: httpx.AsyncClient):
    performance_id = await world.add(CLOSING)
    tracklist = await store(world, performance_id, "Imported", TracklistOrigin.IMPORT)
    assert (await client.get(tracklists_url(performance_id))).status_code == 401
    assert (await client.post(activate_url(performance_id, tracklist))).status_code == 401


@pytest.fixture
def viewer() -> Actor:
    return Actor(user_id=999999, role=Role.VIEWER, via=Via.SESSION, credential_id=8)


async def test_the_switch_is_forbidden_to_a_non_administrator(
    world: World, app: FastAPI, viewer: Actor
):
    performance_id = await world.add(CLOSING)
    tracklist = await store(world, performance_id, "Imported", TracklistOrigin.IMPORT)
    app.state.actor_sources = (ActorSource(viewer),)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        assert (await client.post(activate_url(performance_id, tracklist))).status_code == 403
        assert (await client.get(tracklists_url(performance_id))).status_code == 403


# ---------------------------------------------------------------- the chapter editor (5.7)


def row(
    timecode: str | None, artist: str | None = None, title: str | None = None, **kw: Any
) -> dict[str, Any]:
    return {"timecode": timecode, "artist": artist, "title": title, **kw}


async def test_a_tracklist_is_read_with_its_rows_and_its_plan(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    await set_length(world, performance_id, 9000)
    imported = await store(world, performance_id, "Opener", TracklistOrigin.IMPORT)

    r = await client.get(tracklist_url(performance_id, imported))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tracklist"]["id"] == imported and body["tracklist"]["is_active"] is True
    content = body["content"]
    assert [(x["artist"], x["title"], x["start_ms"], x["status"]) for x in content["rows"]] == [
        ("Synthetic One", "Opener", 0, "chapter"),
        ("Synthetic Two", "Closer", 4000, "chapter"),
    ]
    assert content["plan"]["available"] is True
    assert content["plan"]["duration_ms"] == 9000
    assert [c["start_ms"] for c in content["plan"]["chapters"]] == [0, 4000]


async def test_a_saved_edit_is_a_new_active_tracklist_that_keeps_the_original_and_republishes(
    world: World, client: httpx.AsyncClient
):
    """SET-7: a new tracklist, marked as the operator's edit; the original kept; a republish."""
    performance_id = await world.add(CLOSING)
    await set_length(world, performance_id, 9000)
    await finished_chain(world, performance_id)
    original = await store(world, performance_id, "Opener", TracklistOrigin.IMPORT)
    edit = {
        "rows": [
            row("0:00", "Synthetic One", "Opener", from_position=0),
            row("2", "Synthetic Three", "Added"),
            row("0:05", "Synthetic Two", "Closer (edited)", from_position=1),
        ]
    }

    r = await client.post(edits_url(performance_id, original), json=edit)
    assert r.status_code == 200, r.text
    body = r.json()
    saved = body["tracklist_id"]
    assert saved != original and body["added"] is True
    assert body["tracklist_chosen"] is True
    listed = {t["id"]: t for t in body["tracklists"]}
    assert body["tracklists"][0]["id"] == saved
    assert listed[saved]["is_active"] is True
    assert listed[saved]["origin"] == "edit"
    assert listed[saved]["edited_from_id"] == original
    assert listed[saved]["row_count"] == 3
    assert listed[original]["is_active"] is False  # kept, no longer active
    assert body["republish"]["kind"] == PLAN
    assert (await queued(world, performance_id))[-3:] == [PLAN, RENDER, PUBLISH]

    candidate = await stored_candidate(world, saved)
    assert [(e.track.artist, e.track.title) for e in candidate.entries] == [
        ("Synthetic One", "Opener"),
        ("Synthetic Three", "Added"),
        ("Synthetic Two", "Closer (edited)"),
    ]
    assert [(t.position, t.start_ms, t.source) for t in candidate.times] == [
        (0, 0, TimingSource.PROVIDER),  # unchanged: the original's timing
        (1, 2000, TimingSource.MANUAL),
        (2, 5000, TimingSource.MANUAL),  # retimed by the operator
    ]
    original_candidate = await stored_candidate(world, original)
    assert [e.track.title for e in original_candidate.entries] == ["Opener", "Closer"]

    async with AsyncSession(world.engine) as db:
        entry = await db.scalar(select(AuditEntry).order_by(AuditEntry.id.desc()).limit(1))
    assert entry is not None and entry.action == "tracklists.edit"
    assert entry.target_id == str(saved)

    # Saving the same edit again finds it, and queues nothing more.
    before = await queued(world, performance_id)
    again = await client.post(edits_url(performance_id, original), json=edit)
    assert again.status_code == 200, again.text
    assert again.json()["tracklist_id"] == saved
    assert again.json()["added"] is False
    assert again.json()["republish"] is None
    assert await queued(world, performance_id) == before
    assert await tracklist_count(world, performance_id) == 2


async def test_the_preview_marks_each_problem_on_its_row_and_stores_nothing(
    world: World, client: httpx.AsyncClient
):
    """SET-5 and SET-6: each rule on the offending row, and the planner's own answer."""
    performance_id = await world.add(CLOSING)
    await set_length(world, performance_id, 9000)
    original = await store(world, performance_id, "Opener", TracklistOrigin.IMPORT)
    edit = {
        "rows": [
            row("0:00", "Synthetic One", "Opener", from_position=0),
            row("soon", "Synthetic Two", "Unreadable"),
            row("0:20", "Synthetic Three", "Past the end"),
            row("0:06", "Synthetic Four", "In order"),
            row("0:03", "Synthetic Five", "Out of order"),
            row("", "Synthetic Six", "Untimed"),
            row("[?]", "Synthetic Seven", "Marked untimed"),
        ]
    }

    r = await client.post(preview_url(performance_id, original), json=edit)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [(p["field"], p["code"]) for p in body["problems"]] == [
        ("rows.1.timecode", "timecode.unreadable"),
        ("rows.2.timecode", "timecode.beyond_end"),
        ("rows.4.timecode", "timecode.out_of_order"),
    ]
    rows = body["content"]["rows"]
    assert [x["status"] for x in rows] == [
        "chapter",
        "skipped",
        "skipped",
        "chapter",
        "skipped",
        "skipped",
        "skipped",
    ]
    assert rows[5]["skip_reason"] == "no timestamp"
    assert rows[6]["skip_reason"] == "no timestamp"
    assert [c["start_ms"] for c in body["content"]["plan"]["chapters"]] == [0, 6000]
    assert await tracklist_count(world, performance_id) == 1
    assert PLAN not in await queued(world, performance_id)


async def test_timecodes_read_as_h_mm_ss_mm_ss_and_seconds(world: World, client: httpx.AsyncClient):
    performance_id = await world.add(CLOSING)
    await set_length(world, performance_id, 4 * 3600 * 1000)
    original = await store(world, performance_id, "Opener", TracklistOrigin.IMPORT)
    timecodes = ["0", "45", "1:30", "01:02:03", "62:33", "2:00:00.5"]
    r = await client.post(
        preview_url(performance_id, original),
        json={"rows": [row(t, "Synthetic One", f"Row {i}") for i, t in enumerate(timecodes)]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["problems"] == []
    assert [x["start_ms"] for x in r.json()["content"]["rows"]] == [
        0,
        45_000,
        90_000,
        3_723_000,
        3_753_000,
        7_200_500,
    ]


async def test_a_refused_edit_is_not_stored(world: World, client: httpx.AsyncClient):
    """SET-5: saving is refused while any row is invalid, naming each one."""
    performance_id = await world.add(CLOSING)
    await set_length(world, performance_id, 9000)
    await finished_chain(world, performance_id)
    original = await store(world, performance_id, "Opener", TracklistOrigin.IMPORT)
    r = await client.post(
        edits_url(performance_id, original),
        json={"rows": [row("0:00", "Synthetic One", "Opener"), row("1:00", "Late", "Row")]},
    )
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["code"] == "tracklist.edit_invalid"
    assert [(f["field"], f["code"]) for f in body["fields"]] == [
        ("rows.1.timecode", "timecode.beyond_end")
    ]
    assert await tracklist_count(world, performance_id) == 1
    assert PLAN not in await queued(world, performance_id)


async def test_an_edit_keeps_with_rows_and_the_timing_it_did_not_change(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    candidate = SetlistCandidate(
        provider="synthetic",
        title="Synthetic Set",
        entries=(
            SetlistEntry(position=0, track=TrackRef(artist="Synthetic One", title="Head")),
            SetlistEntry(
                position=1,
                number="w/",
                parent_position=0,
                track=TrackRef(artist="Synthetic Two", title="Over", label="Synthetic Label"),
            ),
            SetlistEntry(position=2, track=TrackRef(artist="Synthetic Three", title="Next")),
        ),
        times=(
            EntryTime(position=0, start_ms=0),
            EntryTime(position=2, start_ms=3000, raw="0:03", confidence=0.4),
        ),
    )
    original = await store_candidate(world, performance_id, candidate, TracklistOrigin.IMPORT)
    r = await client.post(
        edits_url(performance_id, original),
        json={
            "rows": [
                row("0:00", "Synthetic One", "Head", from_position=0),
                row("", "Synthetic Two", "Over", from_position=1),
                row("0:03", "Synthetic Three", "Next", from_position=2),
            ]
        },
    )
    assert r.status_code == 200, r.text
    saved = await stored_candidate(world, r.json()["tracklist_id"])
    assert saved.title == "Synthetic Set"
    assert saved.entries[1].parent_position == 0
    assert saved.entries[1].track.label == "Synthetic Label"
    kept = saved.times[1]
    assert (kept.position, kept.start_ms, kept.confidence) == (2, 3000, 0.4)


async def test_editing_a_title_keeps_every_time_of_a_cue_sheet(
    world: World, client: httpx.AsyncClient
):
    """SET-4, SET-5: the times as the editor shows them (``rowsOf``), one for each CUE frame."""
    performance_id = await world.add(CLOSING)
    await set_length(world, performance_id, 2 * 3600 * 1000)
    sheet = ['FILE "set.wav" WAVE']
    for frame in range(75):
        sheet += [f"TRACK {frame + 1:02d} AUDIO", f'TITLE "Tune {frame}"']
        sheet += [f"INDEX 01 61:30:{frame:02d}"]
    parsed = parse_cue("\n".join(sheet).encode())
    candidate = parsed.model_copy(
        update={"times": tuple(t.model_copy(update={"confidence": 0.4}) for t in parsed.times)}
    )
    original = await store_candidate(world, performance_id, candidate, TracklistOrigin.IMPORT)
    starts = [t.start_ms or 0 for t in candidate.times]
    assert starts[:3] == [3_690_000, 3_690_013, 3_690_027]

    rows = [
        row(f"1:01:30.{start % 1000:03d}", None, f"Tune {i}", from_position=i)
        for i, start in enumerate(starts)
    ]
    rows[1]["title"] = "Tune 1 (edited)"
    r = await client.post(edits_url(performance_id, original), json={"rows": rows})
    assert r.status_code == 200, r.text
    saved = await stored_candidate(world, r.json()["tracklist_id"])
    assert saved.entries[1].track.title == "Tune 1 (edited)"
    assert saved.times == candidate.times  # start, source, confidence and the sheet's text


async def test_a_row_that_is_not_the_tracklist_s_is_a_problem(
    world: World, client: httpx.AsyncClient
):
    performance_id = await world.add(CLOSING)
    original = await store(world, performance_id, "Opener", TracklistOrigin.IMPORT)
    r = await client.post(
        preview_url(performance_id, original),
        json={"rows": [row("0:00", "Synthetic One", "Opener", from_position=99)]},
    )
    assert r.status_code == 200, r.text
    assert [(p["field"], p["code"]) for p in r.json()["problems"]] == [
        ("rows.0.from_position", "tracklist.unknown_row")
    ]


async def test_the_editor_s_routes_on_another_performance_s_tracklist_are_not_found(
    world: World, client: httpx.AsyncClient
):
    one, two = await world.add(CLOSING), await world.add(WARM_UP)
    theirs = await store(world, two, "Theirs", TracklistOrigin.IMPORT)
    edit = {"rows": [row("0:00", "Synthetic One", "Opener")]}
    assert (await client.get(tracklist_url(one, theirs))).status_code == 404
    assert (await client.post(preview_url(one, theirs), json=edit)).status_code == 404
    assert (await client.post(edits_url(one, theirs), json=edit)).status_code == 404
    assert await tracklist_count(world, one) == 0


async def test_an_edit_needs_a_row(world: World, client: httpx.AsyncClient):
    performance_id = await world.add(CLOSING)
    original = await store(world, performance_id, "Opener", TracklistOrigin.IMPORT)
    r = await client.post(edits_url(performance_id, original), json={"rows": []})
    assert r.status_code == 422
    assert r.json()["fields"][0]["field"] == "rows"


async def test_saving_an_edit_is_forbidden_to_a_non_administrator(
    world: World, app: FastAPI, viewer: Actor
):
    performance_id = await world.add(CLOSING)
    tracklist = await store(world, performance_id, "Imported", TracklistOrigin.IMPORT)
    app.state.actor_sources = (ActorSource(viewer),)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        r = await client.post(
            edits_url(performance_id, tracklist), json={"rows": [row("0:00", "A", "B")]}
        )
        assert r.status_code == 403
    assert await tracklist_count(world, performance_id) == 1


async def settled(world: World, performance_id: int, within: float = 60) -> None:
    """Every job of the performance has finished, and it is published."""
    deadline = asyncio.get_running_loop().time() + within
    while True:
        async with AsyncSession(world.engine) as db:
            unfinished = await db.scalar(
                select(func.count()).where(
                    Job.performance_id == performance_id, Job.finished_at.is_(None)
                )
            )
            state = await db.scalar(
                select(Performance.state).where(Performance.id == performance_id)
            )
        if not unfinished and state == PerformanceState.PUBLISHED:
            return
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"performance {performance_id} is {state}, {unfinished} jobs left")
        await asyncio.sleep(0.05)


@pytest.mark.ffmpeg
async def test_an_untimed_edit_publishes_its_rows_as_skipped_and_no_chapters(
    world: World, client: httpx.AsyncClient
):
    """SET-8: no timings still publishes; the CUE file names each row as skipped, and why."""
    worker = make_worker(world)
    await worker.start()
    try:
        performance_id = await world.add(CLOSING)
        await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
        original = await store(world, performance_id, "Opener", TracklistOrigin.IMPORT)
        r = await client.post(
            edits_url(performance_id, original),
            json={
                "rows": [
                    row("", "Synthetic One", "Opener", from_position=0),
                    row(None, "Synthetic Two", "Closer", from_position=1),
                ]
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["republish"] is not None
        await settled(world, performance_id)
    finally:
        await worker.stop(dt.timedelta(seconds=2))

    files = library_files(world.root)
    (cue_key,) = [k for k in files if k.endswith(".cue")]
    (audio_key,) = [k for k in files if k.endswith(".m4a")]
    cue = (world.root / cue_key).read_text("utf-8")
    assert cue.count("TRACK ") == 1
    assert "INDEX 01 00:00:00" in cue
    assert 'REM SKIPPED "Synthetic One - Opener" (no timestamp)' in cue
    assert 'REM SKIPPED "Synthetic Two - Closer" (no timestamp)' in cue
    assert probe(world.root / audio_key).chapters == ()
