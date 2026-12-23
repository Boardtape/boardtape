# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The performance routes: the Archive list and a performance's page (work package 4.8).

ARC-1, ARC-3 and ARC-5, and PIPE-1's link from *needs attention* to the
failed job. The pipeline that writes performances is another work package
(4.5): these tests seed the rows it would write straight into the tables. The
app is driven over ASGI with ``httpx`` and a fake actor source. Tests run on
SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL`` names one,
where every table but the accounts is emptied before and after each test.
All data is synthetic.
"""

from __future__ import annotations

import datetime as dt
import os
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from pipeline_harness import clear
from sqlalchemy import Table, event, insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import (
    PERFORMANCES_LIST,
    PERFORMANCES_READ,
    Actor,
    InLibrary,
    Instance,
    Via,
)
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Delivery,
    Job,
    Library,
    Performance,
    PluginInstance,
    Publication,
    PublicationFile,
    Recording,
    Role,
    Tracklist,
)
from boardtape_sdk import EntryTime, SetlistCandidate, SetlistEntry, TrackRef

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
T0 = dt.datetime(2026, 11, 1, 12, 0, tzinfo=dt.UTC)
ADMIN = Actor(user_id=1, role=Role.ADMIN, via=Via.SESSION, credential_id=10)
VIEWER = Actor(user_id=2, role=Role.VIEWER, via=Via.SESSION, credential_id=20)

performances = cast(Table, Performance.__table__)
recordings = cast(Table, Recording.__table__)
tracklists = cast(Table, Tracklist.__table__)
publications = cast(Table, Publication.__table__)
publication_files = cast(Table, PublicationFile.__table__)
deliveries = cast(Table, Delivery.__table__)
jobs = cast(Table, Job.__table__)
libraries = cast(Table, Library.__table__)
plugin_instances = cast(Table, PluginInstance.__table__)


class Source:
    """A fake actor source: the actor every request has."""

    def __init__(self, actor: Actor | None = ADMIN) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


# ---------------------------------------------------------------- fixtures


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'performances.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url, pool_size=2, max_overflow=0, pool_timeout=2)
    try:
        await migrate.upgrade_async(engine)
        await clear(engine)
        yield engine
        await clear(engine)
    finally:
        await engine.dispose()


@pytest.fixture
def source() -> Source:
    return Source()


@pytest.fixture
def app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine, source: Source
) -> FastAPI:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            database=DatabaseSettings(url=f"sqlite+aiosqlite:///{tmp_path / 'unused.db'}"),
        )
    )
    app.state.engine = engine
    app.state.actor_sources = (source,)
    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


@pytest.fixture
async def library(engine: AsyncEngine) -> int:
    return await add_library(engine, "Synthetic Library A")


# ---------------------------------------------------------------- helpers


async def add_library(
    engine: AsyncEngine, name: str, *, health: dict[str, Any] | None = None
) -> int:
    async with engine.begin() as conn:
        storage = (
            await conn.execute(
                insert(plugin_instances)
                .values(
                    kind="storage",
                    plugin="local",
                    name=f"storage for {name}",
                    config={},
                    last_health=health,
                    health_checked_at=T0 + dt.timedelta(hours=3) if health else None,
                )
                .returning(plugin_instances.c.id)
            )
        ).scalar_one()
        return (
            await conn.execute(
                insert(libraries)
                .values(name=name, storage_instance_id=storage)
                .returning(libraries.c.id)
            )
        ).scalar_one()


async def add_performance(
    engine: AsyncEngine,
    library_id: int,
    *,
    duration_ms: int | None = None,
    external_id: str | None = None,
    **values: Any,
) -> int:
    """A performance as the pipeline would leave it, with a recording when given a duration."""
    values.setdefault("created_at", T0)
    values.setdefault("updated_at", values["created_at"])
    async with engine.begin() as conn:
        performance_id = (
            await conn.execute(
                insert(performances)
                .values(library_id=library_id, **values)
                .returning(performances.c.id)
            )
        ).scalar_one()
        if duration_ms is not None or external_id is not None:
            await conn.execute(
                insert(recordings).values(
                    library_id=library_id,
                    performance_id=performance_id,
                    origin="download",
                    source="synthetic",
                    source_kind="item",
                    external_id=external_id or f"synthetic-{performance_id}",
                    source_url=f"https://media.example.test/watch/{performance_id}",
                    duration_ms=duration_ms,
                    created_at=values["created_at"],
                    updated_at=values["created_at"],
                )
            )
        return performance_id


async def add_job(engine: AsyncEngine, performance_id: int, **values: Any) -> int:
    created = values.setdefault("created_at", T0)
    values.setdefault("run_after", created)
    values.setdefault("updated_at", created)
    if values.get("status") in ("succeeded", "failed", "cancelled"):
        values.setdefault("finished_at", created + dt.timedelta(minutes=1))
    async with engine.begin() as conn:
        return (
            await conn.execute(
                insert(jobs)
                .values(performance_id=performance_id, payload={}, **values)
                .returning(jobs.c.id)
            )
        ).scalar_one()


@contextmanager
def statements(engine: AsyncEngine) -> Iterator[list[str]]:
    """The SQL statements ``engine`` runs inside the block."""
    seen: list[str] = []

    def record(*args: Any) -> None:
        seen.append(args[2])

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


def candidate(*rows: tuple[str, str, int | None]) -> dict[str, Any]:
    """A validated tracklist: (artist, title, start in ms or None) per row."""
    return SetlistCandidate(
        provider="synthetic",
        entries=tuple(
            SetlistEntry(position=i, track=TrackRef(artist=artist, title=title))
            for i, (artist, title, _) in enumerate(rows)
        ),
        times=tuple(
            EntryTime(position=i, start_ms=start)
            for i, (_, _, start) in enumerate(rows)
            if start is not None
        ),
    ).model_dump(mode="json")


# ---------------------------------------------------------------- the list


async def test_an_empty_archive_lists_nothing(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/performances")
    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}


async def test_the_list_shows_what_arc_1_names_newest_added_first(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
) -> None:
    older = await add_performance(
        engine,
        library,
        title="Synthetic Set One",
        performer="Synthetic Artist A",
        performed_on=dt.date(2026, 6, 1),
        state="published",
        duration_ms=3_600_000,
        created_at=T0,
    )
    newer = await add_performance(
        engine, library, state="queued", created_at=T0 + dt.timedelta(hours=1)
    )

    body = (await client.get("/api/v1/performances")).json()

    assert [item["id"] for item in body["items"]] == [newer, older]
    assert body["items"][1] == {
        "id": older,
        "title": "Synthetic Set One",
        "performer": "Synthetic Artist A",
        "performed_on": "2026-06-01",
        "duration_ms": 3_600_000,
        "state": "published",
        "library": {"id": library, "name": "Synthetic Library A"},
        "attention": None,
        "created_at": "2026-11-01T12:00:00Z",
        "updated_at": "2026-11-01T12:00:00Z",
    }
    # Nothing known yet is null, never "" (ADR-0008).
    first = body["items"][0]
    assert (first["title"], first["performer"], first["performed_on"], first["duration_ms"]) == (
        None,
        None,
        None,
        None,
    )


async def test_a_performance_that_needs_attention_links_to_its_latest_failed_job(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
) -> None:
    stuck = await add_performance(engine, library, state="needs_attention")
    await add_job(engine, stuck, kind="pipeline.download", status="failed", created_at=T0)
    latest = await add_job(
        engine,
        stuck,
        kind="pipeline.render",
        status="failed",
        created_at=T0 + dt.timedelta(minutes=5),
    )
    await add_job(
        engine,
        stuck,
        kind="pipeline.probe",
        status="succeeded",
        created_at=T0 + dt.timedelta(minutes=9),
    )
    fine = await add_performance(engine, library, state="published")
    await add_job(engine, fine, kind="pipeline.render", status="failed")

    items = {i["id"]: i for i in (await client.get("/api/v1/performances")).json()["items"]}

    assert items[stuck]["attention"] == {
        "job_id": latest,
        "kind": "pipeline.render",
        "status": "failed",
    }
    # Only a performance that needs attention names a failed step.
    assert items[fine]["attention"] is None


async def test_a_performance_held_by_a_cancel_names_the_step_cancelled(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
) -> None:
    """PIPE-1 (work package 6.9): the cancelled step, not the steps its cancel took with it."""
    held = await add_performance(engine, library, state="needs_attention")
    ingest = await add_job(engine, held, kind="pipeline.ingest", status="succeeded")
    download = await add_job(
        engine, held, kind="pipeline.download", status="cancelled", depends_on_id=ingest
    )
    previous = download
    for kind in ("pipeline.probe", "pipeline.plan", "pipeline.render", "pipeline.publish"):
        previous = await add_job(
            engine, held, kind=kind, status="cancelled", depends_on_id=previous
        )
    # Not a pipeline step: it never holds a performance.
    await add_job(engine, held, kind="tracklist.import", status="failed")

    r = await client.get(f"/api/v1/performances/{held}")
    assert r.status_code == 200, r.text
    assert r.json()["attention"] == {
        "job_id": download,
        "kind": "pipeline.download",
        "status": "cancelled",
    }


async def test_a_step_queued_again_since_it_was_cancelled_is_no_longer_named(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
) -> None:
    """Only each step's latest job counts: the retry queued the probe anew."""
    held = await add_performance(engine, library, state="needs_attention")
    download = await add_job(engine, held, kind="pipeline.download", status="queued")
    await add_job(engine, held, kind="pipeline.probe", status="cancelled", depends_on_id=download)
    await add_job(engine, held, kind="pipeline.probe", status="queued", depends_on_id=download)

    r = await client.get(f"/api/v1/performances/{held}")
    assert r.json()["attention"] is None


async def test_deleted_performances_are_listed_only_when_asked_for(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
) -> None:
    kept = await add_performance(engine, library, state="published")
    deleted = await add_performance(engine, library, state="deleted", deleted_at=T0)

    default = (await client.get("/api/v1/performances")).json()["items"]
    asked = (await client.get("/api/v1/performances", params={"state": "deleted"})).json()

    assert [i["id"] for i in default] == [kept]
    assert [i["id"] for i in asked["items"]] == [deleted]


async def test_the_list_filters_by_state_and_library(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
) -> None:
    other = await add_library(engine, "Synthetic Library B")
    queued = await add_performance(engine, library, state="queued")
    published = await add_performance(engine, library, state="published")
    elsewhere = await add_performance(engine, other, state="published")

    async def ids(**params: Any) -> set[int]:
        response = await client.get("/api/v1/performances", params=params)
        assert response.status_code == 200, response.text
        return {i["id"] for i in response.json()["items"]}

    assert await ids(state="published") == {published, elsewhere}
    assert await ids(state=["queued", "published"]) == {queued, published, elsewhere}
    assert await ids(library_id=other) == {elsewhere}
    assert await ids(library_id=library, state="published") == {published}
    response = await client.get("/api/v1/performances", params={"state": "lost"})
    assert response.status_code == 422


async def test_the_search_matches_title_or_performer_ignoring_case(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
) -> None:
    by_title = await add_performance(engine, library, title="Sunrise Synthetic Session")
    by_performer = await add_performance(engine, library, performer="DJ SUNRISE Synthetic")
    await add_performance(engine, library, title="Evening Synthetic Session", performer="Other")
    literal = await add_performance(engine, library, title="100% Synthetic_Set")
    await add_performance(engine, library, title="1000 SyntheticXSet")

    async def ids(q: str) -> set[int]:
        response = await client.get("/api/v1/performances", params={"q": q})
        assert response.status_code == 200, response.text
        return {i["id"] for i in response.json()["items"]}

    assert await ids("sunrise") == {by_title, by_performer}
    assert await ids("  Sunrise  ") == {by_title, by_performer}
    # % and _ are themselves, not patterns.
    assert await ids("0% Synthetic_") == {literal}
    assert len(await ids("")) == 5
    too_long = await client.get("/api/v1/performances", params={"q": "x" * 201})
    assert too_long.status_code == 422


async def test_a_list_of_5000_performances_pages_completely_and_stays_cheap(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
) -> None:
    """ARC-1: it stays responsive with 5,000 performances.

    Every page costs the same few statements whatever the archive's size, the
    paging visits each performance once in order, by the date added and by the
    date performed, with some performances undated, and the search and filters
    hold over the whole set.
    """
    count = 5000
    states = ["published", "published", "published", "queued", "needs_attention"]
    async with engine.begin() as conn:
        await conn.execute(
            insert(performances),
            [
                {
                    "library_id": library,
                    "state": states[n % len(states)],
                    "title": f"Synthetic Set {n:04d}",
                    "performer": f"Synthetic Artist {n % 40:02d}",
                    # One in seven is undated: they come last in the date-performed sort.
                    "performed_on": None
                    if n % 7 == 3
                    else dt.date(2026, 1, 1) + dt.timedelta(days=n % 300),
                    # Some share a moment, so the id must break the tie.
                    "created_at": T0 + dt.timedelta(minutes=n // 2),
                    "updated_at": T0,
                    "tracklist_chosen": False,
                }
                for n in range(count)
            ],
        )
        ids = [row.id for row in await conn.execute(performances.select())]
        await conn.execute(
            insert(recordings),
            [
                {
                    "library_id": library,
                    "performance_id": pid,
                    "origin": "download",
                    "source": "synthetic",
                    "source_kind": "item",
                    "external_id": f"synthetic-{pid}",
                    "duration_ms": 3_600_000 + pid,
                    "created_at": T0,
                    "updated_at": T0,
                }
                for pid in ids
            ],
        )

    started = time.monotonic()
    with statements(engine) as first_page:
        response = await client.get("/api/v1/performances")
    first_seconds = time.monotonic() - started
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 50
    assert all(item["duration_ms"] is not None for item in body["items"])
    # The page and its failed steps: never a statement per row.
    assert len(first_page) <= 3, first_page
    # Generous, so a slow CI runner does not fail it; a regression to a scan
    # per row is far slower than this.
    assert first_seconds < 5, first_seconds

    seen: list[tuple[str, int]] = []
    cursor: str | None = None
    pages = 0
    while True:
        params: dict[str, Any] = {"limit": 200}
        if cursor:
            params["cursor"] = cursor
        with statements(engine) as executed:
            page = (await client.get("/api/v1/performances", params=params)).json()
        assert len(executed) <= 3
        pages += 1
        seen.extend((i["created_at"], i["id"]) for i in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert pages == count // 200
    assert len(seen) == count
    assert len({pid for _, pid in seen}) == count
    assert seen == sorted(seen, key=lambda s: (dt.datetime.fromisoformat(s[0]), s[1]), reverse=True)

    # By the date performed: newest first, then the undated, newest added first.
    performed: list[tuple[str | None, str, int]] = []
    cursor = None
    pages = 0
    while True:
        params = {"limit": 200, "sort": "performed"}
        if cursor:
            params["cursor"] = cursor
        started = time.monotonic()
        with statements(engine) as executed:
            response = await client.get("/api/v1/performances", params=params)
        # No index on performed_on: a page still costs a few statements and no scan per row.
        assert time.monotonic() - started < 5
        assert response.status_code == 200, response.text
        page = response.json()
        assert len(executed) <= 3
        pages += 1
        performed.extend((i["performed_on"], i["created_at"], i["id"]) for i in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert pages == count // 200
    assert len({pid for *_, pid in performed}) == count == len(performed)
    undated = [p for p in performed if p[0] is None]
    assert len(undated) == len([n for n in range(count) if n % 7 == 3])
    assert performed[-len(undated) :] == undated
    dated = performed[: -len(undated)]

    def newest(p: tuple[str | None, str, int]) -> tuple[dt.datetime, int]:
        return dt.datetime.fromisoformat(p[1]), p[2]

    def by_date(p: tuple[str | None, str, int]) -> tuple[dt.date, dt.datetime, int]:
        return dt.date.fromisoformat(p[0] or ""), *newest(p)

    assert dated == sorted(dated, key=by_date, reverse=True)
    assert undated == sorted(undated, key=newest, reverse=True)

    async def total(**params: Any) -> int:
        n, cursor = 0, None
        while True:
            query = {"limit": 200, **params}
            if cursor:
                query["cursor"] = cursor
            page = (await client.get("/api/v1/performances", params=query)).json()
            n += len(page["items"])
            cursor = page["next_cursor"]
            if cursor is None:
                return n

    assert await total(q="synthetic artist 07") == count // 40
    assert await total(state="needs_attention") == count // len(states)
    assert await total(q="SET 004", state="queued") == 2  # 0043 and 0048
    assert await total(q="SET 004", state="queued", sort="performed") == 2
    assert await total(q="synthetic artist 07", sort="performed") == count // 40


async def test_the_list_sorts_by_the_date_performed_with_the_undated_last(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
) -> None:
    """ARC-1 (#162): date added stays the default; date performed is newest first."""
    june = await add_performance(engine, library, performed_on=dt.date(2026, 6, 1), created_at=T0)
    undated_old = await add_performance(engine, library, created_at=T0 + dt.timedelta(hours=1))
    march = await add_performance(
        engine, library, performed_on=dt.date(2026, 3, 1), created_at=T0 + dt.timedelta(hours=2)
    )
    undated_new = await add_performance(engine, library, created_at=T0 + dt.timedelta(hours=3))
    july = await add_performance(
        engine, library, performed_on=dt.date(2026, 7, 1), created_at=T0 + dt.timedelta(hours=4)
    )

    async def ids(**params: Any) -> list[int]:
        response = await client.get("/api/v1/performances", params=params)
        assert response.status_code == 200, response.text
        return [i["id"] for i in response.json()["items"]]

    assert await ids() == [july, undated_new, march, undated_old, june]
    assert await ids(sort="added") == await ids()
    assert await ids(sort="performed") == [july, june, march, undated_new, undated_old]

    # Paged one at a time, across the step from dated to undated.
    seen, cursor = [], None
    while True:
        params: dict[str, Any] = {"limit": 1, "sort": "performed"}
        if cursor:
            params["cursor"] = cursor
        page = (await client.get("/api/v1/performances", params=params)).json()
        seen += [i["id"] for i in page["items"]]
        if (cursor := page["next_cursor"]) is None:
            break
    assert seen == [july, june, march, undated_new, undated_old]

    # A cursor works only with the sort it was made for.
    added = (await client.get("/api/v1/performances", params={"limit": 1})).json()
    refused = await client.get(
        "/api/v1/performances", params={"sort": "performed", "cursor": added["next_cursor"]}
    )
    assert refused.status_code == 422
    assert refused.json()["fields"][0]["field"] == "cursor"
    assert (await client.get("/api/v1/performances", params={"sort": "title"})).status_code == 422


# ---------------------------------------------------------------- one performance


async def test_a_performance_page_shows_what_arc_3_names(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    library = await add_library(
        engine,
        "Synthetic Library A",
        health={"status": "fail", "message": "The folder is not mounted.", "hint": None},
    )
    pid = await add_performance(
        engine,
        library,
        title="Synthetic Set One",
        performer="Synthetic Artist A",
        performed_on=dt.date(2026, 6, 1),
        state="published",
        tracklist_chosen=True,
        duration_ms=600_000,
        external_id="synthetic-item-0001",
    )
    async with engine.begin() as conn:
        recording_id = (
            (await conn.execute(recordings.select().where(recordings.c.performance_id == pid)))
            .one()
            .id
        )
        await conn.execute(
            insert(tracklists),
            [
                {
                    "library_id": library,
                    "performance_id": pid,
                    "recording_id": recording_id,
                    "provider": "synthetic-chapters",
                    "origin": "source_chapters",
                    "is_active": False,
                    "row_count": 1,
                    "timed": False,
                    "candidate": candidate(("Synthetic Artist B", "Only Row", None)),
                    "created_at": T0,
                },
                {
                    "library_id": library,
                    "performance_id": pid,
                    "recording_id": recording_id,
                    "provider": "synthetic-import",
                    "provider_ref": "synthetic-ref-1",
                    "origin": "import",
                    "is_active": True,
                    "row_count": 4,
                    "timed": True,
                    "candidate": candidate(
                        ("Synthetic Artist B", "First Track", 15_000),
                        ("Synthetic Artist C", "Second Track", 120_000),
                        ("Synthetic Artist D", "No Time", None),
                        ("Synthetic Artist E", "Past The End", 900_000),
                    ),
                    "created_at": T0 - dt.timedelta(days=1),
                },
            ],
        )
        publication_id = (
            await conn.execute(
                insert(publications)
                .values(
                    library_id=library,
                    performance_id=pid,
                    published_at=T0,
                    checked_at=T0 + dt.timedelta(days=1),
                )
                .returning(publications.c.id)
            )
        ).scalar_one()
        files = [
            ("audio", "Synthetic Artist A/2026-06-01 Synthetic Set One/a.m4a", "unchanged"),
            ("cue", "Synthetic Artist A/2026-06-01 Synthetic Set One/a.cue", "missing"),
            ("cover", "Synthetic Artist A/2026-06-01 Synthetic Set One/cover.jpg", "changed"),
            ("extra", "Synthetic Artist A/2026-06-01 Synthetic Set One/b.m4a", "conflicting"),
        ]
        await conn.execute(
            insert(publication_files),
            [
                {
                    "library_id": library,
                    "publication_id": publication_id,
                    "rendition": rendition,
                    "key": key,
                    "key_folded": key.casefold(),
                    "content_hash": "sha256:" + "0" * 64,
                    "size": 1000 + n,
                    "status": status,
                    "checked_at": T0 + dt.timedelta(days=1),
                    "created_at": T0,
                    "updated_at": T0,
                }
                for n, (rendition, key, status) in enumerate(files)
            ],
        )
        players = {}
        for name in ("Synthetic Player A", "Synthetic Player B"):
            players[name] = (
                await conn.execute(
                    insert(plugin_instances)
                    .values(kind="player", plugin="fake", name=name, config={})
                    .returning(plugin_instances.c.id)
                )
            ).scalar_one()
        change = {"event": "published", "keys": []}
        base = {"detail": None, "retryable": None, "attempted_at": None, "player_name": None}
        await conn.execute(
            insert(deliveries),
            [
                base | row
                for row in [
                    # Player A failed once, then delivered: its latest result is what counts.
                    {
                        "library_id": library,
                        "publication_id": publication_id,
                        "player_instance_id": players["Synthetic Player A"],
                        "event": "published",
                        "change": change,
                        "status": "failed",
                        "detail": "timed out",
                        "created_at": T0,
                    },
                    {
                        "library_id": library,
                        "publication_id": publication_id,
                        "player_instance_id": players["Synthetic Player A"],
                        "event": "published",
                        "change": change,
                        "status": "delivered",
                        "created_at": T0 + dt.timedelta(minutes=1),
                        "attempted_at": T0 + dt.timedelta(minutes=1),
                    },
                    {
                        "library_id": library,
                        "publication_id": publication_id,
                        "player_instance_id": players["Synthetic Player B"],
                        "event": "published",
                        "change": change,
                        "status": "failed",
                        "detail": "The player refused the request.",
                        "retryable": False,
                        "created_at": T0 + dt.timedelta(minutes=2),
                    },
                    # CFG-12: a deleted player's delivery is kept, under its name.
                    {
                        "library_id": library,
                        "publication_id": publication_id,
                        "player_instance_id": None,
                        "player_name": "Synthetic Old Player",
                        "event": "published",
                        "change": change,
                        "status": "failed",
                        "detail": "The player was deleted before this change reached it.",
                        "retryable": False,
                        "created_at": T0 + dt.timedelta(minutes=3),
                    },
                ]
            ],
        )
    old_download = await add_job(
        engine, pid, kind="pipeline.download", status="failed", created_at=T0
    )
    download = await add_job(
        engine,
        pid,
        kind="pipeline.download",
        status="succeeded",
        created_at=T0 + dt.timedelta(minutes=1),
    )
    publish = await add_job(
        engine,
        pid,
        kind="pipeline.publish",
        status="succeeded",
        created_at=T0 + dt.timedelta(minutes=2),
    )

    response = await client.get(f"/api/v1/performances/{pid}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "Synthetic Set One"
    assert body["performer"] == "Synthetic Artist A"
    assert body["performed_on"] == "2026-06-01"
    assert body["duration_ms"] == 600_000
    assert body["library"] == {"id": library, "name": "Synthetic Library A"}
    assert body["tracklist_chosen"] is True
    assert body["deleted_at"] is None
    [recording] = body["recordings"]
    assert recording["source"] == "synthetic"
    assert recording["external_id"] == "synthetic-item-0001"
    assert recording["source_url"] == f"https://media.example.test/watch/{pid}"
    assert recording["origin"] == "download"

    # SET-1: each with its provider, import time, row count and how many rows are timed
    # (#450: three of four, not just "timed").
    assert [
        (t["provider"], t["is_active"], t["row_count"], t["timed_rows"], t["timed"])
        for t in body["tracklists"]
    ] == [
        ("synthetic-import", True, 4, 3, True),
        ("synthetic-chapters", False, 1, 0, False),
    ]

    plan = body["chapter_plan"]
    assert plan["available"] is True
    assert plan["reason"] is None
    assert plan["duration_ms"] == 600_000
    assert plan["tracklist_id"] == body["tracklists"][0]["id"]
    # The first chapter starts at 0 so the intro can be reached.
    assert plan["chapters"] == [
        {"number": 1, "performer": "Synthetic Artist B", "title": "First Track", "start_ms": 0},
        {
            "number": 2,
            "performer": "Synthetic Artist C",
            "title": "Second Track",
            "start_ms": 120_000,
        },
    ]
    assert [s["display"] for s in plan["skipped"]] == [
        "Synthetic Artist D - No Time",
        "Synthetic Artist E - Past The End",
    ]
    assert plan["skipped"][0]["reason"] == "no timestamp"

    publication = body["publication"]
    assert publication["published_at"] == "2026-11-01T12:00:00Z"
    assert publication["checked_at"] == "2026-11-02T12:00:00Z"
    assert {(f["rendition"], f["status"]) for f in publication["files"]} == {
        ("audio", "unchanged"),
        ("cue", "missing"),
        ("cover", "changed"),
        ("extra", "conflicting"),
    }
    assert all(f["checked_at"] == "2026-11-02T12:00:00Z" for f in publication["files"])
    assert [
        (d["player_name"], d["player_instance_id"] is None, d["status"])
        for d in publication["deliveries"]
    ] == [
        ("Synthetic Old Player", True, "failed"),
        ("Synthetic Player A", False, "delivered"),
        ("Synthetic Player B", False, "failed"),
    ]

    # ACT-7: the latest job of each kind, newest first.
    assert [(j["id"], j["kind"], j["status"]) for j in body["jobs"]] == [
        (publish, "pipeline.publish", "succeeded"),
        (download, "pipeline.download", "succeeded"),
    ]
    assert old_download not in [j["id"] for j in body["jobs"]]

    # ARC-5: five distinct states, each with what it concerns. A deleted player's
    # failure is not one: nothing is left to put right (CFG-12).
    folder = "Synthetic Artist A/2026-06-01 Synthetic Set One"
    checked = "2026-11-02T12:00:00Z"
    assert body["problems"] == [
        {
            "code": "files_missing",
            "items": [f"{folder}/a.cue"],
            "message": None,
            "observed_at": checked,
        },
        {
            "code": "files_changed",
            "items": [f"{folder}/cover.jpg"],
            "message": None,
            "observed_at": checked,
        },
        {
            "code": "path_conflict",
            "items": [f"{folder}/b.m4a"],
            "message": None,
            "observed_at": checked,
        },
        {
            "code": "storage_unreachable",
            "items": ["storage for Synthetic Library A"],
            "message": "The folder is not mounted.",
            # When the health check that failed ran (#160).
            "observed_at": "2026-11-01T15:00:00Z",
        },
        {
            "code": "notification_failed",
            "items": ["Synthetic Player B"],
            "message": "The player refused the request.",
            "observed_at": "2026-11-01T12:02:00Z",
        },
    ]
    # REC-6: no working copy was ever downloaded, and the source instance is gone.
    assert body["source_audio"] == {"kept": False, "downloadable": False, "refused": False}


async def test_a_new_performance_has_no_publication_plan_or_problems(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
) -> None:
    pid = await add_performance(engine, library, state="queued")

    body = (await client.get(f"/api/v1/performances/{pid}")).json()

    assert body["recordings"] == []
    assert body["tracklists"] == []
    assert body["publication"] is None
    assert body["jobs"] == []
    assert body["problems"] == []
    assert body["chapter_plan"] == {
        "available": False,
        "reason": "No tracklist is active.",
        "tracklist_id": None,
        "duration_ms": None,
        "chapters": [],
        "skipped": [],
    }


@pytest.mark.parametrize(
    ("duration_ms", "rows", "reason"),
    [
        (None, [("Synthetic Artist B", "First", 0)], "The recording's length is not known yet."),
        (
            600_000,
            [("Synthetic Artist B", "First", None)],
            "The active tracklist gives no chapters: no usable timestamps in setlist.",
        ),
    ],
)
async def test_the_page_says_why_there_is_no_chapter_plan(
    client: httpx.AsyncClient,
    engine: AsyncEngine,
    library: int,
    duration_ms: int | None,
    rows: list[tuple[str, str, int | None]],
    reason: str,
) -> None:
    pid = await add_performance(
        engine, library, duration_ms=duration_ms, external_id="synthetic-item-0002"
    )
    async with engine.begin() as conn:
        await conn.execute(
            insert(tracklists).values(
                library_id=library,
                performance_id=pid,
                provider="synthetic-import",
                origin="import",
                is_active=True,
                row_count=len(rows),
                timed=any(start is not None for _, _, start in rows),
                candidate=candidate(*rows),
                created_at=T0,
            )
        )

    plan = (await client.get(f"/api/v1/performances/{pid}")).json()["chapter_plan"]

    assert plan["available"] is False
    assert plan["reason"] == reason
    assert plan["chapters"] == []


async def test_an_unreadable_tracklist_gives_no_plan_and_no_error(
    client: httpx.AsyncClient, engine: AsyncEngine, library: int
) -> None:
    pid = await add_performance(engine, library, duration_ms=600_000)
    async with engine.begin() as conn:
        await conn.execute(
            insert(tracklists).values(
                library_id=library,
                performance_id=pid,
                provider="synthetic-import",
                origin="import",
                is_active=True,
                row_count=1,
                timed=True,
                candidate={"provider": "synthetic-import", "entries": "not a list"},
                created_at=T0,
            )
        )

    response = await client.get(f"/api/v1/performances/{pid}")

    assert response.status_code == 200
    assert response.json()["chapter_plan"]["reason"] == "The active tracklist could not be read."


async def test_a_missing_performance_is_not_found(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/performances/999999")
    assert response.status_code == 404
    assert response.json()["code"] == "http.not_found"
    assert response.json()["message"] == "There is no performance 999999."


# ---------------------------------------------------------------- authorization


def test_the_actions_have_the_scopes_adr_0003_gives() -> None:
    assert PERFORMANCES_LIST.scope is Instance
    assert PERFORMANCES_READ.scope is InLibrary


@pytest.mark.parametrize(("actor", "status"), [(None, 401), (VIEWER, 403)])
async def test_only_an_administrator_reads_performances(
    client: httpx.AsyncClient,
    engine: AsyncEngine,
    library: int,
    source: Source,
    actor: Actor | None,
    status: int,
) -> None:
    pid = await add_performance(engine, library, title="Synthetic Set One")
    source.actor = actor

    listed = await client.get("/api/v1/performances")
    one = await client.get(f"/api/v1/performances/{pid}")
    missing = await client.get("/api/v1/performances/999999")

    assert listed.status_code == status
    assert one.status_code == status
    # Nobody learns which performances exist before they are allowed to.
    assert missing.status_code == (401 if actor is None else 404)
    assert "Synthetic Set One" not in one.text


async def test_both_routes_are_in_the_openapi_document(client: httpx.AsyncClient) -> None:
    paths = (await client.get("/api/v1/openapi.json")).json()["paths"]
    assert paths["/api/v1/performances"]["get"]["operationId"] == "performances_list"
    assert (
        paths["/api/v1/performances/{performance_id}"]["get"]["operationId"] == "performances_get"
    )
